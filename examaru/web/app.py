"""FastAPI application factory."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from examaru import __version__
from examaru.config import get_settings
from examaru.web import routes_admin, routes_auth, routes_clarify, routes_study
from examaru.web.common import (
    WEB_DIR,
    AdminRequired,
    LoginRequired,
    OriginCheckMiddleware,
    redirect,
)


# ------------------------------------------------------------------- factory


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="exaMaru", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.add_middleware(OriginCheckMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="examaru_session",
        max_age=settings.session_max_age_days * 24 * 3600,
        same_site="lax",
        https_only=settings.cookie_secure,
    )
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        nxt = request.url.path
        if request.url.query:
            nxt += "?" + request.url.query
        target = "/login" if request.method != "GET" or nxt == "/" else f"/login?next={nxt}"
        return redirect(target)

    @app.exception_handler(AdminRequired)
    async def _admin_required(request: Request, exc: AdminRequired):
        return PlainTextResponse("Nur für Administratoren", status_code=403)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok", "version": __version__}

    app.include_router(routes_auth.router)
    app.include_router(routes_study.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_clarify.router)
    return app


app = create_app()
