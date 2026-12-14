"""Study rounds: building rounds, answering, Leitner state updates (DB layer)."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from examaru import leitner
from examaru.config import Settings, get_settings
from examaru.models import (
    CardState,
    Question,
    RoundAnswer,
    StudyRound,
    UserExamProgress,
    utcnow,
)


class StudyError(ValueError):
    pass


@dataclass
class AnswerOutcome:
    correct: bool | None
    selected: str
    repeat_queued: bool


# Options that refer to other options by position or letter must keep their order.
_ORDER_BOUND_RE = re.compile(
    r"(?i:\b(?:all|none|both|neither) of (?:the )?(?:above|below|these|them|options|answers)\b)"
    r"|(?i:\b(?:answers?|options?|choices?)) [A-H]\b"
    r"|\b[A-H] (?:and|or|&) [A-H]\b"
)


def option_order(letters: list[str], seed: str, texts: list[str] | None = None) -> list[str]:
    """Random but reproducible order of option letters (same seed → same order)."""
    letters = list(letters)
    if texts and any(_ORDER_BOUND_RE.search(t or "") for t in texts):
        return letters
    random.Random(seed).shuffle(letters)
    return letters


def option_view(question: Question, rnd: StudyRound | None,
                position: int | None = None) -> list[dict]:
    """Options as shown: ``letter`` (original, used for grading and the discussion),
    ``label`` (shown) and ``text``. With shuffled options the labels are A, B, C … in the
    new order; the seed includes the position so a repeat shows a new order. ``position``
    defaults to the round's current position (other values: looking back)."""
    options = question.display_options or {}
    letters = list(options)
    if rnd is not None and rnd.shuffle_options and len(letters) > 1:
        pos = rnd.position if position is None else position
        order = option_order(letters, f"{rnd.id}:{pos}:{question.id}",
                             list(options.values()))
        return [{"letter": orig, "label": chr(ord("A") + i), "text": options[orig]}
                for i, orig in enumerate(order)]
    return [{"letter": letter, "label": letter, "text": text} for letter, text in options.items()]


def ordering_view(question: Question, rnd: StudyRound | None) -> list[dict]:
    """Items of an ordering question in a random (seeded, reproducible) pool order:
    ``letter`` (stored), ``key`` (shortcut 1–9) and ``text``. Always shuffled, otherwise
    the set-up order could give the answer away."""
    items = question.ordering_items or {}
    letters = list(items)
    seed = f"{rnd.id}:{rnd.position}:{question.id}" if rnd is not None else str(question.id)
    random.Random(seed).shuffle(letters)
    return [{"letter": letter, "key": i + 1, "text": items[letter]}
            for i, letter in enumerate(letters)]


def load_cards(session: Session, user_id: int, exam_id: int) -> list[leitner.CardInfo]:
    rows = session.execute(
        select(Question.id, Question.topic, Question.number, CardState)
        .outerjoin(
            CardState,
            (CardState.question_id == Question.id) & (CardState.user_id == user_id),
        )
        .where(Question.exam_id == exam_id, Question.is_archived.is_(False))
    ).all()
    cards = []
    for qid, topic, number, state in rows:
        if state is None:
            cards.append(leitner.CardInfo(qid=qid, topic=topic, number=number))
        else:
            cards.append(
                leitner.CardInfo(
                    qid=qid,
                    topic=topic,
                    number=number,
                    box=state.box if state.times_seen else None,
                    last_round=state.last_round,
                    times_seen=state.times_seen,
                    times_wrong=state.times_wrong,
                    last_result=state.last_result,
                    hidden=state.hidden,
                )
            )
    return cards


def get_progress(session: Session, user_id: int, exam_id: int) -> UserExamProgress:
    progress = session.get(UserExamProgress, (user_id, exam_id))
    if progress is None:
        progress = UserExamProgress(user_id=user_id, exam_id=exam_id, round_counter=0)
        session.add(progress)
        session.flush()
    return progress


def get_active_round(session: Session, user_id: int, exam_id: int | None = None) -> StudyRound | None:
    stmt = select(StudyRound).where(StudyRound.user_id == user_id, StudyRound.finished_at.is_(None))
    if exam_id is not None:
        stmt = stmt.where(StudyRound.exam_id == exam_id)
    return session.scalar(stmt.order_by(StudyRound.created_at.desc()))


