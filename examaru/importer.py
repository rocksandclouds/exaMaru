"""Import of scraper files: upsert by URL, archive missing questions, report."""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from examaru.models import Exam, Import, Question, utcnow
from examaru.parsing import (
    ParsedQuestion,
    ParseError,
    clean_ws,
    exam_code_from_filename,
    load_records,
    looks_partial,
    parse_question,
)


class ImportFailed(Exception):
    """The file as a whole cannot be imported."""


def _norm_code(code: str | None) -> str:
    return clean_ws(code).upper()


def resolve_exam_code(parsed: list[ParsedQuestion], filename: str, explicit: str | None) -> str:
    if explicit and clean_ws(explicit):
        return clean_ws(explicit)
    codes = Counter(p.exam_code for p in parsed if p.exam_code)
    if codes:
        return codes.most_common(1)[0][0]
    from_name = exam_code_from_filename(filename) if filename else None
    if from_name:
        return from_name
    raise ImportFailed("Prüfung konnte weder aus den Daten noch aus dem Dateinamen ermittelt werden")


def get_or_create_exam(session: Session, code: str, vendor: str | None = None) -> Exam:
    exam = session.scalar(select(Exam).where(func.upper(Exam.code) == _norm_code(code)))
    if exam is None:
        exam = Exam(code=clean_ws(code), vendor=vendor)
        session.add(exam)
        session.flush()
    elif vendor and not exam.vendor:
        exam.vendor = vendor
    return exam


def _apply_scraped(q: Question, p: ParsedQuestion) -> None:
    """Copy all scraped/derived fields. Never touches the override."""
    q.question_no = p.question_no
    q.topic = p.topic
    q.number = p.number
    if q.text != p.text or q.options != p.options:
        q.emails = None  # decoded addresses belong to the old text; restore again
    q.text = p.text
    q.options = p.options
    q.kind = p.kind
    q.choose_count = p.choose_count
    q.community_answer = p.community_answer
    q.community_consensus = p.community_consensus
    q.answer_basis = p.answer_basis
    q.community_answer_raw = p.community_answer_raw
    q.most_voted = p.most_voted
    q.vote_counts = p.vote_counts
    q.selection_counts = p.selection_counts
    q.discussion = [c.as_dict() for c in p.discussion]
    q.content_hash = p.content_hash


def _review_reason(q: Question, p: ParsedQuestion) -> str:
    parts = []
    if clean_ws(q.text) != p.text or (q.options or {}) != p.options:
        parts.append("Fragetext/Optionen geändert")
    if (q.community_answer or None) != (p.community_answer or None):
        parts.append(
            f"Community-Antwort geändert ({q.community_answer or '–'} → {p.community_answer or '–'})"
        )
    return "; ".join(parts) or "Inhalt geändert"


