"""Clarify: work through questions without a reliable community answer (admins)."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from examaru import clarify
from examaru.config import get_settings
from examaru.models import Exam, Question, User
from examaru.ordering import is_candidate
from examaru.web.common import admin_user, flash, get_db, opt_int, redirect, render

router = APIRouter(prefix="/clarify")


def _params(exam: int | None, status: str) -> str:
    return urlencode({"exam": exam, "status": status} if exam else {"status": status})


def _status(status: str) -> str:
    return status if status in clarify.STATUSES else "open"


@router.get("")
def clarify_list(request: Request, exam: str = "", status: str = "open",
                 user: User = Depends(admin_user), db: Session = Depends(get_db)):
    threshold = get_settings().disputed_threshold
    exam = opt_int(exam)
    status = _status(status)
    rows = clarify.list_questions(db, status, threshold, exam)
    exams = db.scalars(select(Exam).order_by(Exam.code)).all()
    return render(request, "clarify_list.html", {
        "rows": rows, "exams": exams, "exam_id": exam, "status": status,
        "statuses": clarify.STATUSES, "counts": clarify.counts(db, threshold, exam),
        "threshold": threshold, "reason": lambda q: clarify.reason(q, threshold),
        "params": _params(exam, status),
    })


@router.get("/next")
def clarify_next(exam: str = "", status: str = "open", user: User = Depends(admin_user),
                 db: Session = Depends(get_db)):
    exam = opt_int(exam)
    status = _status(status)
    ids = clarify.ordered_ids(db, status, get_settings().disputed_threshold, exam)
    if not ids:
        return redirect(f"/clarify?{_params(exam, status)}")
    return redirect(f"{_detail_path(ids[0], status)}?{_params(exam, status)}")


def _detail_path(qid: int, status: str) -> str:
    return f"/clarify/{qid}/ordering" if status in clarify.ORDERING_STATUSES else f"/clarify/{qid}"


def _question(db: Session, qid: int) -> Question:
    q = db.scalar(select(Question).where(Question.id == qid).options(
        selectinload(Question.override), selectinload(Question.images), selectinload(Question.exam)))
    if q is None:
        raise HTTPException(404)
    return q


@router.get("/{qid}")
def clarify_detail(qid: int, request: Request, exam: str = "", status: str = "open",
                   user: User = Depends(admin_user), db: Session = Depends(get_db)):
    threshold = get_settings().disputed_threshold
    exam = opt_int(exam)
    status = _status(status)
    q = _question(db, qid)
    ids = clarify.ordered_ids(db, status, threshold, exam)
    discussion = sorted(q.discussion or [], key=lambda c: -int(c.get("upvotes") or 0))
    return render(request, "clarify_detail.html", {
        "q": q, "exam_id": exam, "status": status, "statuses": clarify.STATUSES,
        "params": _params(exam, status), "index": ids.index(q.id) + 1 if q.id in ids else None,
        "total": len(ids), "reason": clarify.reason(q, threshold),
        "disputed": q.is_disputed(threshold), "votes": clarify.vote_table(q),
        "selections": clarify.selection_table(q), "discussion": discussion,
        "question_images": [i for i in q.images if i.role == "question"],
        "answer_images": [i for i in q.images if i.role == "answer"],
    })


@router.post("/{qid}")
async def clarify_save(qid: int, request: Request, user: User = Depends(admin_user),
                       db: Session = Depends(get_db)):
    form = await request.form()
    exam = opt_int(str(form.get("exam") or ""))
    status = _status(str(form.get("status") or "open"))
    action = str(form.get("action") or "save")
    q = _question(db, qid)
    params = _params(exam, status)
    threshold = get_settings().disputed_threshold
    if action == "save":
        try:
            clarify.save_override(q, "".join(str(v) for v in form.getlist("opt")),
                                  str(form.get("answer_text") or ""), str(form.get("note") or ""),
                                  user.id)
        except ValueError as exc:
            flash(request, str(exc), "error")
            return redirect(f"/clarify/{qid}?{params}")
        db.commit()
        flash(request, f"{q.exam.code} {q.sort_label} geklärt – Antwort {q.effective_answer or 'als Text'} gespeichert.",
              "success")
    elif action == "reset" and q.override is not None:
        q.override = None
        q.needs_review = False
        q.review_reason = None
        db.commit()
        flash(request, f"{q.exam.code} {q.sort_label}: Klärung entfernt – wieder offen.", "info")
        return redirect(f"/clarify/{qid}?{_params(exam, 'open')}")
    nxt = clarify.next_id(db, q, status, threshold, exam)
    if nxt is None or nxt == qid:
        flash(request, "Alle Fragen in dieser Liste sind bearbeitet.", "success")
        return redirect(f"/clarify?{params}")
    return redirect(f"/clarify/{nxt}?{params}")


# ------------------------------------------------------------------ drag & drop set-up


@router.get("/{qid}/ordering")
def ordering_setup(qid: int, request: Request, exam: str = "", status: str = "dd_open",
                   ocr: int = 0, use: str = "", user: User = Depends(admin_user),
                   db: Session = Depends(get_db)):
    settings = get_settings()
    exam = opt_int(exam)
    status = _status(status)
    q = _question(db, qid)
    ids = clarify.ordered_ids(db, status, settings.disputed_threshold, exam)
    prefill = clarify.ordering_prefill(q, settings.media_dir,
                                       run_ocr=bool(ocr) or not q.ordering_items, use=use or None)
    discussion = sorted(q.discussion or [], key=lambda c: -int(c.get("upvotes") or 0))
    return render(request, "clarify_ordering.html", {
        "q": q, "exam_id": exam, "status": status, "statuses": clarify.STATUSES,
        "params": _params(exam, status), "index": ids.index(q.id) + 1 if q.id in ids else None,
        "total": len(ids), "prefill": prefill, "discussion": discussion,
        "question_images": [i for i in q.images if i.role == "question"],
        "answer_images": [i for i in q.images if i.role == "answer"],
        "candidate": is_candidate(q.text),
    })


@router.post("/{qid}/ordering")
async def ordering_save(qid: int, request: Request, user: User = Depends(admin_user),
                        db: Session = Depends(get_db)):
    form = await request.form()
    exam = opt_int(str(form.get("exam") or ""))
    status = _status(str(form.get("status") or "dd_open"))
    action = str(form.get("action") or "save")
    q = _question(db, qid)
    params = _params(exam, status)
    if action == "save":
        try:
            clarify.save_ordering(q, str(form.get("spec") or ""), str(form.get("note") or ""),
                                  user.id)
        except ValueError as exc:
            flash(request, str(exc), "error")
            return redirect(f"/clarify/{qid}/ordering?{params}")
        db.commit()
        flash(request, f"{q.exam.code} {q.sort_label}: Drag & Drop eingerichtet "
                       f"({len(q.effective_answer or '')} Schritte).", "success")
    elif action == "reset" and q.override is not None:
        q.override = None
        q.needs_review = False
        q.review_reason = None
        db.commit()
        flash(request, f"{q.exam.code} {q.sort_label}: Einrichtung entfernt – wieder Lernkarte.",
              "info")
        return redirect(f"/clarify/{qid}/ordering?{_params(exam, 'dd_open')}")
    nxt = clarify.next_id(db, q, status, get_settings().disputed_threshold, exam)
    if nxt is None or nxt == qid:
        flash(request, "Alle Fragen in dieser Liste sind bearbeitet.", "success")
        return redirect(f"/clarify?{params}")
    return redirect(f"{_detail_path(nxt, status)}?{params}")
