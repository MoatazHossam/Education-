"""Reports API: list, generate (background process), download (registry only), compare runs."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select

from cia.api.deps import db, get_settings, iso, require_run
from cia.archive.safety import ensure_within
from cia.database.models import Report

router = APIRouter(prefix="/api")

ALLOWED_FORMATS = {"pdf", "docx", "xlsx", "html", "json", "sbom", "csv", "sarif"}
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "html": "text/html; charset=utf-8",
    "json": "application/json",
    "csv": "text/csv; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "sarif": "application/json",
}


class _Jobs:
    """Report generation jobs started by this server process (one per run at a time)."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def status(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            job = self.jobs.get(run_id)
            if not job:
                return {"state": "idle"}
            proc: subprocess.Popen | None = job.get("proc")
            if proc is not None and job["state"] == "running":
                rc = proc.poll()
                if rc is not None:
                    job["state"] = "completed" if rc == 0 else "failed"
                    job["exit_code"] = rc
                    job["finished"] = time.time()
            return {k: v for k, v in job.items() if k != "proc"}


JOBS = _Jobs()


class GenerateRequest(BaseModel):
    formats: list[str] | None = None


def _default_launcher(settings, run_id: str, formats: list[str] | None) -> subprocess.Popen:
    logs = settings.logs_dir
    logs.mkdir(parents=True, exist_ok=True)
    out = open(logs / f"report-{run_id}.log", "ab")  # noqa: SIM115 - handed to the child process
    cmd = [sys.executable, "-m", "cia", "report", run_id]
    if formats:
        cmd += ["--formats", ",".join(formats)]
    env = dict(os.environ)
    env["CIA_HOME"] = str(settings.home_path)
    kwargs: dict[str, Any] = {"stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "env": env, "cwd": str(settings.home_path)}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, **kwargs)


def _report_dict(r: Report) -> dict[str, Any]:
    return {
        "id": r.id,
        "kind": r.kind,
        "filename": Path(r.path).name,
        "size_bytes": r.size_bytes,
        "sha256": r.sha256,
        "status": r.status,
        "error": r.error,
        "coverage_complete": r.coverage_complete,
        "created_at": iso(r.created_at),
        "download_url": f"/api/reports/{r.id}/download",
    }


@router.get("/runs/{run_id}/reports")
def list_reports(request: Request, run_id: str) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        rows = s.execute(select(Report).where(Report.run_id == run_id).order_by(Report.created_at.desc(), Report.id.desc())).scalars().all()
        return {"reports": [_report_dict(r) for r in rows], "job": JOBS.status(run_id)}


@router.post("/runs/{run_id}/reports")
def generate(request: Request, run_id: str, body: GenerateRequest | None = None) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
    formats = None
    if body and body.formats:
        bad = [f for f in body.formats if f not in ALLOWED_FORMATS]
        if bad:
            raise HTTPException(status_code=400, detail=f"unknown formats: {', '.join(bad)}")
        formats = body.formats
    st = JOBS.status(run_id)
    if st.get("state") == "running":
        raise HTTPException(status_code=409, detail="report generation already running for this run")
    proc = request.app.state.report_launcher(settings, run_id, formats)
    with JOBS.lock:
        JOBS.jobs[run_id] = {"state": "running", "started": time.time(), "formats": formats or "default", "proc": proc,
                             "log": str(settings.logs_dir / f"report-{run_id}.log")}
    return {"run_id": run_id, "job": JOBS.status(run_id)}


@router.get("/runs/{run_id}/reports/status")
def generate_status(request: Request, run_id: str) -> dict[str, Any]:
    return JOBS.status(run_id)


@router.get("/reports/{report_id}/download")
def download(request: Request, report_id: int) -> FileResponse:
    settings = get_settings(request)
    with db(settings) as s:
        rep = s.get(Report, report_id)
        if rep is None:
            raise HTTPException(status_code=404, detail="unknown report")
        path = Path(rep.path)
    root = settings.reports_dir
    if not ensure_within(root, path) or not path.is_file():
        raise HTTPException(status_code=404, detail="report file not available")
    ext = path.suffix.lower().lstrip(".")
    media = MEDIA_TYPES.get(ext, "application/octet-stream")
    inline = request.query_params.get("inline") == "1" and ext in ("pdf", "html")
    disp = "inline" if inline else "attachment"
    resp = FileResponse(path, media_type=media, filename=path.name, content_disposition_type=disp)
    if inline and ext == "html":
        # The self-contained HTML report needs its inline script; it runs sandboxed (opaque origin), so it
        # cannot reach the dashboard API or read the API token.
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; sandbox allow-scripts allow-popups"
        )
    return resp


@router.get("/compare")
def compare(request: Request, a: str, b: str) -> dict[str, Any]:
    settings = get_settings(request)
    if a == b:
        raise HTTPException(status_code=400, detail="choose two different runs")
    with db(settings) as s:
        require_run(s, a)
        require_run(s, b)
        try:
            from cia.reporting.compare import compare_runs
        except ImportError:
            raise HTTPException(status_code=501, detail="run comparison module is not available")
        return {"a": a, "b": b, "comparison": compare_runs(s, a, b)}
