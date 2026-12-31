"""Run lifecycle API: list, detail, live progress, start, cancel, resume, delete, upload, file browsing."""

from __future__ import annotations

import os
import re
import string
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from cia.api.deps import db, get_settings, iso, loads, require_run
from cia.core.constants import PHASE_LABELS, PhaseState, RunStatus
from cia.core.errors import CIAError
from cia.core.resources import pid_alive, snapshot
from cia.database.models import Archive, PhaseStatus, RunEvent
from cia.services import runs as run_service

router = APIRouter(prefix="/api")

# ----------------------------------------------------------------------------------------- ETA
ETA_MIN_FRACTION = 0.05
ETA_MIN_SECONDS = 30.0
ETA_WINDOW_SECONDS = 300.0


class RateTracker:
    """Keeps (time, items_done) samples per run/phase, observed by this server process.

    An ETA is only produced when it is defensible: the phase total is known, at least 5 % is done and
    at least 30 seconds of progress have been observed with a positive rate. Otherwise the reason is
    returned instead of a number.
    """

    def __init__(self) -> None:
        self._samples: dict[tuple[str, str], list[tuple[float, int]]] = {}
        self._lock = threading.Lock()

    def observe(self, run_id: str, phase: str, done: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            lst = self._samples.setdefault((run_id, phase), [])
            if lst and done < lst[-1][1]:
                lst.clear()  # restarted phase
            if not lst or lst[-1][1] != done or now - lst[-1][0] > 5:
                lst.append((now, done))
            cutoff = now - ETA_WINDOW_SECONDS
            while len(lst) > 2 and lst[0][0] < cutoff:
                lst.pop(0)

    def eta(self, run_id: str, phase: str, done: int, total: int | None, now: float | None = None) -> tuple[float | None, str]:
        now = time.monotonic() if now is None else now
        if not total:
            return None, "phase total not known"
        if done >= total:
            return 0.0, "phase complete"
        if done / total < ETA_MIN_FRACTION:
            return None, f"less than {int(ETA_MIN_FRACTION * 100)}% of the phase completed"
        with self._lock:
            lst = list(self._samples.get((run_id, phase), []))
        if len(lst) < 2:
            return None, "collecting progress-rate data"
        span = lst[-1][0] - lst[0][0]
        progressed = lst[-1][1] - lst[0][1]
        if span < ETA_MIN_SECONDS:
            return None, f"collecting progress-rate data ({int(span)} of {int(ETA_MIN_SECONDS)} s observed)"
        if progressed <= 0:
            return None, "no progress observed recently"
        rate = progressed / span
        return round((total - done) / rate, 1), f"based on {progressed} items in the last {int(span)} s"


RATES = RateTracker()


def _phase_percent(ph: PhaseStatus) -> float | None:
    if ph.status in (PhaseState.COMPLETED, PhaseState.SKIPPED):
        return 100.0
    if ph.items_total:
        return round(min(100.0, 100.0 * (ph.items_done or 0) / ph.items_total), 1)
    return 0.0 if ph.status == PhaseState.PENDING else None


def build_progress(settings, run_id: str) -> dict[str, Any]:
    with db(settings) as s:
        run = require_run(s, run_id)
        phases = s.execute(select(PhaseStatus).where(PhaseStatus.run_id == run_id).order_by(PhaseStatus.order)).scalars().all()
        events = s.execute(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.level.in_(["warning", "error"]))
            .order_by(RunEvent.id.desc())
            .limit(25)
        ).scalars().all()
        alive = pid_alive(run.worker_pid)
        out_phases = []
        weight = 0.0
        errors = warnings = 0
        current = None
        for ph in phases:
            pct = _phase_percent(ph)
            eta, reason = None, ""
            if ph.status == PhaseState.RUNNING:
                current = ph
                RATES.observe(run_id, ph.phase, ph.items_done or 0)
                eta, reason = RATES.eta(run_id, ph.phase, ph.items_done or 0, ph.items_total)
            if ph.status in (PhaseState.COMPLETED, PhaseState.SKIPPED):
                weight += 1.0
            elif ph.status == PhaseState.RUNNING and ph.items_total:
                weight += min(1.0, (ph.items_done or 0) / ph.items_total)
            errors += ph.errors or 0
            warnings += ph.warnings or 0
            out_phases.append(
                {
                    "phase": ph.phase,
                    "label": PHASE_LABELS.get(ph.phase, ph.phase),
                    "status": ph.status,
                    "items_done": ph.items_done or 0,
                    "items_total": ph.items_total,
                    "items_remaining": (ph.items_total - (ph.items_done or 0)) if ph.items_total is not None else None,
                    "bytes_done": ph.bytes_done or 0,
                    "bytes_total": ph.bytes_total,
                    "percent": pct,
                    "errors": ph.errors or 0,
                    "warnings": ph.warnings or 0,
                    "message": ph.message,
                    "started_at": iso(ph.started_at),
                    "finished_at": iso(ph.finished_at),
                    "updated_at": iso(ph.updated_at),
                    "eta_seconds": eta,
                    "eta_reason": reason or None,
                }
            )
        overall = round(100.0 * weight / len(phases), 1) if phases else 0.0
        cov = loads(run.coverage_json)
        res = snapshot(Path(run.workspace_path), run.worker_pid if alive else None)
        cur = None
        if current is not None:
            cur = next(p for p in out_phases if p["phase"] == current.phase)
        return {
            "run_id": run.id,
            "status": run.status,
            "worker_alive": alive,
            "cancel_requested": bool(run.cancel_requested),
            "current_phase": run.current_phase,
            "current": cur,
            "overall_percent": overall,
            "overall_percent_note": "phase-weighted: each phase counts equally; the running phase counts by its item fraction",
            "files": {
                "processed": cur["items_done"] if cur else None,
                "remaining": cur["items_remaining"] if cur else None,
                "total": cur["items_total"] if cur else None,
                "scope": cur["label"] if cur else None,
            },
            "errors": errors,
            "warnings": warnings,
            "recent_events": [
                {"level": e.level, "phase": e.phase, "code": e.code, "message": e.message, "path": e.path, "at": iso(e.created_at)}
                for e in events
            ],
            "phases": out_phases,
            "resources": res,
            "coverage": cov,
            "error": run.error,
            "finished": run.status not in RunStatus.ACTIVE,
        }


