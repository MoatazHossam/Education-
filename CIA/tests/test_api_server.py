"""Server start/stop helpers (no real server is started here)."""

from __future__ import annotations

import os
import socket

import pytest

from cia.core.errors import CIAError
from cia.services import server


def test_run_server_refuses_non_loopback_host(cia_home):
    cia_home.server.host = "0.0.0.0"
    cia_home.server.allow_remote = False
    with pytest.raises(CIAError, match="allow_remote"):
        server.run_server(cia_home)


def test_pick_port_fallback():
    busy = {8000, 8001}
    assert server.pick_port("127.0.0.1", 8000, 10, is_free=lambda h, p: p not in busy) == 8002
    assert server.pick_port("127.0.0.1", 8000, 10, is_free=lambda h, p: True) == 8000
    with pytest.raises(CIAError, match="busy"):
        server.pick_port("127.0.0.1", 8000, 3, is_free=lambda h, p: False)


def test_port_is_free_detects_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        assert server.port_is_free("127.0.0.1", port) is False


def test_stop_server_when_not_running(cia_home):
    msgs = server.stop_server(cia_home, cancel_analyses=False)
    assert any("not running" in m for m in msgs)


def test_stop_server_stale_and_foreign_pid(cia_home):
    pf = server.pid_file(cia_home)
    pf.write_text("999999", encoding="ascii")  # almost certainly not a live PID
    msgs = server.stop_server(cia_home, cancel_analyses=False)
    assert not pf.exists() and any("stale" in m or "not running" in m for m in msgs)
    # The test runner itself is alive but is not a CIA server: it must not be killed.
    pf.write_text(str(os.getpid()), encoding="ascii")
    msgs = server.stop_server(cia_home, cancel_analyses=False)
    assert any("another program" in m for m in msgs)
    assert not pf.exists()


def test_stop_server_requests_cancellation(cia_home, make_zip):
    from cia.database.models import AnalysisRun
    from cia.database.session import session_scope
    from cia.services.runs import create_run

    run_id = create_run(cia_home, make_zip({"a/b.py": "x = 1\n"}))
    msgs = server.stop_server(cia_home, cancel_analyses=True)
    assert any(run_id in m for m in msgs)
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, run_id).status == "cancelled"
