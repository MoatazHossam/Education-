"""Run management shared by the CLI and the dashboard: create, launch, cancel, resume, list, delete."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from cia.core.config import CIASettings
from cia.core.constants import PHASE_NAMES, PhaseState, RunStatus
from cia.core.errors import CIAError
from cia.core.ids import new_run_id
from cia.core.resources import pid_alive
from cia.core.timeutil import utcnow
from cia.database.models import AnalysisRun, PhaseStatus
from cia.database.session import init_db, session_scope


def _with_lock_retry(action, what: str, attempts: int = 6):
    """Run a DB write, retrying briefly on SQLite 'database is locked' (a concurrent CIA window or an
    active analysis). On persistent lock, raise a clear CIAError instead of a raw OperationalError/500."""
    last: OperationalError | sqlite3.OperationalError | None = None
    for attempt in range(attempts):
        try:
            return action()
        except (OperationalError, sqlite3.OperationalError) as exc:
            msg = str(exc).lower()
            if "locked" not in msg and "busy" not in msg:
                raise
            last = exc
            time.sleep(0.4 * (attempt + 1))
    raise CIAError(
        f"the database is busy (locked) while trying to {what} - another CIA window or a running analysis "
        "may be using it. Close any other CIA windows, wait for an active run to finish, then try again."
    ) from last


def create_run(
    settings: CIASettings,
    source: str | Path,
    workspace: str | Path | None = None,
    label: str | None = None,
    expected_projects: list[str] | None = None,
    parent_run_id: str | None = None,
) -> str:
    """Register a new run for a ZIP archive or an already-extracted directory."""
    src = Path(source).expanduser()
    if not src.exists():
        raise CIAError(f"input not found: {src}")
    src = src.resolve()
    if src.is_dir():
        kind = "directory"
    elif src.is_file():
        kind = "zip"
    else:
        raise CIAError(f"input is neither a file nor a directory: {src}")
    init_db(settings.database_path)
    run_id = new_run_id()
    ws_root = Path(workspace).expanduser().resolve() if workspace else settings.workspace_dir
    ws = ws_root / run_id
    ws.mkdir(parents=True, exist_ok=True)
    extraction = (ws / "extracted") if kind == "zip" else src

    def _insert() -> None:
        with session_scope(settings.database_path) as s:
            s.add(
                AnalysisRun(
                    id=run_id,
                    label=label,
                    source_path=str(src),
                    source_kind=kind,
                    source_filename=src.name,
                    source_size_bytes=src.stat().st_size if kind == "zip" else None,
                    workspace_path=str(ws),
                    extraction_path=str(extraction),
                    status=RunStatus.QUEUED,
                    expected_projects_json=json.dumps(expected_projects) if expected_projects else None,
                    parent_run_id=parent_run_id,
                    config_json=json.dumps(settings.snapshot(), default=str),
                )
            )
            for i, name in enumerate(PHASE_NAMES):
                s.add(PhaseStatus(run_id=run_id, phase=name, order=i, status=PhaseState.PENDING))

    _with_lock_retry(_insert, "start the analysis")
    return run_id


def launch_worker(settings: CIASettings, run_id: str, config_path: str | None = None) -> int:
    """Start the analysis in a separate, detached Python process. Returns its PID.

    The worker is ``python -m cia worker <run_id>``; it records progress in SQLite, so the dashboard and
    CLI can follow it, cancel it and resume it after an interruption.
    """
    logs = settings.logs_dir
    logs.mkdir(parents=True, exist_ok=True)
    out = open(logs / f"worker-{run_id}.log", "ab")
    cmd = [sys.executable, "-m", "cia", "worker", run_id]
    if config_path:
        cmd += ["--config", str(config_path)]
    env = dict(os.environ)
    env["CIA_HOME"] = str(settings.home_path)
    # Make the worker import THIS copy of CIA regardless of the working directory and of whether the package
    # is pip-installed into the interpreter (source checkouts, portable copies).
    pkg_parent = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = pkg_parent + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    # Force UTF-8 stdio so progress lines with non-Latin names never crash the worker on Windows (cp1252).
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    kwargs: dict[str, Any] = {"stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL, "env": env, "cwd": str(settings.home_path)}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    with session_scope(settings.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        run.worker_pid = proc.pid
        run.status = RunStatus.RUNNING if run.status == RunStatus.QUEUED else run.status
    return proc.pid


def request_cancel(settings: CIASettings, run_id: str) -> bool:
    with session_scope(settings.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        if run is None:
            raise CIAError(f"unknown run {run_id}")
        if run.status not in RunStatus.ACTIVE:
            return False
        run.cancel_requested = True
        if run.status == RunStatus.QUEUED and not pid_alive(run.worker_pid):
            run.status = RunStatus.CANCELLED
            run.finished_at = utcnow()
        return True


def reconcile_stale_runs(settings: CIASettings) -> list[str]:
    """Runs marked running whose worker process is gone become ``interrupted`` (resumable)."""
    changed = []
    with session_scope(settings.database_path) as s:
        for run in s.execute(select(AnalysisRun).where(AnalysisRun.status == RunStatus.RUNNING)).scalars():
            if not pid_alive(run.worker_pid):
                run.status = RunStatus.INTERRUPTED
                run.error = (run.error or "") + " worker process ended unexpectedly; resume with 'cia resume'"
                run.worker_pid = None
                for ph in run.phases:
                    if ph.status == PhaseState.RUNNING:
                        ph.status = PhaseState.PENDING
                changed.append(run.id)
    return changed


def prepare_resume(settings: CIASettings, run_id: str) -> None:
    with session_scope(settings.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        if run is None:
            raise CIAError(f"unknown run {run_id}")
        if run.status in RunStatus.ACTIVE and pid_alive(run.worker_pid):
            raise CIAError(f"run {run_id} is still running (pid {run.worker_pid})")
        if run.status == RunStatus.COMPLETED:
            # Allow re-running phases that failed in a completed run (e.g. a report phase).
            failed = [p for p in run.phases if p.status in (PhaseState.FAILED, PhaseState.CANCELLED, PhaseState.PENDING)]
            if not failed:
                raise CIAError(f"run {run_id} is already completed; nothing to resume")
        for ph in run.phases:
            if ph.status in (PhaseState.RUNNING, PhaseState.FAILED, PhaseState.CANCELLED):
                ph.status = PhaseState.PENDING
        run.status = RunStatus.QUEUED
        run.cancel_requested = False


def list_runs(settings: CIASettings, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    init_db(settings.database_path)
    with session_scope(settings.database_path) as s:
        rows = s.execute(
            select(AnalysisRun).where(AnalysisRun.status != RunStatus.DELETING)
            .order_by(AnalysisRun.created_at.desc()).offset(max(0, offset)).limit(limit)
        ).scalars().all()
        return [run_summary(r) for r in rows]


def count_runs(settings: CIASettings) -> int:
    """Total runs that list_runs pages through (excludes runs currently being deleted)."""
    init_db(settings.database_path)
    with session_scope(settings.database_path) as s:
        return int(
            s.execute(
                select(func.count()).select_from(AnalysisRun).where(AnalysisRun.status != RunStatus.DELETING)
            ).scalar_one()
        )


def run_summary(r: AnalysisRun) -> dict[str, Any]:
    cov = json.loads(r.coverage_json) if r.coverage_json else None
    return {
        "id": r.id,
        "label": r.label,
        "status": r.status,
        "current_phase": r.current_phase,
        "source": r.source_path,
        "source_kind": r.source_kind,
        "source_filename": r.source_filename,
        "source_sha256": r.source_sha256,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "error": r.error,
        "complete": cov.get("complete") if cov else None,
        "banner": cov.get("banner") if cov else None,
        "workspace": r.workspace_path,
    }


@contextmanager
def _immediate_txn(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """A raw SQLite transaction that takes the write lock up front (``BEGIN IMMEDIATE``).

    Why not the ORM here: the default "read a row, then update it" pattern opens a *deferred*
    transaction that only upgrades to a write on the UPDATE/DELETE. Under a concurrent writer (an
    active analysis), if that writer commits after our read took its snapshot, SQLite rejects our
    write *instantly* with "database is locked" and deliberately ignores ``busy_timeout`` (waiting
    could deadlock, so it refuses). Acquiring the write lock first with ``BEGIN IMMEDIATE`` removes
    the stale snapshot, so ``busy_timeout`` governs the wait and the delete no longer fails the moment
    a run happens to be writing. Pairs with :func:`_with_lock_retry`.
    """
    con = sqlite3.connect(str(db_path), timeout=60, isolation_level=None)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        con.execute("PRAGMA foreign_keys=ON")  # so DELETE cascades to the run's child rows
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def mark_run_deleting(settings: CIASettings, run_id: str) -> None:
    """Flag a run for deletion in one fast single-row write so it leaves the listings immediately.

    Deleting a large run is slow (SQLite cascades through every ``files``/``security_findings``/… row, then
    the multi-GB extracted workspace is removed from disk). Doing that inside the HTTP request makes the
    request hang and the row appear "stuck" in the dashboard. Instead the dashboard flags the run here
    (instant), hides ``deleting`` runs from listings, and runs the heavy :func:`delete_run` in the
    background. Refuses an active run (cancel it first)."""
    def _mark() -> None:
        with _immediate_txn(settings.database_path) as con:
            row = con.execute("SELECT status, worker_pid FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise CIAError(f"unknown run {run_id}")
            status, worker_pid = row
            if status in RunStatus.ACTIVE and pid_alive(worker_pid):
                raise CIAError("cancel the run before deleting it")
            con.execute("UPDATE analysis_runs SET status = ? WHERE id = ?", (RunStatus.DELETING, run_id))

    _with_lock_retry(_mark, "mark the run for deletion")


def _delete_run_rows(settings: CIASettings, run_id: str) -> Path:
    """Delete a run and its cascaded rows in one transaction; return the run's workspace path."""
    with _immediate_txn(settings.database_path) as con:
        row = con.execute(
            "SELECT status, worker_pid, workspace_path FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise CIAError(f"unknown run {run_id}")
        status, worker_pid, workspace_path = row
        if status in RunStatus.ACTIVE and pid_alive(worker_pid):
            raise CIAError("cancel the run before deleting it")
        con.execute("DELETE FROM analysis_runs WHERE id = ?", (run_id,))  # cascades via ON DELETE CASCADE
    return Path(workspace_path)


def delete_run(settings: CIASettings, run_id: str, delete_files: bool = True) -> None:
    # The cascade delete is one write transaction; if another CIA window or an active run holds the
    # SQLite write lock it can surface as "database is locked". Retry briefly, then report it clearly.
    ws = _with_lock_retry(lambda: _delete_run_rows(settings, run_id), "delete the run")
    if delete_files:
        _remove_run_files(settings, run_id, ws)


def sweep_deleting_runs(settings: CIASettings) -> int:
    """Finish any runs left in the ``deleting`` state by a previous session (e.g. the dashboard was closed
    mid-delete). Best-effort: a failure to clean one run never blocks the others. Returns how many were
    removed. Safe to call on every dashboard startup; a no-op when nothing is pending."""
    try:
        with session_scope(settings.database_path) as s:
            ids = [r for (r,) in s.execute(
                select(AnalysisRun.id).where(AnalysisRun.status == RunStatus.DELETING)).all()]
    except Exception:
        return 0
    cleaned = 0
    for rid in ids:
        try:
            delete_run(settings, rid)
            cleaned += 1
        except Exception:
            pass
    return cleaned


def _remove_run_files(settings: CIASettings, run_id: str, ws: Path | None) -> None:
    """Remove a run's on-disk artefacts: extraction workspace, reports and worker log.

    Only ever touches directories/files that live directly inside CIA's own workspace/reports/logs dirs
    and are named after the run id (never a user-supplied input directory or archive).
    """
    # Extraction workspace (data/workspaces/<run_id>)
    if ws is not None and ws.name == run_id and ws.exists():
        shutil.rmtree(ws, ignore_errors=True)
    # Reports (reports/<run_id>)
    reports = settings.reports_dir / run_id
    if reports.parent == settings.reports_dir and reports.exists():
        shutil.rmtree(reports, ignore_errors=True)
    # Worker log(s) (logs/worker-<run_id>.log[*])
    try:
        for log in settings.logs_dir.glob(f"worker-{run_id}.log*"):
            try:
                log.unlink()
            except OSError:
                pass
    except OSError:
        pass