# ------------------------------------------------------------------------------------- runs
@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    from cia import __version__

    return {"status": "ok", "version": __version__}


@router.get("/runs")
def list_runs(request: Request, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    settings = get_settings(request)
    run_service.reconcile_stale_runs(settings)
    limit = min(max(limit, 1), 500)
    offset = max(offset, 0)
    runs = run_service.list_runs(settings, limit, offset)
    return {"runs": runs, "total": run_service.count_runs(settings), "offset": offset, "limit": limit}


@router.get("/runs/{run_id}")
def run_detail(request: Request, run_id: str) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        run = require_run(s, run_id)
        archive = s.execute(select(Archive).where(Archive.run_id == run_id, Archive.parent_archive_id.is_(None))).scalars().first()
        data = run_service.run_summary(run)
        data.update(
            {
                "extraction_path": run.extraction_path,
                "tool_versions": loads(run.tool_versions_json, {}),
                "coverage": loads(run.coverage_json),
                "source_size_bytes": run.source_size_bytes,
                "attempts": run.attempts,
                "cia_version": run.cia_version,
                "archive": None
                if archive is None
                else {
                    "filename": archive.filename,
                    "size_bytes": archive.size_bytes,
                    "sha256": archive.sha256,
                    "entry_count": archive.entry_count,
                    "is_zip64": archive.is_zip64,
                    "validation_status": archive.validation_status,
                    "validation": loads(archive.validation_json, {}),
                },
            }
        )
        return data


@router.get("/runs/{run_id}/progress")
def run_progress(request: Request, run_id: str) -> dict[str, Any]:
    return build_progress(get_settings(request), run_id)


@router.get("/runs/{run_id}/events")
def run_events(request: Request, run_id: str, level: str | None = None, limit: int = 200, offset: int = 0) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        q = select(RunEvent).where(RunEvent.run_id == run_id)
        if level:
            q = q.where(RunEvent.level == level)
        rows = s.execute(q.order_by(RunEvent.id.desc()).offset(max(0, offset)).limit(min(max(1, limit), 1000))).scalars().all()
        return {
            "events": [
                {"level": e.level, "phase": e.phase, "code": e.code, "message": e.message, "path": e.path, "at": iso(e.created_at)}
                for e in rows
            ]
        }


class StartRequest(BaseModel):
    source_path: str | None = None
    upload_id: str | None = None
    workspace: str | None = None
    label: str | None = None


_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}__[A-Za-z0-9._-]{1,200}\.zip$")


