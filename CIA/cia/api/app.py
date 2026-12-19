"""FastAPI application factory for the local CIA dashboard."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from cia import APP_NAME, __version__
from cia.api import routes_data, routes_pages, routes_reports, routes_runs
from cia.api.security import LocalSecurityMiddleware, get_or_create_token
from cia.core.config import CIASettings
from cia.database.session import init_db

STATIC_DIR = Path(__file__).resolve().parent.parent / "ui" / "static"


def create_app(
    settings: CIASettings,
    launcher: Callable[[CIASettings, str], int] | None = None,
    report_launcher: Callable | None = None,
) -> FastAPI:
    """Build the dashboard app. ``launcher`` starts an analysis worker (default: detached process)."""
    settings.ensure_dirs()
    init_db(settings.database_path)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        # Finish any run left in the "deleting" state (e.g. the dashboard was closed mid-delete) in the
        # background so it never lingers. No-op when nothing is pending; failures never block startup.
        import threading

        from cia.services.runs import sweep_deleting_runs

        threading.Thread(target=sweep_deleting_runs, args=(settings,), daemon=True).start()
        yield

    app = FastAPI(title=f"{APP_NAME} (CIA)", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=_lifespan)
    app.state.settings = settings
    app.state.api_token = get_or_create_token(settings)
    if launcher is None:
        from cia.services.runs import launch_worker

        launcher = launch_worker
    if report_launcher is None:
        report_launcher = routes_reports._default_launcher
    app.state.launcher = launcher
    app.state.report_launcher = report_launcher
    app.add_middleware(LocalSecurityMiddleware, settings=settings, token=app.state.api_token)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.include_router(routes_runs.router)
    app.include_router(routes_data.router)
    app.include_router(routes_reports.router)
    app.include_router(routes_pages.router)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/api/") or "text/html" not in request.headers.get("accept", ""):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        ctx = routes_pages._ctx(request, "error", f"Error {exc.status_code}")
        ctx.update({"status_code": exc.status_code, "detail": str(exc.detail)})
        return routes_pages.templates.TemplateResponse(request, "error.html", ctx, status_code=exc.status_code)

    return app