def import_questions(
    session: Session,
    data: bytes | str,
    filename: str = "",
    exam_code: str | None = None,
    is_partial: bool | None = None,
    user_id: int | None = None,
    source: str = "web",
) -> Import:
    """Import one scraper file. Flushes, but the caller commits."""
    try:
        records = load_records(data)
    except ParseError as exc:
        raise ImportFailed(str(exc)) from exc
    if is_partial is None:
        is_partial = looks_partial(filename)

    errors: list[dict[str, Any]] = []
    parsed: list[tuple[int, ParsedQuestion]] = []
    urls_in_file: set[str] = set()
    for index, record in enumerate(records):
        url = clean_ws(record.get("url")) if isinstance(record, dict) else ""
        if url:
            urls_in_file.add(url)
        try:
            parsed.append((index, parse_question(record)))
        except ParseError as exc:
            errors.append({"index": index, "url": url or None, "error": str(exc)})

    code = resolve_exam_code([p for _, p in parsed], filename, exam_code)
    vendors = Counter(p.vendor for _, p in parsed if p.vendor)
    exam = get_or_create_exam(session, code, vendors.most_common(1)[0][0] if vendors else None)

    imp = Import(exam_id=exam.id, filename=filename, is_partial=is_partial, source=source,
                 user_id=user_id, started_at=utcnow())
    session.add(imp)
    session.flush()

    # Validate exam membership and duplicates.
    valid: dict[str, ParsedQuestion] = {}
    for index, p in parsed:
        if p.exam_code and _norm_code(p.exam_code) != _norm_code(exam.code):
            errors.append({"index": index, "url": p.url,
                           "error": f"Frage gehört zur Prüfung {p.exam_code}, nicht {exam.code}"})
            continue
        if p.url in valid:
            errors.append({"index": index, "url": p.url, "error": "URL doppelt in der Datei"})
            continue
        valid[p.url] = p

    existing = {
        q.url: q
        for q in session.scalars(
            select(Question)
            .where(Question.url.in_(list(valid)))
            .options(selectinload(Question.override))
        )
    } if valid else {}

    details: dict[str, list[Any]] = {k: [] for k in
                                     ("new", "changed", "archived", "reactivated", "needs_review")}
    counts = Counter()
    now = utcnow()
    for url, p in valid.items():
        q = existing.get(url)
        if q is not None and q.exam_id != exam.id:
            errors.append({"index": None, "url": url,
                           "error": "URL gehört bereits zu einer anderen Prüfung"})
            continue
        if q is None:
            q = Question(exam_id=exam.id, url=url, created_at=now, content_changed_at=now)
            _apply_scraped(q, p)
            q.updated_at = now
            q.last_import_id = imp.id
            session.add(q)
            counts["new"] += 1
            details["new"].append(url)
            continue

        if q.is_archived:
            q.is_archived = False
            q.archived_at = None
            counts["reactivated"] += 1
            details["reactivated"].append(url)
        if q.content_hash != p.content_hash:
            if q.override is not None:
                reason = _review_reason(q, p)
                q.needs_review = True
                q.review_reason = reason
                counts["needs_review"] += 1
                details["needs_review"].append({"url": url, "reason": reason})
            counts["changed"] += 1
            details["changed"].append(url)
            q.content_changed_at = now
        else:
            counts["unchanged"] += 1
        _apply_scraped(q, p)
        q.updated_at = now
        q.last_import_id = imp.id

    # Archive questions missing in a complete file. Never for partial files and
    # never when not a single question could be read (protects against bad files).
    if not is_partial and valid:
        missing = session.scalars(
            select(Question).where(
                Question.exam_id == exam.id,
                Question.is_archived.is_(False),
                Question.url.not_in(urls_in_file),
            )
        ).all()
        for q in missing:
            q.is_archived = True
            q.archived_at = now
            counts["archived"] += 1
            details["archived"].append(q.url)

    imp.count_new = counts["new"]
    imp.count_changed = counts["changed"]
    imp.count_unchanged = counts["unchanged"]
    imp.count_archived = counts["archived"]
    imp.count_reactivated = counts["reactivated"]
    imp.count_needs_review = counts["needs_review"]
    imp.count_errors = len(errors)
    imp.details = {**details, "errors": errors, "total_records": len(records)}
    imp.finished_at = utcnow()
    session.flush()
    return imp


def format_report(imp: Import, exam_code: str) -> str:
    mode = "partiell (keine Archivierung)" if imp.is_partial else "vollständig"
    lines = [
        f"Import #{imp.id} – Prüfung {exam_code} – {imp.filename or '(ohne Dateiname)'} – {mode}",
        f"  neu:            {imp.count_new}",
        f"  geändert:       {imp.count_changed}",
        f"  unverändert:    {imp.count_unchanged}",
        f"  archiviert:     {imp.count_archived}",
        f"  reaktiviert:    {imp.count_reactivated}",
        f"  zu prüfen:      {imp.count_needs_review}",
        f"  Fehler:         {imp.count_errors}",
    ]
    for err in imp.details.get("errors", [])[:50]:
        where = err.get("url") or f"Eintrag {err.get('index')}"
        lines.append(f"    ! {where}: {err.get('error')}")
    return "\n".join(lines)