def _upload_path(settings, upload_id: str) -> Path:
    if not _UPLOAD_ID_RE.match(upload_id):
        raise HTTPException(status_code=400, detail="invalid upload id")
    p = settings.uploads_dir / upload_id
    if not p.is_file():
        raise HTTPException(status_code=404, detail="upload not found")
    return p


@router.post("/runs")
def start_run(request: Request, body: StartRequest) -> dict[str, Any]:
    settings = get_settings(request)
    if bool(body.source_path) == bool(body.upload_id):
        raise HTTPException(status_code=400, detail="provide exactly one of source_path or upload_id")
    if body.upload_id:
        source = _upload_path(settings, body.upload_id)
    else:
        source = Path(body.source_path.strip().strip('"')).expanduser()
        if not source.exists():
            raise HTTPException(status_code=400, detail=f"path not found: {source}")
        if source.is_file() and not zipfile.is_zipfile(source):
            raise HTTPException(status_code=400, detail="the selected file is not a ZIP archive")
    workspace = body.workspace.strip().strip('"') if body.workspace and body.workspace.strip() else None
    try:
        run_id = run_service.create_run(settings, source, workspace=workspace, label=(body.label or None))
        pid = request.app.state.launcher(settings, run_id)
    except CIAError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"could not start the analysis worker: {exc}")
    return {"run_id": run_id, "pid": pid, "url": f"/runs/{run_id}"}


@router.post("/runs/{run_id}/cancel")
def cancel_run(request: Request, run_id: str) -> dict[str, Any]:
    settings = get_settings(request)
    try:
        ok = run_service.request_cancel(settings, run_id)
    except CIAError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"run_id": run_id, "cancel_requested": ok, "message": "cancellation requested" if ok else "run is not active"}


@router.post("/runs/{run_id}/resume")
def resume_run(request: Request, run_id: str) -> dict[str, Any]:
    settings = get_settings(request)
    run_service.reconcile_stale_runs(settings)
    try:
        run_service.prepare_resume(settings, run_id)
        pid = request.app.state.launcher(settings, run_id)
    except CIAError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"run_id": run_id, "pid": pid, "message": "resumed"}


@router.delete("/runs/{run_id}")
def delete_run(request: Request, run_id: str, background: BackgroundTasks) -> dict[str, Any]:
    settings = get_settings(request)
    # Flag the run as deleting (a fast single-row write) so it disappears from the dashboard at once, then
    # do the slow cascade delete + workspace/report/log removal in the background. A big run (hundreds of
    # thousands of rows, a multi-GB workspace) would otherwise make this request hang.
    try:
        run_service.mark_run_deleting(settings, run_id)
    except CIAError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    background.add_task(run_service.delete_run, settings, run_id)
    return {"run_id": run_id, "deleted": True}


