"""Admin area: imports, questions & corrections, users."""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from examaru.auth import UserError, create_user, set_password
from examaru.config import get_settings
from examaru.importer import ImportFailed, import_questions
from examaru.models import AnswerOverride, Exam, Import, Question, User, utcnow
from examaru.parsing import exam_code_from_filename, looks_partial
from examaru.web.common import admin_user, flash, get_db, redirect, render

router = APIRouter(prefix="/admin")
PAGE_SIZE = 50


# --------------------------------------------------------------------- imports


@router.get("/imports")
def imports_list(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    imports = db.scalars(
        select(Import).options(selectinload(Import.exam), selectinload(Import.user))
        .order_by(Import.started_at.desc()).limit(100)
    ).all()
    exams = db.scalars(select(Exam).order_by(Exam.code)).all()
    return render(request, "admin/imports.html", {"imports": imports, "exams": exams})


@router.post("/imports")
async def imports_upload(
    request: Request,
    file: UploadFile,
    exam_code: str = Form(""),
    partial: str = Form("auto"),
    user: User = Depends(admin_user),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    filename = file.filename or ""
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        flash(request, f"Datei ist größer als {settings.max_upload_mb} MB.", "error")
        return redirect("/admin/imports")
    is_partial = {"yes": True, "no": False}.get(partial)
    try:
        imp = import_questions(db, data, filename=filename, exam_code=exam_code.strip() or None,
                               is_partial=is_partial, user_id=user.id, source="web")
        db.commit()
    except ImportFailed as exc:
        db.rollback()
        flash(request, f"Import fehlgeschlagen: {exc}", "error")
        return redirect("/admin/imports")
    return redirect(f"/admin/imports/{imp.id}")


@router.get("/imports/{import_id}")
def import_detail(import_id: int, request: Request, user: User = Depends(admin_user),
                  db: Session = Depends(get_db)):
    imp = db.get(Import, import_id)
    if imp is None:
        raise HTTPException(404)
    urls = set()
    for key in ("new", "changed", "archived", "reactivated"):
        urls.update(imp.details.get(key, []))
    urls.update(i["url"] for i in imp.details.get("needs_review", []))
    questions = {q.url: q for q in db.scalars(select(Question).where(Question.url.in_(urls)))} if urls else {}
    return render(request, "admin/import_detail.html", {"imp": imp, "questions": questions})


@router.get("/imports-guess")
def import_guess(filename: str, user: User = Depends(admin_user)):
    """Helper for the upload form: exam code and partial flag from a file name."""
    return {"exam_code": exam_code_from_filename(filename) or "", "partial": looks_partial(filename)}


# ------------------------------------------------------------------- questions

FILTERS = {
    "all": "Alle aktiven",
    "disputed": "Umstritten",
    "override": "Korrigiert",
    "review": "Zu prüfen",
    "flashcard": "Lernkarten",
    "archived": "Archiviert",
}


@router.get("/questions")
def questions_list(
    request: Request,
    exam: int | None = None,
    f: str = "all",
    q: str = "",
    page: int = 1,
    user: User = Depends(admin_user),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    stmt = select(Question).options(selectinload(Question.override), selectinload(Question.exam))
    if exam:
        stmt = stmt.where(Question.exam_id == exam)
    if f == "archived":
        stmt = stmt.where(Question.is_archived.is_(True))
    else:
        stmt = stmt.where(Question.is_archived.is_(False))
    if f == "disputed":
        stmt = stmt.where(Question.community_consensus < settings.disputed_threshold)
    elif f == "override":
        stmt = stmt.where(Question.override.has())
    elif f == "review":
        stmt = stmt.where(Question.needs_review.is_(True))
    elif f == "flashcard":
        stmt = stmt.where(Question.kind == "flashcard")
    if q.strip():
        term = f"%{q.strip()}%"
        conditions = [Question.text.ilike(term), Question.url.ilike(term)]
        if q.strip().isdigit():
            conditions.append(Question.number == int(q.strip()))
        stmt = stmt.where(or_(*conditions))
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(max(1, page), pages)
    rows = db.scalars(
        stmt.order_by(Question.exam_id, Question.topic, Question.number, Question.id)
        .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    ).all()
    exams = db.scalars(select(Exam).order_by(Exam.code)).all()
    counts = {
        "review": db.scalar(select(func.count()).where(Question.needs_review.is_(True),
                                                       Question.is_archived.is_(False))),
    }
    return render(request, "admin/questions.html", {
        "rows": rows, "exams": exams, "exam_id": exam, "f": f, "q": q, "page": page,
        "pages": pages, "total": total, "filters": FILTERS, "counts": counts,
    })


def _get_question(db: Session, qid: int) -> Question:
    question = db.scalar(
        select(Question).where(Question.id == qid)
        .options(selectinload(Question.override), selectinload(Question.images),
                 selectinload(Question.exam))
    )
    if question is None:
        raise HTTPException(404)
    return question


@router.get("/questions/{qid}")
def question_detail(qid: int, request: Request, back: str = "", user: User = Depends(admin_user),
                    db: Session = Depends(get_db)):
    question = _get_question(db, qid)
    discussion = sorted(question.discussion or [], key=lambda c: -int(c.get("upvotes") or 0))
    back = back if back.startswith("/admin/questions") else "/admin/questions"
    return render(request, "admin/question_detail.html", {
        "q": question, "discussion": discussion, "back": back,
        "disputed": question.is_disputed(get_settings().disputed_threshold),
    })


@router.post("/questions/{qid}/override")
async def question_override(qid: int, request: Request, user: User = Depends(admin_user),
                            db: Session = Depends(get_db)):
    form = await request.form()
    question = _get_question(db, qid)
    valid = set(question.options or {})
    letters = "".join(sorted({str(v).upper() for v in form.getlist("opt")} & valid))
    answer_text = str(form.get("answer_text") or "").strip()
    note = str(form.get("note") or "").strip()
    back = str(form.get("back") or "")
    if not letters and not answer_text:
        flash(request, "Bitte Antwortbuchstaben wählen oder einen Antworttext eingeben.", "error")
        return redirect(f"/admin/questions/{qid}?back={back}")
    now = utcnow()
    if question.override is None:
        question.override = AnswerOverride(created_at=now)
    question.override.answer = letters or None
    question.override.answer_text = answer_text or None
    question.override.note = note or None
    question.override.user_id = user.id
    question.override.updated_at = now
    question.needs_review = False
    question.review_reason = None
    db.commit()
    flash(request, "Korrektur gespeichert.", "success")
    return redirect(f"/admin/questions/{qid}?back={back}")


@router.post("/questions/{qid}/override/delete")
def question_override_delete(qid: int, request: Request, back: str = Form(""),
                             user: User = Depends(admin_user), db: Session = Depends(get_db)):
    question = _get_question(db, qid)
    if question.override is not None:
        question.override = None
        question.needs_review = False
        question.review_reason = None
        db.commit()
        flash(request, "Korrektur entfernt – es gilt wieder die Community-Antwort.", "success")
    return redirect(f"/admin/questions/{qid}?back={back}")


@router.post("/questions/{qid}/reviewed")
def question_reviewed(qid: int, request: Request, back: str = Form(""),
                      user: User = Depends(admin_user), db: Session = Depends(get_db)):
    question = _get_question(db, qid)
    question.needs_review = False
    question.review_reason = None
    db.commit()
    flash(request, "Als geprüft markiert, Korrektur bleibt bestehen.", "success")
    return redirect(f"/admin/questions/{qid}?back={back}")


# ----------------------------------------------------------------------- exams


@router.post("/exams/{exam_id}")
def exam_update(exam_id: int, request: Request, name: str = Form(""), media_id: str = Form(""),
                user: User = Depends(admin_user), db: Session = Depends(get_db)):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404)
    media_id = media_id.strip()
    if media_id and not media_id.isdigit():
        flash(request, "Medien-ID besteht nur aus Ziffern (z. B. 04262).", "error")
        return redirect("/admin/imports")
    exam.name = name.strip() or None
    msg = "Prüfung gespeichert."
    if (media_id or None) != exam.media_id:
        from examaru.images import reopen_placeholder_questions

        exam.media_id = media_id or None
        if exam.media_id:
            count = reopen_placeholder_questions(db, exam.id)
            msg += f" {count} Fragen mit Bild-Platzhaltern sind wieder offen (Admin → Bilder)."
    db.commit()
    flash(request, msg, "success")
    return redirect("/admin/imports")


# ----------------------------------------------------------------------- users


@router.get("/users")
def users_list(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.username)).all()
    return render(request, "admin/users.html", {"users": users})


@router.post("/users")
def users_create(request: Request, username: str = Form(...), password: str = Form(...),
                 is_admin: str = Form(""), user: User = Depends(admin_user),
                 db: Session = Depends(get_db)):
    try:
        create_user(db, username, password, is_admin=bool(is_admin))
        db.commit()
        flash(request, f"Benutzer '{username}' angelegt.", "success")
    except UserError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return redirect("/admin/users")


@router.post("/users/{uid}")
def users_update(uid: int, request: Request, action: str = Form(...), password: str = Form(""),
                 user: User = Depends(admin_user), db: Session = Depends(get_db)):
    target = db.get(User, uid)
    if target is None:
        raise HTTPException(404)
    if target.id == user.id and action in ("toggle_admin", "toggle_active"):
        flash(request, "Die eigene Rolle bzw. den eigenen Status kann man nicht ändern.", "error")
        return redirect("/admin/users")
    try:
        if action == "toggle_admin":
            target.is_admin = not target.is_admin
        elif action == "toggle_active":
            target.is_active = not target.is_active
        elif action == "password":
            set_password(target, password)
        else:
            raise HTTPException(400)
        db.commit()
        flash(request, f"Benutzer '{target.username}' aktualisiert.", "success")
    except UserError as exc:
        db.rollback()
        flash(request, str(exc), "error")
    return redirect("/admin/users")


# ---------------------------------------------------------------------- images


@router.get("/images")
def images_status(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from examaru.images import job

    rows = db.execute(
        select(Exam, Question.images_status, func.count())
        .join(Question, Question.exam_id == Exam.id)
        .where(Question.is_archived.is_(False))
        .group_by(Exam.id, Question.images_status)
        .order_by(Exam.code)
    ).all()
    per_exam: dict[int, dict] = {}
    for exam, status, count in rows:
        entry = per_exam.setdefault(exam.id, {"exam": exam, "pending": 0, "ok": 0, "none": 0, "error": 0})
        entry[status or "pending"] += count
    errors = db.scalars(
        select(Question).where(Question.images_status == "error", Question.is_archived.is_(False))
        .options(selectinload(Question.exam)).order_by(Question.images_checked_at.desc()).limit(20)
    ).all()
    return render(request, "admin/images.html", {"per_exam": list(per_exam.values()), "job": job,
                                                 "p": job.progress, "errors": errors})


@router.post("/images/start")
def images_start(request: Request, exam_id: int | None = Form(None), mode: str = Form("pending"),
                 user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from examaru.db import get_sessionmaker
    from examaru.images import job

    exam = db.get(Exam, exam_id) if exam_id else None
    started = job.start(get_sessionmaker(), exam, retry_errors=mode in ("retry", "all"),
                        force=mode == "all")
    flash(request, "Bilder werden im Hintergrund nachgeladen." if started
          else "Es läuft bereits ein Nachladevorgang.", "info" if started else "error")
    return redirect("/admin/images")


@router.post("/images/stop")
def images_stop(request: Request, user: User = Depends(admin_user)):
    from examaru.images import job

    job.stop()
    flash(request, "Nachladen wird nach der aktuellen Frage gestoppt.", "info")
    return redirect("/admin/images")