def start_round(
    session: Session,
    user_id: int,
    exam_id: int,
    mode: str,
    size: int | None = None,
    settings: Settings | None = None,
    shuffle_questions: bool = False,
    shuffle_options: bool = False,
    rng: random.Random | None = None,
) -> StudyRound:
    settings = settings or get_settings()
    if mode not in leitner.MODES:
        raise StudyError(f"Unbekannter Modus: {mode}")
    size = max(1, min(int(size or settings.default_round_size), 200))

    # Only one open round per user and exam.
    for open_round in session.scalars(
        select(StudyRound).where(StudyRound.user_id == user_id, StudyRound.exam_id == exam_id,
                                 StudyRound.finished_at.is_(None))
    ):
        open_round.finished_at = utcnow()
    progress = get_progress(session, user_id, exam_id)
    round_no = progress.round_counter + 1
    cards = load_cards(session, user_id, exam_id)

    if mode == leitner.MODE_LEITNER:
        qids = leitner.select_leitner(cards, round_no, size, settings.intervals,
                                      settings.new_card_ratio)
    elif mode == leitner.MODE_WRONG:
        qids = leitner.select_wrong(cards, size)
    elif mode == leitner.MODE_NEW:
        qids = leitner.select_new(cards, size)
    else:
        after = None
        if progress.seq_topic is not None or progress.seq_number is not None:
            big = 10**9
            after = (
                progress.seq_topic if progress.seq_topic is not None else big,
                progress.seq_number if progress.seq_number is not None else big,
                big,
            )
        qids = leitner.select_sequential(cards, size, after)
        if qids:
            by_id = {c.qid: c for c in cards}
            last_card = by_id[qids[-1]]
            progress.seq_topic, progress.seq_number = last_card.topic, last_card.number

    if not qids:
        raise StudyError("Für diesen Modus gibt es aktuell keine Fragen.")
    if shuffle_questions:
        # Selection stays the same (e.g. due cards first), only the order changes.
        qids = list(qids)
        (rng or random.Random()).shuffle(qids)
    progress.round_counter = round_no
    rnd = StudyRound(user_id=user_id, exam_id=exam_id, mode=mode, size=size, round_no=round_no,
                     queue=leitner.make_queue(qids), position=0,
                     shuffle_questions=shuffle_questions, shuffle_options=shuffle_options)
    session.add(rnd)
    session.flush()
    return rnd


def current_item(rnd: StudyRound) -> dict | None:
    if rnd.finished_at is not None or rnd.position >= len(rnd.queue):
        return None
    return rnd.queue[rnd.position]


def answer_at_position(session: Session, rnd: StudyRound,
                       position: int | None = None) -> RoundAnswer | None:
    pos = rnd.position if position is None else position
    return session.scalar(
        select(RoundAnswer).where(RoundAnswer.round_id == rnd.id, RoundAnswer.position == pos)
    )


def can_review(session: Session, rnd: StudyRound, position: int) -> bool:
    """A position can be looked at again once it was answered and the round moved on
    (or ended)."""
    if position < 0 or position >= len(rnd.queue):
        return False
    if rnd.finished_at is None and position >= rnd.position:
        return False
    return answer_at_position(session, rnd, position) is not None


def last_review_position(session: Session, rnd: StudyRound) -> int | None:
    """Last answered position before the current one (or the last one of an ended round)."""
    start = rnd.position if rnd.finished_at is None else len(rnd.queue)
    for pos in range(min(start, len(rnd.queue)) - 1, -1, -1):
        if answer_at_position(session, rnd, pos) is not None:
            return pos
    return None


def _get_state(session: Session, user_id: int, question_id: int) -> CardState:
    state = session.get(CardState, (user_id, question_id))
    if state is None:
        state = CardState(user_id=user_id, question_id=question_id, box=1, last_round=0,
                          times_seen=0, times_correct=0, times_wrong=0, hidden=False)
        session.add(state)
    return state


def apply_result(state: CardState, correct: bool, round_no: int) -> None:
    """Leitner transition for the first answer of a question in a round."""
    state.box = leitner.next_box(state.box if state.times_seen else None, correct)
    state.last_round = round_no
    state.times_seen = (state.times_seen or 0) + 1
    if correct:
        state.times_correct = (state.times_correct or 0) + 1
    else:
        state.times_wrong = (state.times_wrong or 0) + 1
    state.last_result = correct
    state.last_answered_at = utcnow()


def _record(
    session: Session,
    rnd: StudyRound,
    question: Question,
    selected: str,
    correct: bool | None,
    action: str,
    settings: Settings,
    typed: str | None = None,
) -> AnswerOutcome:
    item = current_item(rnd)
    if item is None or item["qid"] != question.id:
        raise StudyError("Diese Frage ist nicht (mehr) an der Reihe.")
    if answer_at_position(session, rnd) is not None:
        raise StudyError("Diese Frage wurde bereits beantwortet.")
    is_repeat = bool(item.get("repeat"))
    if correct is not None and not is_repeat:
        apply_result(_get_state(session, rnd.user_id, question.id), correct, rnd.round_no)
    repeat_queued = False
    if correct is False:
        repeat_queued = leitner.insert_repeat(rnd.queue, rnd.position,
                                              settings.repeat_wrong_after,
                                              settings.max_repeats_per_round)
        flag_modified(rnd, "queue")
    session.add(RoundAnswer(round_id=rnd.id, user_id=rnd.user_id, question_id=question.id,
                            position=rnd.position, selected=selected or None, correct=correct,
                            action=action, is_repeat=is_repeat, typed=typed or None))
    session.flush()
    return AnswerOutcome(correct=correct, selected=selected, repeat_queued=repeat_queued)


