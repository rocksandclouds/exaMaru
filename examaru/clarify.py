"""Clarify: questions without a reliable community answer, worked through one by one.

A question is *unclear* when the community consensus is below the disputed threshold or
no answer could be determined although it has options. Setting an answer override
"clarifies" it (shown as "korrigiert"); a later content change during import marks it
``needs_review`` again.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Select, String, and_, cast, func, or_, select
from sqlalchemy.orm import Session, selectinload

from examaru import ordering
from examaru.models import AnswerOverride, Exam, Question, utcnow

STATUSES = {
    "open": "Offen",
    "done": "Geklärt",
    "review": "Erneut prüfen",
    "dd_open": "Drag & Drop",
    "dd_done": "Drag & Drop eingerichtet",
}
ORDERING_STATUSES = ("dd_open", "dd_done")


def ordering_candidate_condition():
    """SQL counterpart of ``ordering.is_candidate``."""
    return and_(Question.text.ilike(ordering.SQL_DRAG_DROP),
                or_(*(Question.text.ilike(p) for p in ordering.SQL_SEQUENCE)))


def _has_ordering():
    return Question.override.has(and_(AnswerOverride.items.is_not(None),
                                      AnswerOverride.answer.is_not(None)))


def unclear_condition(threshold: float):
    has_options = and_(Question.options.is_not(None), cast(Question.options, String) != "{}")
    return or_(
        Question.community_consensus < threshold,
        and_(Question.community_answer.is_(None), has_options),
    )


def _status_condition(status: str, threshold: float):
    has_override = Question.override.has()
    if status == "dd_open":
        return and_(ordering_candidate_condition(), ~_has_ordering())
    if status == "dd_done":
        return _has_ordering()
    if status == "review":
        return and_(Question.needs_review.is_(True), has_override)
    if status == "done":
        return and_(unclear_condition(threshold), has_override, Question.needs_review.is_(False))
    return and_(unclear_condition(threshold), ~has_override)


def query(status: str, threshold: float, exam_id: int | None = None) -> Select:
    stmt = select(Question).where(Question.is_archived.is_(False),
                                  _status_condition(status, threshold))
    if exam_id:
        stmt = stmt.where(Question.exam_id == exam_id)
    return stmt


def ordered(stmt: Select) -> Select:
    return stmt.join(Exam, Exam.id == Question.exam_id).order_by(
        Exam.code, Question.topic, Question.number, Question.id)


def counts(session: Session, threshold: float, exam_id: int | None = None) -> dict[str, int]:
    return {
        status: session.scalar(
            select(func.count()).select_from(query(status, threshold, exam_id).subquery()))
        for status in STATUSES
    }


def list_questions(session: Session, status: str, threshold: float, exam_id: int | None = None,
                   limit: int = 200, offset: int = 0) -> list[Question]:
    stmt = ordered(query(status, threshold, exam_id)).options(
        selectinload(Question.override), selectinload(Question.exam))
    return list(session.scalars(stmt.offset(offset).limit(limit)))


def ordered_ids(session: Session, status: str, threshold: float,
                exam_id: int | None = None) -> list[int]:
    stmt = ordered(query(status, threshold, exam_id).with_only_columns(Question.id))
    return list(session.scalars(stmt))


def next_id(session: Session, current: Question, status: str, threshold: float,
            exam_id: int | None = None) -> int | None:
    """The next question of the list after ``current`` (wraps around), or None."""
    ids = ordered_ids(session, status, threshold, exam_id)
    if not ids:
        return None
    if current.id in ids:
        i = ids.index(current.id)
        rest = ids[i + 1:] + ids[:i]
        return rest[0] if rest else None
    # ``current`` left the list (e.g. just clarified): take the first one sorted after it.
    key = (current.exam.code, current.topic or 0, current.number or 0, current.id)
    rows = session.execute(
        ordered(query(status, threshold, exam_id).with_only_columns(
            Question.id, Exam.code, Question.topic, Question.number))
    ).all()
    for qid, code, topic, number in rows:
        if (code, topic or 0, number or 0, qid) > key:
            return qid
    return ids[0]


def reason(question: Question, threshold: float) -> str:
    if question.community_answer is None:
        return "keine Antwort ermittelbar"
    if question.community_consensus is not None and question.community_consensus < threshold:
        return f"Konsens {round(question.community_consensus * 100)} %"
    return ""


def vote_table(question: Question) -> list[dict]:
    """Per option letter: votes (vote_counts, counted per letter) and share."""
    votes = {k.upper(): int(v or 0) for k, v in (question.vote_counts or {}).items()}
    total = sum(votes.values())
    return [{"letter": letter, "votes": votes.get(letter, 0),
             "share": (votes.get(letter, 0) / total) if total else 0.0}
            for letter in (question.options or {})]


def selection_table(question: Question) -> list[dict]:
    """Answers chosen in the discussion ('Selected Answer'), most frequent first."""
    counts_ = {k: int(v or 0) for k, v in (question.selection_counts or {}).items()}
    total = sum(counts_.values())
    return [{"answer": k, "count": n, "share": n / total if total else 0.0}
            for k, n in sorted(counts_.items(), key=lambda kv: (-kv[1], kv[0]))]


def save_override(question: Question, letters: str, answer_text: str, note: str,
                  user_id: int | None) -> None:
    """Set the corrected answer (letters and/or text) and clear the review flag."""
    valid = set(question.options or {})
    letters = "".join(sorted({c for c in letters.upper() if c in valid}))
    if not letters and not answer_text.strip():
        raise ValueError("Bitte Antwortbuchstaben wählen oder einen Antworttext eingeben.")
    now = utcnow()
    if question.override is None:
        question.override = AnswerOverride(created_at=now)
    question.override.answer = letters or None
    question.override.answer_text = answer_text.strip() or None
    question.override.items = None  # a normal correction replaces a drag & drop set-up
    question.override.note = note.strip() or None
    question.override.user_id = user_id
    question.override.updated_at = now
    question.needs_review = False
    question.review_reason = None


# ------------------------------------------------------------------ drag & drop set-up


def save_ordering(question: Question, spec_text: str, note: str, user_id: int | None) -> None:
    """Set up an ordering question from the set-up text (see ``ordering.parse_spec``)."""
    spec = ordering.parse_spec(spec_text)
    now = utcnow()
    if question.override is None:
        question.override = AnswerOverride(created_at=now)
    question.override.items = spec.items
    question.override.answer = spec.answer
    question.override.answer_text = None
    question.override.note = note.strip() or None
    question.override.user_id = user_id
    question.override.updated_at = now
    question.needs_review = False
    question.review_reason = None


def image_paths(question: Question, media_dir: Path, role: str) -> list[Path]:
    imgs = sorted((i for i in question.images if i.role == role), key=lambda i: i.position)
    return [media_dir / i.file_name for i in imgs]


def ordering_prefill(question: Question, media_dir: Path, run_ocr: bool = True,
                     use: str | None = None) -> dict:
    """Suggestions for the set-up form: OCR items of the exhibit (left column), the
    sequence of the solution image (right column), sequences from the discussion.

    ``use`` picks the order for the prefill: ``"d<N>"`` = discussion sequence N,
    ``"img"`` = solution image; default: saved set-up, else best discussion sequence,
    else solution image."""
    sequences = ordering.discussion_sequences(question.discussion)
    ocr_available = ordering.tesseract_available()
    ocr_items: list[str] = []
    ocr_answer: list[str] = []
    if run_ocr and ocr_available:
        ocr_items = ordering.ocr_items(image_paths(question, media_dir, "question"))
        ocr_answer = ordering.ocr_items(image_paths(question, media_dir, "answer"), side="right")
    saved = question.ordering_items
    lines = list(saved.values()) if saved else ocr_items
    chosen: list[str] | None = None
    source = ""
    use_step_text = False
    if use and use[:1] in "dt" and use[1:].isdigit() and int(use[1:]) < len(sequences):
        chosen, source = sequences[int(use[1:])]["steps"], "discussion"
        use_step_text = use[0] == "t"
    elif use == "img" and ocr_answer:
        chosen, source = ocr_answer, "solution image"
    if chosen is not None:
        text = ordering.format_prefill(lines, chosen, use_step_text)
    elif saved:
        text, source = ordering.format_spec(saved, question.effective_answer or ""), "saved"
    elif sequences:
        text, source = ordering.format_prefill(lines, sequences[0]["steps"]), "discussion"
    elif ocr_answer:
        text, source = ordering.format_prefill(lines, ocr_answer), "solution image"
    else:
        text, source = ordering.format_prefill(lines, []), "ocr" if lines else ""
    # Suggestions that lead to the same set-up text are merged; the template marks the
    # one that matches the current text.
    merged: list[dict] = []
    for i, seq in enumerate(sequences):
        seq_text = ordering.format_prefill(lines, seq["steps"])
        same = next((m for m in merged if m["text"] == seq_text), None)
        if same is not None:
            same["score"] += seq["score"]
            same["comments"] += seq["comments"]
            same["variants"] += 1
            continue
        merged.append({**seq, "use": f"d{i}", "use_text": f"t{i}", "text": seq_text,
                       "step_text": ordering.format_prefill(lines, seq["steps"], True),
                       "variants": 1})
    img_text = ordering.format_prefill(lines, ocr_answer) if ocr_answer else None
    return {"text": text, "source": source, "sequences": merged, "img_text": img_text, "ocr_items": ocr_items,
            "ocr_answer": ocr_answer, "ocr_available": ocr_available, "ocr_ran": run_ocr,
            "steps": ordering.step_count(question.text)}