# ---------------------------------------------------------------------------------- uploads
def sanitize_upload_name(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "archive"
    if not base.lower().endswith(".zip"):
        base += ".zip"
    stem = base[:-4][:150].strip("._-") or "archive"
    return stem + ".zip"


@router.put("/uploads")
async def upload_archive(request: Request, filename: str) -> dict[str, Any]:
    """Stream a ZIP archive (raw request body) into the uploads folder without buffering it in memory."""
    settings = get_settings(request)
    if not filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="only .zip archives are accepted")
    limit = settings.limits.max_archive_size_bytes
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail=f"archive larger than limits.max_archive_size_bytes ({limit})")
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    upload_id = f"{uuid.uuid4().hex}__{sanitize_upload_name(filename)}"
    dest = settings.uploads_dir / upload_id
    part = dest.with_name(dest.name + ".part")
    size = 0
    head = b""
    try:
        with open(part, "wb") as fh:  # noqa: ASYNC230 - small sequential chunk writes
            async for chunk in request.stream():
                if not chunk:
                    continue
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail=f"archive larger than limits.max_archive_size_bytes ({limit})")
                if len(head) < 4:
                    head += chunk[: 4 - len(head)]
                fh.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="empty upload")
        if head[:2] != b"PK":
            raise HTTPException(status_code=400, detail="uploaded file is not a ZIP archive")
        os.replace(part, dest)
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return {"upload_id": upload_id, "filename": filename, "size_bytes": size, "path": str(dest)}


# --------------------------------------------------------------------------- file browsing
DIALOG_SCRIPT = (
    "import sys\n"
    "try:\n"
    "    import tkinter as tk\n"
    "    from tkinter import filedialog\n"
    "    r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
    "    p = filedialog.askopenfilename(title='Select the ZIP archive to analyse',"
    " filetypes=[('ZIP archives', '*.zip'), ('All files', '*.*')])\n"
    "    r.destroy()\n"
    "    sys.stdout.write(p or '')\n"
    "except Exception as e:\n"
    "    sys.stderr.write(type(e).__name__ + ': ' + str(e)); sys.exit(3)\n"
)


@router.post("/browse/dialog")
def native_dialog(request: Request) -> dict[str, Any]:
    """Open the operating system's file picker on the machine running CIA (local use only)."""
    try:
        cp = subprocess.run(
            [sys.executable, "-c", DIALOG_SCRIPT],
            capture_output=True,
            text=True,
            timeout=600,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"path": None, "error": "the file dialog was open for more than 10 minutes and was closed"}
    except OSError as exc:
        return {"path": None, "error": f"could not open a file dialog: {exc}"}
    if cp.returncode != 0:
        detail = (cp.stderr or "").strip().splitlines()[-1:] or ["unknown error"]
        return {
            "path": None,
            "error": "a native file dialog is not available on this machine (" + detail[0][:200] + "). "
            "Type the path, use the folder browser or drag and drop the archive instead.",
        }
    path = cp.stdout.strip()
    return {"path": path or None, "error": None if path else "no file selected"}


def _drives() -> list[str]:
    if os.name != "nt":
        return ["/"]
    return [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]


@router.get("/browse")
def browse(request: Request, path: str | None = None, show_hidden: bool = False) -> dict[str, Any]:
    """Read-only listing of folders and .zip files on the local machine (for picking an input)."""
    if not path:
        start = Path.home()
    else:
        start = Path(path).expanduser()
    try:
        start = start.resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if start.is_file():
        start = start.parent
    if not start.is_dir():
        raise HTTPException(status_code=404, detail="folder not found")
    entries: list[dict[str, Any]] = []
    try:
        with os.scandir(start) as it:
            for e in it:
                if not show_hidden and e.name.startswith("."):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        entries.append({"name": e.name, "path": str(Path(e.path)), "type": "dir"})
                    elif e.is_file(follow_symlinks=False) and e.name.lower().endswith(".zip"):
                        entries.append({"name": e.name, "path": str(Path(e.path)), "type": "zip", "size_bytes": e.stat().st_size})
                except OSError:
                    continue
    except PermissionError:
        raise HTTPException(status_code=403, detail="permission denied for this folder")
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    entries.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    parent = str(start.parent) if start.parent != start else None
    return {"path": str(start), "parent": parent, "entries": entries[:5000], "truncated": len(entries) > 5000, "drives": _drives()}
