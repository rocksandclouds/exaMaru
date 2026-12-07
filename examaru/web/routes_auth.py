"""Login, logout and own account."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.orm import Session

from examaru.auth import UserError, authenticate, set_password, verify_password
from examaru.models import User
from examaru.web.common import current_user, flash, get_db, redirect, render

router = APIRouter()


def _safe_next(target: str | None) -> str:
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


@router.get("/login")
def login_form(request: Request, next: str | None = None):
    return render(request, "login.html", {"next": _safe_next(next)})


@router.post("/login")
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    user = authenticate(db, username, password)
    if user is None:
        return render(request, "login.html",
                      {"next": _safe_next(next), "error": "Benutzername oder Passwort falsch",
                       "username": username}, status_code=401)
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    return redirect(_safe_next(next))


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@router.get("/account")
def account(request: Request, user: User = Depends(current_user)):
    return render(request, "account.html")


@router.post("/account/password")
def change_password(
    request: Request,
    current: str = Form(...),
    new: str = Form(...),
    repeat: str = Form(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(user.password_hash, current):
        flash(request, "Aktuelles Passwort ist falsch.", "error")
    elif new != repeat:
        flash(request, "Die neuen Passwörter stimmen nicht überein.", "error")
    else:
        try:
            set_password(user, new)
            db.commit()
            flash(request, "Passwort geändert.", "success")
        except UserError as exc:
            flash(request, str(exc), "error")
    return redirect("/account")
