"""Shared web helpers: templates, rendering, dependencies, middleware."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from examaru import __version__
from examaru.config import get_settings
from examaru.db import get_sessionmaker
from examaru.leitner import MODES
from examaru.models import User

WEB_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))


# ------------------------------------------------------------------ helpers


def _fmt_dt(value: datetime | None, fmt: str = "%d.%m.%Y %H:%M") -> str:
    if value is None:
        return "–"
    try:
        tz = ZoneInfo(get_settings().timezone)
    except Exception:  # pragma: no cover - invalid tz config
        tz = None
    return value.astimezone(tz).strftime(fmt) if tz else value.strftime(fmt)


def _fmt_pct(value: float | None) -> str:
    return "–" if value is None else f"{round(value * 100)} %"


templates.env.filters["dt"] = _fmt_dt
templates.env.filters["pct"] = _fmt_pct
templates.env.globals["version"] = __version__
templates.env.globals["MODES"] = MODES


def flash(request: Request, message: str, category: str = "info") -> None:
    request.session.setdefault("flash", []).append({"msg": message, "cat": category})


def pop_flashes(request: Request) -> list[dict]:
    return request.session.pop("flash", [])


templates.env.globals["pop_flashes"] = pop_flashes


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {"user": getattr(request.state, "user", None), "settings": get_settings()}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# -------------------------------------------------------------- dependencies


class LoginRequired(Exception):
    pass


class AdminRequired(Exception):
    pass


def get_db() -> Iterator[Session]:
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is None or not user.is_active:
        request.session.pop("uid", None)
        raise LoginRequired()
    request.state.user = user
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise AdminRequired()
    return user


# ---------------------------------------------------------------- middleware


class OriginCheckMiddleware(BaseHTTPMiddleware):
    """Reject cross-site form posts (CSRF) by comparing Origin/Referer with Host."""

    async def dispatch(self, request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            source = request.headers.get("origin") or request.headers.get("referer")
            if source and source != "null":
                source_host = urlsplit(source).netloc.lower()
                allowed = {
                    (request.headers.get("host") or "").lower(),
                    (request.headers.get("x-forwarded-host") or "").lower(),
                } - {""}
                if source_host not in allowed:
                    return PlainTextResponse("Ungültige Herkunft der Anfrage", status_code=403)
            elif source == "null":
                return PlainTextResponse("Ungültige Herkunft der Anfrage", status_code=403)
        return await call_next(request)
