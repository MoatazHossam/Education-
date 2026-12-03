"""Start / stop the local dashboard server.

``run_server`` binds to localhost (127.0.0.1) by default, picks the next free port when the configured
one is busy, records ``data/cia_server.pid`` + ``data/cia_server.json`` and serves the FastAPI app with
uvicorn. ``stop_server`` stops it (and, by default, asks running analyses to stop gracefully; they stay
resumable with ``cia resume``).
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import webbrowser
from pathlib import Path

import psutil

from cia.core.config import CIASettings
from cia.core.errors import CIAError

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def pid_file(settings: CIASettings) -> Path:
    return settings.data_dir / "cia_server.pid"


def info_file(settings: CIASettings) -> Path:
    return settings.data_dir / "cia_server.json"


def port_is_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        if os.name == "nt":
            # Without exclusive use another program could share the port on Windows.
            excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if excl is not None:
                s.setsockopt(socket.SOL_SOCKET, excl, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(host: str, port: int, fallback_range: int, is_free=port_is_free) -> int:
    """Return ``port`` if free, else the first free port in ``port+1 .. port+fallback_range``."""
    for candidate in range(port, min(65535, port + max(0, fallback_range)) + 1):
        if is_free(host, candidate):
            return candidate
    raise CIAError(
        f"port {port} and the next {fallback_range} ports are busy on {host}; "
        f"start CIA with another port, e.g. 'cia serve --port 8100'"
    )


def _check_host(settings: CIASettings) -> None:
    host = settings.server.host
    if host not in LOOPBACK and not settings.server.allow_remote:
        raise CIAError(
            f"refusing to bind to {host}: CIA only listens on localhost unless server.allow_remote is set to true "
            "in config/cia.yaml (this exposes the dashboard to your network)"
        )


def _url(host: str, port: int) -> str:
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}"


def _write_pid(settings: CIASettings, url: str, port: int) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    pid_file(settings).write_text(str(os.getpid()), encoding="ascii")
    info_file(settings).write_text(
        json.dumps({"pid": os.getpid(), "url": url, "port": port, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}),
        encoding="utf-8",
    )


def _remove_pid(settings: CIASettings, only_if_pid: int | None = None) -> None:
    pf = pid_file(settings)
    try:
        if only_if_pid is not None and pf.exists() and pf.read_text(encoding="ascii").strip() != str(only_if_pid):
            return
    except OSError:
        return
    for p in (pf, info_file(settings)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def run_server(settings: CIASettings, open_browser: bool = False, config_path: str | None = None) -> None:
    import uvicorn

    from cia.api.app import create_app
    from cia.services.runs import reconcile_stale_runs

    _check_host(settings)
    host = settings.server.host
    port = pick_port(host, settings.server.port, settings.server.port_fallback_range)
    url = _url(host, port)
    stale = reconcile_stale_runs(settings)
    app = create_app(settings)
    line = "=" * 64
    print(line)
    print(f"  CIA dashboard: {url}")
    if port != settings.server.port:
        print(f"  NOTE: port {settings.server.port} is busy, so CIA is using port {port} instead.")
    if host not in LOOPBACK:
        print(f"  WARNING: listening on {host} (server.allow_remote is enabled) - reachable from your network.")
    if stale:
        print(f"  {len(stale)} interrupted analyses can be resumed from the dashboard.")
    print("  Stop with Ctrl+C or stop_cia.bat (cia stop).")
    print(line, flush=True)
    _write_pid(settings, url, port)
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False)
    finally:
        _remove_pid(settings, only_if_pid=os.getpid())


def _looks_like_cia(proc: psutil.Process) -> bool:
    try:
        cmd = [c.lower() for c in proc.cmdline()]
    except psutil.Error:
        return False
    joined = " ".join(cmd)
    return "serve" in cmd and ("cia" in joined)


def stop_server(settings: CIASettings, cancel_analyses: bool = True) -> list[str]:
    from sqlalchemy import select

    from cia.core.constants import RunStatus
    from cia.database.models import AnalysisRun
    from cia.database.session import session_scope
    from cia.services.runs import request_cancel

    msgs: list[str] = []
    if cancel_analyses:
        try:
            with session_scope(settings.database_path) as s:
                active = list(s.execute(select(AnalysisRun.id).where(AnalysisRun.status.in_(sorted(RunStatus.ACTIVE)))).scalars())
            for rid in active:
                if request_cancel(settings, rid):
                    msgs.append(f"Cancellation requested for running analysis {rid} (resumable with 'cia resume {rid}').")
        except Exception as exc:  # noqa: BLE001 - database problems must not prevent stopping the server
            msgs.append(f"Could not request cancellation of analyses: {exc}")
    pf = pid_file(settings)
    if not pf.exists():
        msgs.append("The CIA dashboard is not running (no PID file).")
        return msgs
    try:
        pid = int(pf.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        _remove_pid(settings)
        msgs.append("Removed an unreadable PID file; the dashboard was not running.")
        return msgs
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        _remove_pid(settings)
        msgs.append(f"The dashboard (pid {pid}) was not running; removed the stale PID file.")
        return msgs
    if not _looks_like_cia(proc):
        _remove_pid(settings)
        msgs.append(f"PID {pid} belongs to another program; it was not touched. Removed the stale PID file.")
        return msgs
    try:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        msgs.append(f"CIA dashboard stopped (pid {pid}).")
    except psutil.NoSuchProcess:
        msgs.append(f"CIA dashboard stopped (pid {pid}).")
    except psutil.Error as exc:
        msgs.append(f"Could not stop the dashboard (pid {pid}): {exc}")
        return msgs
    _remove_pid(settings)
    return msgs
