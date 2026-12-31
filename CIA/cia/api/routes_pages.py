"""HTML pages (Jinja2). Data is loaded by the page scripts from the JSON API; all text is escaped."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from cia import APP_NAME, __version__
from cia.api.deps import db, get_settings, require_run
from cia.core.constants import PHASES
from cia.services import runs as run_service

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "ui" / "templates"
STATIC_DIR = Path(__file__).resolve().parent.parent / "ui" / "static"


def static_version(static_dir: Path = STATIC_DIR) -> str:
    """Short fingerprint of the dashboard's static files (paths and contents).

    Appended to every /static URL as ?v=..., so a browser fetches the new CSS/JS after an update instead of reusing an
    old cached copy (the file names do not change between versions)."""
    h = hashlib.sha256()
    for p in sorted(static_dir.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(static_dir).as_posix().encode("utf-8"))
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:12]


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# Called per render (``{{ static_v() }}``): the ?v= token reflects the static files' current contents, so after an
# update the browser fetches the new CSS/JS even if the dashboard process was not restarted. Hashing ~3.6 MB of
# static assets costs a few milliseconds and only happens on full page renders (not the JSON progress polling).
templates.env.globals["static_v"] = static_version

router = APIRouter()


def _ctx(request: Request, page: str, title: str, run_id: str | None = None, **extra: Any) -> dict[str, Any]:
    settings = get_settings(request)
    run = None
    if run_id:
        with db(settings) as s:
            r = require_run(s, run_id)
            run = run_service.run_summary(r)
    return {
        "request": request,
        "page": page,
        "title": title,
        "app_name": APP_NAME,
        "version": __version__,
        "api_token": request.app.state.api_token,
        "run_id": run_id,
        "run": run,
        "phases": PHASES,
        "ai_enabled": settings.ai.enabled,
        **extra,
    }


def _render(request: Request, template: str, ctx: dict[str, Any]) -> HTMLResponse:
    return templates.TemplateResponse(request, template, ctx)


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    settings = get_settings(request)
    run_service.reconcile_stale_runs(settings)
    page_size = 50
    runs = run_service.list_runs(settings, page_size)
    runs_total = run_service.count_runs(settings)
    return _render(request, "home.html", _ctx(request, "home", "Home", runs=runs, runs_total=runs_total,
                                              runs_page_size=page_size, workspace_default=str(settings.workspace_dir),
                                              max_upload=settings.limits.max_archive_size_bytes))


@router.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "run.html", _ctx(request, "run", "Analysis progress", run_id))


@router.get("/runs/{run_id}/projects", response_class=HTMLResponse)
def projects_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "projects.html", _ctx(request, "projects", "Project Explorer", run_id))


@router.get("/runs/{run_id}/projects/{uid}", response_class=HTMLResponse)
def project_page(request: Request, run_id: str, uid: str) -> HTMLResponse:
    if not uid.replace("-", "").isalnum():
        raise HTTPException(status_code=404)
    return _render(request, "project.html", _ctx(request, "project", f"Project {uid}", run_id, uid=uid))


@router.get("/runs/{run_id}/findings", response_class=HTMLResponse)
def findings_page(request: Request, run_id: str) -> HTMLResponse:
    settings = get_settings(request)
    runs = run_service.list_runs(settings, 200)
    return _render(request, "findings.html", _ctx(request, "findings", "Findings", run_id, runs=runs))


@router.get("/runs/{run_id}/portfolio", response_class=HTMLResponse)
def portfolio_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "portfolio.html", _ctx(request, "portfolio", "Portfolio Dashboard", run_id))


@router.get("/runs/{run_id}/reports", response_class=HTMLResponse)
def reports_page(request: Request, run_id: str) -> HTMLResponse:
    settings = get_settings(request)
    runs = run_service.list_runs(settings, 200)
    return _render(request, "reports.html", _ctx(request, "reports", "Reports", run_id, runs=runs))


@router.get("/runs/{run_id}/d365", response_class=HTMLResponse)
def d365_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "d365.html", _ctx(request, "d365", "Dynamics 365 F&O", run_id))


@router.get("/runs/{run_id}/dependency-map", response_class=HTMLResponse)
def dependency_map_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "dependency_map.html", _ctx(request, "depmap", "Dependency & Impact Map", run_id))


@router.get("/runs/{run_id}/code-map", response_class=HTMLResponse)
def code_map_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "code_map.html", _ctx(request, "codemap", "Code Dependency Map", run_id))


@router.get("/runs/{run_id}/evidence", response_class=HTMLResponse)
def evidence_page(request: Request, run_id: str) -> HTMLResponse:
    return _render(request, "evidence.html", _ctx(request, "evidence", "Evidence", run_id))


@router.get("/compare", response_class=HTMLResponse)
def compare_page(request: Request) -> HTMLResponse:
    settings = get_settings(request)
    runs = run_service.list_runs(settings, 200)
    return _render(request, "compare.html", _ctx(request, "compare", "Compare runs", runs=runs))


@router.get("/coverage", response_class=HTMLResponse)
def coverage_page(request: Request) -> HTMLResponse:
    return _render(request, "coverage.html", _ctx(request, "coverage", "Coverage matrix"))
