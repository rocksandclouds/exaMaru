"""Admin area: imports, questions & corrections, users."""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from sqlalchemy import String, cast, func, or_, select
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
    from examaru.scrape import output_files, scraper_dirs

    return render(request, "admin/imports.html", {"imports": imports, "exams": exams,
                                                  "local_files": output_files(),
                                                  "local_dir": scraper_dirs()["out"]})


@router.post("/imports/local")
def imports_local(request: Request, name: str = Form(""), partial: str = Form("auto"),
                  user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Import a file the scraper wrote into the container (data/scraper/out)."""
    from examaru.scrape import ScrapeError, output_path

    try:
        path = output_path(name)
    except ScrapeError as exc:
        flash(request, str(exc), "error")
        return redirect("/admin/imports")
    is_partial = {"yes": True, "no": False}.get(partial)
    try:
        imp = import_questions(db, path.read_bytes(), filename=path.name, is_partial=is_partial,
                               user_id=user.id, source="web")
        db.commit()
    except ImportFailed as exc:
        db.rollback()
        flash(request, f"Import fehlgeschlagen: {exc}", "error")
        return redirect("/admin/imports")
    return redirect(f"/admin/imports/{imp.id}")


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
            msg += f" {count} Fragen mit Bild-Platzhaltern sind wieder offen (Verwaltung → Daten nachladen)."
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
        entry = per_exam.setdefault(exam.id, {"exam": exam, "pending": 0, "ok": 0, "none": 0, "error": 0,
                                              "mail_pending": 0, "mail_ok": 0, "mail_missing": 0})
        entry[status or "pending"] += count
    # Questions with hidden e-mail addresses: not tried yet / restored / not found
    email_rows = db.execute(
        select(Question.exam_id, Question.emails)
        .where(Question.is_archived.is_(False),
               or_(Question.text.ilike("%email%protected%"),
                   cast(Question.options, String).ilike("%email%protected%")))
    ).all()
    for exam_id, emails in email_rows:
        entry = per_exam.get(exam_id)
        if entry is None:
            continue
        key = "mail_pending" if emails is None else ("mail_ok" if emails else "mail_missing")
        entry[key] = entry.get(key, 0) + 1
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

    from examaru.scrape import job as scrape_job

    if scrape_job.running:
        flash(request, "Ein Scraper-Lauf ist aktiv – er lädt die Daten anschließend selbst nach.", "error")
        return redirect("/admin/images")
    exam = db.get(Exam, exam_id) if exam_id else None
    started = job.start(get_sessionmaker(), exam, retry_errors=mode in ("retry", "all"),
                        force=mode == "all")
    flash(request, "Daten werden im Hintergrund nachgeladen." if started
          else "Es läuft bereits ein Nachladevorgang.", "info" if started else "error")
    return redirect("/admin/images")


@router.post("/images/stop")
def images_stop(request: Request, user: User = Depends(admin_user)):
    from examaru.images import job

    job.stop()
    flash(request, "Nachladen wird nach der aktuellen Frage gestoppt.", "info")
    return redirect("/admin/images")


# ---------------------------------------------------------------------- scrape


@router.get("/scrape")
def scrape_page(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from examaru import scrape

    exams = db.scalars(select(Exam).order_by(Exam.code)).all()
    settings = get_settings()
    providers = sorted({e.vendor.lower() for e in exams if e.vendor}
                       | ({scrape.job.progress.provider.lower()} if scrape.job.progress.provider else set()))
    ttl_hours = settings.scraper_list_cache_hours
    listings = []
    for name in providers:
        stored = scrape.listing_cache_time(name, settings)
        if stored is not None:
            age_hours = (utcnow() - stored).total_seconds() / 3600
            listings.append({"provider": name, "stored": stored, "age_days": age_hours / 24,
                             "expired": age_hours >= ttl_hours})
    return render(request, "admin/scrape.html", {
        "job": scrape.job, "p": scrape.job.progress, "exams": exams,
        "available": scrape.scraper_available(), "dirs": scrape.scraper_dirs(settings),
        "listings": listings, "ttl_days": ttl_hours / 24, "cache": scrape.cache_stats(settings),
    })


@router.post("/scrape/start")
def scrape_start(request: Request, provider: str = Form(""), exam: str = Form(""),
                 fetch_data: str = Form(""), continue_incomplete: str = Form(""),
                 refresh_listing: str = Form(""), user: User = Depends(admin_user)):
    from examaru import scrape
    from examaru.db import get_sessionmaker
    from examaru.images import job as images_job

    if not scrape.scraper_available():
        flash(request, "Der Scraper ist nicht installiert.", "error")
        return redirect("/admin/scrape")
    if images_job.running:
        flash(request, "Das Daten-Nachladen läuft gerade – bitte warten oder stoppen.", "error")
        return redirect("/admin/scrape")
    try:
        started = scrape.job.start(get_sessionmaker(), provider, exam,
                                   continue_incomplete=bool(continue_incomplete),
                                   fetch_data=bool(fetch_data),
                                   refresh_listing=bool(refresh_listing), user_id=user.id)
    except scrape.ScrapeError as exc:
        flash(request, str(exc), "error")
        return redirect("/admin/scrape")
    count = len(scrape.job.queue)
    msg = ("Scraper gestartet." if count == 1 else f"Scraper gestartet ({count} Prüfungen nacheinander).")
    flash(request, msg if started else "Es läuft bereits ein Scraper-Lauf.",
          "info" if started else "error")
    return redirect("/admin/scrape")


@router.post("/scrape/stop")
def scrape_stop(request: Request, user: User = Depends(admin_user)):
    from examaru.scrape import job

    job.stop()
    flash(request, "Scraper wird gestoppt.", "info")
    return redirect("/admin/scrape")


@router.get("/scrape/log")
def scrape_log(request: Request, user: User = Depends(admin_user)):
    from fastapi.responses import PlainTextResponse

    from examaru.scrape import scraper_dirs

    path = scraper_dirs()["log"]
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "(kein Protokoll)"
    return PlainTextResponse(text[-200_000:])


# ---------------------------------------------------------------------- service

SERVICE_ACTIONS = {
    "exam": "Prüfung löschen",
    "images": "Bild-Daten löschen",
    "progress": "Lernfortschritt löschen",
    "cache": "Scraper-Cache leeren",
}
COUNT_LABELS = {
    "questions": "Fragen",
    "overrides": "Antwort-Korrekturen",
    "images": "gespeicherte Bilder",
    "checked": "Fragen mit Nachlade-Status (werden wieder „offen“)",
    "card_states": "Karteikarten-Stände (Fach, Zähler, ausgeblendet)",
    "hidden": "davon ausgeblendet („Weiß ich“)",
    "rounds": "Lernrunden",
    "answers": "gespeicherte Antworten (Statistik)",
    "imports": "Importberichte",
    "files": "Bilddateien entfernt",
    "cache_files": "gespeicherte ExamTopics-Seiten",
    "cache_mb": "MB",
}


def _service_target(db: Session, action: str, exam_id: int | None, user_id: int | None):
    """Validate the request; returns (exam, target_user, confirm_word, description)."""
    if action not in SERVICE_ACTIONS:
        raise HTTPException(404)
    exam = db.get(Exam, exam_id) if exam_id else None
    if exam_id and exam is None:
        raise HTTPException(404)
    target = db.get(User, user_id) if user_id else None
    if action == "cache":
        return None, None, "CACHE", "der Scraper-Cache (gespeicherte Diskussions- und Fragen-Seiten)"
    if action == "exam":
        if exam is None:
            raise HTTPException(400, "Prüfung fehlt")
        return exam, None, exam.code, f"Prüfung {exam.label} mit allen Fragen und allen Lernständen"
    if action == "images":
        scope = f"Prüfung {exam.label}" if exam else "alle Prüfungen"
        return exam, None, exam.code if exam else "ALLE", f"Bilder von {scope}"
    if target is None:
        raise HTTPException(400, "Benutzer fehlt")
    scope = f"Prüfung {exam.label}" if exam else "alle Prüfungen"
    return exam, target, target.username, f"Lernfortschritt von {target.username} für {scope}"


def _service_counts(db: Session, action: str, exam: Exam | None, target: User | None) -> dict[str, int]:
    from examaru import service

    if action == "cache":
        from examaru.scrape import cache_stats

        return cache_stats()
    if action == "exam":
        return service.exam_counts(db, exam.id)
    if action == "images":
        return service.image_counts(db, exam.id if exam else None)
    return service.progress_counts(db, target.id, exam.id if exam else None)


def _opt_int(value: str | None) -> int | None:
    return int(value) if value and value.strip().isdigit() else None


@router.get("/service")
def service_page(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    exams = db.scalars(select(Exam).order_by(Exam.code)).all()
    users = db.scalars(select(User).order_by(User.username)).all()
    from examaru.scrape import cache_stats

    return render(request, "admin/service.html", {"exams": exams, "users": users,
                                                  "cache": cache_stats()})


@router.get("/service/confirm")
def service_confirm(request: Request, action: str, exam_id: str = "", user_id: str = "",
                    user: User = Depends(admin_user), db: Session = Depends(get_db)):
    exam, target, word, description = _service_target(db, action, _opt_int(exam_id), _opt_int(user_id))
    counts = _service_counts(db, action, exam, target)
    return render(request, "admin/service_confirm.html", {
        "action": action, "title": SERVICE_ACTIONS[action], "description": description,
        "word": word, "counts": counts, "labels": COUNT_LABELS, "exam": exam, "target": target,
    })


@router.post("/service/run")
def service_run(request: Request, action: str = Form(...), exam_id: str = Form(""),
                user_id: str = Form(""), confirm: str = Form(""),
                user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from examaru import service
    from examaru.images import job

    exam, target, word, description = _service_target(db, action, _opt_int(exam_id), _opt_int(user_id))
    back = f"/admin/service/confirm?action={action}&exam_id={exam_id}&user_id={user_id}"
    if confirm.strip().lower() != word.lower():
        flash(request, f"Bestätigung stimmt nicht – bitte „{word}“ eingeben. Nichts wurde gelöscht.",
              "error")
        return redirect(back)
    from examaru.scrape import job as scrape_job

    if action == "cache" and scrape_job.running:
        flash(request, "Der Scraper läuft gerade – bitte erst stoppen. Nichts wurde gelöscht.", "error")
        return redirect(back)
    if action in ("exam", "images") and (job.running or scrape_job.running):
        flash(request, "Das Daten-Nachladen läuft gerade – bitte erst stoppen. Nichts wurde gelöscht.",
              "error")
        return redirect(back)
    if action == "cache":
        from examaru.scrape import clear_cache

        counts = clear_cache()
        flash(request, f"Scraper-Cache geleert ({counts['cache_files']} Seiten, {counts['cache_mb']} MB).",
              "success")
        return redirect("/admin/service")
    if action == "exam":
        counts = service.delete_exam(db, exam.id)
    elif action == "images":
        counts = service.delete_images(db, exam.id if exam else None)
    else:
        counts = service.delete_progress(db, target.id, exam.id if exam else None)
    db.commit()
    summary = ", ".join(f"{n} {COUNT_LABELS.get(k, k)}" for k, n in counts.items() if n)
    flash(request, f"Gelöscht: {description}" + (f" ({summary})." if summary else "."), "success")
    return redirect("/admin/service")
