"""Shared web helpers: templates, rendering, dependencies, middleware."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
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


# The scraper flattens the question to a single line. For display, start a new
# paragraph at typical section starts and show image placeholders on their own line.
_PARA_RE = re.compile(
    r"(?<=[.?!:\])])\s+(?=(?:You need|You have|You plan|You are|You create|You configure|You deploy|"
    r"Which |What |How |For each|To answer|NOTE:|Note:|Hot Area:|Select and Place:|Answer Area|"
    r"The solution must|Solution:|Does this|Does the solution)\b)"
)
_LEAD_RE = re.compile(r"^(HOTSPOT|DRAG DROP|SIMULATION|CASE STUDY)\s*-?\s+")
# Bullets as scraped: •, ▪, ◦, ■, ► and dingbats such as ✑ or ➾ (U+2700–27BF).
_BULLET_CHARS = "•▪◦‣⁃■□►▶\u2700-\u27bf"
_BULLET_RE = re.compile(rf"(?:^|\s+)[{_BULLET_CHARS}]\s+")
# End of the last bullet item: "… and Group5 The groups are configured …"
_ITEM_END_RE = re.compile(
    r"(?<=[\w)])\s+(?=(?:The|You|Your|Which|What|How|For each|Each|All|In|On|To) [a-z])")
_IMG_PLACEHOLDER_RE = re.compile(r"\s*\[[^\[\]\s]+\.(?:png|jpe?g|gif|bmp|webp)\]\s*", re.I)


def _img_tag(img, extra_class: str = "") -> Markup:
    name = escape(img.file_name)
    return Markup(f'<a class="q-img {extra_class}" href="/media/{name}" target="_blank">'
                  f'<img src="/media/{name}" alt="Abbildung" loading="lazy"></a>')


def format_question_text(value: str | None, images=None) -> Markup:
    """Question text for display. With ``images`` (question images) the n-th image
    placeholder shows the image with position n; other images follow the text."""
    text = _LEAD_RE.sub(r"\1\n", value or "")
    text = _PARA_RE.sub("\n\n", text)
    text = _BULLET_RE.sub("\n• ", text)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("• "):
            lines[i] = _ITEM_END_RE.sub("\n\n", line, count=1)
    text = "\n".join(lines).lstrip("\n")
    parts = _IMG_PLACEHOLDER_RE.split(text)
    images = list(images or [])
    by_position = {getattr(img, "position", i): img for i, img in enumerate(images)}
    used: set[int] = set()
    out = Markup("")
    for i, part in enumerate(parts):
        out += escape(part)
        if i < len(parts) - 1:
            img = by_position.get(i)
            if img is not None:
                used.add(id(img))
                out += _img_tag(img)  # block element: no extra line breaks
            else:
                out += Markup('\n<span class="img-ph">[Abbildung]</span>\n')
    out = Markup(out.strip())
    rest = [img for img in images if id(img) not in used]
    if rest:
        out += Markup('<span class="q-images">') + Markup("").join(_img_tag(img) for img in rest) \
            + Markup("</span>")
    return out


def _fmt_pct(value: float | None) -> str:
    return "–" if value is None else f"{round(value * 100)} %"


templates.env.filters["dt"] = _fmt_dt
templates.env.filters["pct"] = _fmt_pct
templates.env.filters["qtext"] = format_question_text
templates.env.globals["version"] = __version__


def _asset_version() -> str:
    """Hash of the static files: changes with every update, so browsers (and proxies)
    never keep an old app.css/app.js (the package version rarely changes)."""
    digest = hashlib.sha1(__version__.encode())
    static = Path(__file__).parent / "static"
    for path in sorted(static.glob("*")):
        if path.is_file():
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


templates.env.globals["asset_version"] = _asset_version()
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


def opt_int(value: str | None) -> int | None:
    """Optional integer from a query/form value; '' (e.g. "Alle Prüfungen") → None."""
    value = (value or "").strip()
    return int(value) if value.isdigit() else None
