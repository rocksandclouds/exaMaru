"""Dashboard, study rounds, hidden questions, statistics, media."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from examaru.config import get_settings
from examaru.leitner import MODES
from examaru.models import CardState, Exam, Question, QuestionImage, StudyRound, User, utcnow
from examaru.ordering import is_candidate
from examaru.stats import exam_overviews, exam_stats
from examaru.study import (
    TYPED_MAX,
    StudyError,
    advance,
    answer_at_position,
    can_review,
    current_item,
    hide_answered,
    last_review_position,
    mark_known,
    option_view,
    ordering_view,
    round_summary,
    self_rate,
    set_hidden,
    start_round,
    submit_answer,
    unhide_all,
)
from examaru.web.common import current_user, flash, get_db, opt_int, redirect, render

router = APIRouter()


@router.get("/")
def dashboard(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    overviews = exam_overviews(db, user.id)
    # Pre-select the shuffle switches as in the user's last round.
    last = db.scalar(select(StudyRound).where(StudyRound.user_id == user.id)
                     .order_by(StudyRound.created_at.desc()).limit(1))
    return render(request, "dashboard.html", {
        "overviews": overviews,
        "shuffle_questions": bool(last and last.shuffle_questions),
        "shuffle_options": bool(last and last.shuffle_options),
    })


@router.post("/study/start")
def study_start(
    request: Request,
    exam_id: int = Form(...),
    mode: str = Form("leitner"),
    size: int = Form(20),
    shuffle_questions: str = Form(""),
    shuffle_options: str = Form(""),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if db.get(Exam, exam_id) is None:
        raise HTTPException(404)
    try:
        rnd = start_round(db, user.id, exam_id, mode, size,
                          shuffle_questions=bool(shuffle_questions),
                          shuffle_options=bool(shuffle_options))
    except StudyError as exc:
        flash(request, str(exc), "error")
        return redirect("/")
    db.commit()
    return redirect(f"/study/{rnd.id}")


def _get_round(db: Session, rid: int, user: User) -> StudyRound:
    rnd = db.get(StudyRound, rid)
    if rnd is None or rnd.user_id != user.id:
        raise HTTPException(404, "Runde nicht gefunden")
    return rnd


def _load_question(db: Session, qid: int) -> Question:
    q = db.scalar(
        select(Question)
        .where(Question.id == qid)
        .options(selectinload(Question.override), selectinload(Question.images),
                 selectinload(Question.exam))
    )
    if q is None:
        raise HTTPException(404, "Frage nicht gefunden")
    return q


def _ordering_context(question: Question, rnd: StudyRound, answer) -> dict:
    items = question.ordering_items or {}
    correct_seq = question.effective_answer or ""
    given = (answer.selected or "") if answer else ""
    return {
        "pool": ordering_view(question, rnd),
        "steps": len(correct_seq),
        "given": [{"letter": c, "text": items.get(c, "?"),
                   "ok": i < len(correct_seq) and correct_seq[i] == c}
                  for i, c in enumerate(given)],
        "correct": [{"letter": c, "text": items.get(c, "?")} for c in correct_seq],
        "distractors": [t for c, t in items.items() if c not in correct_seq],
    }


@router.get("/study/{rid}")
def study_view(rid: int, request: Request, reveal: int = 0, mine: str = "",
               user: User = Depends(current_user), db: Session = Depends(get_db)):
    rnd = _get_round(db, rid, user)
    item = current_item(rnd)
    if item is None:
        if rnd.finished_at is None:
            rnd.finished_at = utcnow()
            db.commit()
        return render(request, "study_done.html",
                      {"rnd": rnd, "summary": round_summary(db, rnd), "exam": rnd.exam,
                       "back_pos": last_review_position(db, rnd)})
    question = _load_question(db, item["qid"])
    answer = answer_at_position(db, rnd)
    state = db.get(CardState, (user.id, question.id))
    upcoming_repeat = any(i["qid"] == question.id and i.get("repeat")
                          for i in rnd.queue[rnd.position + 1:])
    discussion = sorted(question.discussion or [], key=lambda c: -int(c.get("upvotes") or 0))
    settings = get_settings()
    options = option_view(question, rnd)
    labels = {o["letter"]: o["label"] for o in options}
    kind = question.effective_kind
    ordering = _ordering_context(question, rnd, answer) if kind == "ordering" else None
    typed = (answer.typed if answer is not None else mine.strip()[:TYPED_MAX]) or ""
    return render(request, "study.html", {
        "ordering": ordering,
        "dd_candidate": kind == "flashcard" and is_candidate(question.text),
        "typed": typed,
        "options": options,
        "labels": labels if any(k != v for k, v in labels.items()) else None,
        "rnd": rnd,
        "item": item,
        "q": question,
        "answer": answer,
        "state": state,
        "reveal": bool(reveal) or answer is not None,
        "kind": kind,
        "upcoming_repeat": upcoming_repeat,
        "discussion": discussion,
        "disputed": question.is_disputed(settings.disputed_threshold),
        "question_images": [i for i in question.images if i.role == "question"],
        "answer_images": [i for i in question.images if i.role == "answer"],
        "selected": set(answer.selected or "") if answer else set(),
        "correct_letters": set(question.effective_answer or ""),
        "progress_pos": rnd.position + 1,
        "progress_total": len(rnd.queue),
        "back_pos": last_review_position(db, rnd),
    })


@router.get("/study/{rid}/review/{pos}")
def study_review(rid: int, pos: int, request: Request, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    """Look back at an already answered question of the round (read-only, can be hidden)."""
    rnd = _get_round(db, rid, user)
    if not can_review(db, rnd, pos):
        return redirect(f"/study/{rid}")
    item = rnd.queue[pos]
    question = _load_question(db, item["qid"])
    answer = answer_at_position(db, rnd, pos)
    state = db.get(CardState, (user.id, question.id))
    discussion = sorted(question.discussion or [], key=lambda c: -int(c.get("upvotes") or 0))
    settings = get_settings()
    options = option_view(question, rnd, pos)
    labels = {o["letter"]: o["label"] for o in options}
    prev_pos = next((p for p in range(pos - 1, -1, -1) if can_review(db, rnd, p)), None)
    next_pos = next((p for p in range(pos + 1, len(rnd.queue)) if can_review(db, rnd, p)), None)
    kind = question.effective_kind
    return render(request, "study_review.html", {
        "ordering": _ordering_context(question, rnd, answer) if kind == "ordering" else None,
        "typed": answer.typed or "",
        "options": options,
        "labels": labels if any(k != v for k, v in labels.items()) else None,
        "rnd": rnd,
        "item": item,
        "pos": pos,
        "q": question,
        "answer": answer,
        "state": state,
        "kind": kind,
        "discussion": discussion,
        "disputed": question.is_disputed(settings.disputed_threshold),
        "question_images": [i for i in question.images if i.role == "question"],
        "answer_images": [i for i in question.images if i.role == "answer"],
        "selected": set(answer.selected or ""),
        "correct_letters": set(question.effective_answer or ""),
        "progress_pos": pos + 1,
        "progress_total": len(rnd.queue),
        "prev_pos": prev_pos,
        "next_pos": next_pos,
    })


@router.post("/study/{rid}/review/{pos}/hide")
def study_review_hide(rid: int, pos: int, request: Request, hidden: int = Form(1),
                      user: User = Depends(current_user), db: Session = Depends(get_db)):
    """'Weiß ich' (or undo) for a question looked at again."""
    rnd = _get_round(db, rid, user)
    if not can_review(db, rnd, pos):
        return redirect(f"/study/{rid}")
    qid = rnd.queue[pos]["qid"]
    if hidden:
        hide_answered(db, rnd, qid)
        flash(request, "Frage ausgeblendet („Weiß ich“).", "info")
    else:
        set_hidden(db, user.id, qid, False)
        flash(request, "Frage wieder eingeblendet.", "success")
    db.commit()
    return redirect(f"/study/{rid}/review/{pos}")


def _check_current(rnd: StudyRound, qid: int) -> None:
    item = current_item(rnd)
    if item is None or item["qid"] != qid:
        raise StudyError("Diese Frage ist nicht mehr an der Reihe.")


@router.post("/study/{rid}/answer")
async def study_answer(rid: int, request: Request, user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    form = await request.form()
    rnd = _get_round(db, rid, user)
    try:
        qid = int(form.get("qid") or 0)
        _check_current(rnd, qid)
        selected = "".join(str(v) for v in form.getlist("opt"))
        submit_answer(db, rnd, _load_question(db, qid), selected)
        db.commit()
    except (StudyError, ValueError) as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return redirect(f"/study/{rid}")


@router.post("/study/{rid}/self")
def study_self(rid: int, request: Request, qid: int = Form(...), knew: int = Form(...),
               mine: str = Form(""), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    rnd = _get_round(db, rid, user)
    try:
        _check_current(rnd, qid)
        self_rate(db, rnd, _load_question(db, qid), bool(knew), typed=mine)
        db.commit()
    except StudyError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return redirect(f"/study/{rid}")


@router.post("/study/{rid}/known")
def study_known(rid: int, request: Request, qid: int = Form(...),
                user: User = Depends(current_user), db: Session = Depends(get_db)):
    rnd = _get_round(db, rid, user)
    try:
        _check_current(rnd, qid)
        question = _load_question(db, qid)
        if answer_at_position(db, rnd) is None:
            mark_known(db, rnd, question)
        else:
            # Already answered: just hide and drop pending repeats.
            hide_answered(db, rnd, qid)
            advance(rnd)
        db.commit()
        flash(request, "Frage ausgeblendet („Weiß ich“).", "info")
    except StudyError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return redirect(f"/study/{rid}")


@router.post("/study/{rid}/next")
def study_next(rid: int, pos: int = Form(...), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    rnd = _get_round(db, rid, user)
    # `pos` guards against double submits advancing twice.
    if rnd.finished_at is None and pos == rnd.position and answer_at_position(db, rnd) is not None:
        advance(rnd)
        db.commit()
    return redirect(f"/study/{rid}")


@router.post("/study/{rid}/end")
def study_end(rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    rnd = _get_round(db, rid, user)
    if rnd.finished_at is None:
        rnd.finished_at = utcnow()
        db.commit()
    return redirect(f"/study/{rid}")


# ------------------------------------------------------------ hidden questions


@router.get("/hidden")
def hidden_list(request: Request, exam: str = "", user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    exam = opt_int(exam)
    stmt = (
        select(Question, CardState)
        .join(CardState, CardState.question_id == Question.id)
        .where(CardState.user_id == user.id, CardState.hidden.is_(True))
        .options(selectinload(Question.exam))
        .order_by(Question.exam_id, Question.topic, Question.number)
    )
    if exam:
        stmt = stmt.where(Question.exam_id == exam)
    rows = db.execute(stmt).all()
    exams = db.scalars(select(Exam).order_by(Exam.code)).all()
    return render(request, "hidden.html", {"rows": rows, "exams": exams, "exam_id": exam})


@router.post("/hidden/{qid}/unhide")
def hidden_unhide(qid: int, request: Request, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    set_hidden(db, user.id, qid, False)
    db.commit()
    flash(request, "Frage wieder eingeblendet.", "success")
    return redirect(request.headers.get("referer") or "/hidden")


@router.post("/hidden/unhide-all")
def hidden_unhide_all(request: Request, exam_id: int | None = Form(None),
                      user: User = Depends(current_user), db: Session = Depends(get_db)):
    count = unhide_all(db, user.id, exam_id or None)
    db.commit()
    flash(request, f"{count} Frage(n) wieder eingeblendet.", "success")
    return redirect("/hidden")


# ------------------------------------------------------------------ statistics


@router.get("/stats")
def stats_view(request: Request, exam: str = "", user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    exam = opt_int(exam)
    overviews = exam_overviews(db, user.id)
    selected = next((o for o in overviews if o.exam.id == exam), overviews[0] if overviews else None)
    stats = exam_stats(db, user.id, selected) if selected else None
    return render(request, "stats.html", {"overviews": overviews, "selected": selected,
                                          "stats": stats})


# ----------------------------------------------------------------------- media

_MEDIA_NAME = re.compile(r"^[a-f0-9]{16,64}\.[a-z0-9]{2,5}$")


@router.get("/media/{name}")
def media(name: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not _MEDIA_NAME.match(name):
        raise HTTPException(404)
    image = db.scalar(select(QuestionImage).where(QuestionImage.file_name == name).limit(1))
    path = get_settings().media_dir / name
    if image is None or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type=image.content_type or None,
                        headers={"Cache-Control": "private, max-age=86400"})


__all__ = ["router", "MODES"]