def submit_answer(session: Session, rnd: StudyRound, question: Question, selected: str,
                  settings: Settings | None = None) -> AnswerOutcome:
    settings = settings or get_settings()
    kind = question.effective_kind
    if kind == "flashcard":
        raise StudyError("Lernkarten werden selbst bewertet.")
    if kind == "ordering":
        return _submit_ordering(session, rnd, question, selected, settings)
    valid = set(question.options or {})
    norm = "".join(sorted({c for c in selected.upper() if c in valid}))
    if not norm:
        raise StudyError("Bitte mindestens eine Antwort wählen.")
    correct = leitner.grade(norm, question.effective_answer)
    return _record(session, rnd, question, norm, correct, "answer", settings)


def _submit_ordering(session: Session, rnd: StudyRound, question: Question, selected: str,
                     settings: Settings) -> AnswerOutcome:
    """Ordering: ``selected`` is the sequence of item letters; order matters."""
    valid = set(question.ordering_items or {})
    seq: list[str] = []
    for c in selected.upper():
        if c in valid and c not in seq:
            seq.append(c)
    if not seq:
        raise StudyError("Bitte mindestens ein Element in den Antwortbereich ziehen.")
    sequence = "".join(seq)[:16]
    correct = sequence == (question.effective_answer or "")
    return _record(session, rnd, question, sequence, correct, "answer", settings)


TYPED_MAX = 4000


def self_rate(session: Session, rnd: StudyRound, question: Question, knew: bool,
              settings: Settings | None = None, typed: str | None = None) -> AnswerOutcome:
    settings = settings or get_settings()
    typed = (typed or "").strip()[:TYPED_MAX] or None
    return _record(session, rnd, question, "", bool(knew), "self", settings, typed=typed)


def mark_known(session: Session, rnd: StudyRound, question: Question,
               settings: Settings | None = None) -> None:
    """'Weiß ich': hide the question permanently and move on."""
    settings = settings or get_settings()
    _record(session, rnd, question, "", None, "known", settings)
    # Drop pending repeats of this question.
    rnd.queue = rnd.queue[: rnd.position + 1] + [
        item for item in rnd.queue[rnd.position + 1:] if item["qid"] != question.id
    ]
    flag_modified(rnd, "queue")
    set_hidden(session, rnd.user_id, question.id, True)
    advance(rnd)


def hide_answered(session: Session, rnd: StudyRound, question_id: int) -> None:
    """'Weiß ich' for a question already answered in this round (the current one after the
    feedback, or an earlier one when looking back): hide it permanently and drop its
    repeats that are still pending. The Leitner result of the answer stays."""
    set_hidden(session, rnd.user_id, question_id, True)
    if rnd.finished_at is not None:
        return
    # The current item counts as pending if it has not been answered yet.
    first_pending = rnd.position + (1 if answer_at_position(session, rnd) is not None else 0)
    rnd.queue = rnd.queue[:first_pending] + [
        item for item in rnd.queue[first_pending:] if item["qid"] != question_id
    ]
    flag_modified(rnd, "queue")
    if rnd.position >= len(rnd.queue):
        rnd.finished_at = utcnow()


def advance(rnd: StudyRound) -> None:
    rnd.position += 1
    if rnd.position >= len(rnd.queue):
        rnd.finished_at = utcnow()


def set_hidden(session: Session, user_id: int, question_id: int, hidden: bool) -> None:
    state = _get_state(session, user_id, question_id)
    state.hidden = hidden
    state.hidden_at = utcnow() if hidden else None
    session.flush()


def unhide_all(session: Session, user_id: int, exam_id: int | None = None) -> int:
    stmt = update(CardState).where(CardState.user_id == user_id, CardState.hidden.is_(True))
    if exam_id is not None:
        stmt = stmt.where(CardState.question_id.in_(
            select(Question.id).where(Question.exam_id == exam_id)))
    result = session.execute(stmt.values(hidden=False, hidden_at=None),
                             execution_options={"synchronize_session": False})
    return result.rowcount or 0


def round_summary(session: Session, rnd: StudyRound) -> dict:
    answers = session.scalars(select(RoundAnswer).where(RoundAnswer.round_id == rnd.id)).all()
    first = [a for a in answers if not a.is_repeat]
    return {
        "total": len({a.question_id for a in answers}),
        "correct": sum(1 for a in first if a.correct is True),
        "wrong": sum(1 for a in first if a.correct is False),
        "known": sum(1 for a in first if a.action == "known"),
        "repeats": sum(1 for a in answers if a.is_repeat),
    }
