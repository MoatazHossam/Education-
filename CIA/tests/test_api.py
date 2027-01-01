"""Dashboard / API tests (synthetic data only)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cia.api.app import create_app
from cia.api.routes_pages import static_version
from cia.api.routes_runs import RateTracker, sanitize_upload_name
from cia.core.constants import RunStatus
from cia.database.models import AnalysisRun, FileRecord, Project, QualityFinding, Report, SecurityFinding
from cia.database.session import session_scope

BASE = "http://127.0.0.1"


@pytest.fixture
def launched():
    return []


@pytest.fixture
def app(cia_home, launched):
    def fake_launcher(settings, run_id):
        launched.append(run_id)
        return 4242

    def fake_report_launcher(settings, run_id, formats):
        class P:
            def poll(self):
                return 0

        launched.append(("report", run_id, formats))
        return P()

    return create_app(cia_home, launcher=fake_launcher, report_launcher=fake_report_launcher)


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE)


@pytest.fixture
def token(app):
    return app.state.api_token


def H(token):
    return {"X-CIA-Token": token}


SAMPLE = {
    "portfolio/shop/package.json": '{"name": "shop", "version": "1.2.0", "description": "Synthetic shop front"}',
    "portfolio/shop/src/server.js": "const express = require('express');\nconst app = express();\napp.get('/api/items', (q, r) => r.json([]));\n",
    "portfolio/shop/config.js": "const settings = {\n  host: 'localhost',\n  db_password = 'Sup3rS3cretValue',\n};\n",
    "portfolio/billing/pyproject.toml": '[project]\nname = "billing"\nversion = "0.3.0"\n',
    "portfolio/billing/README.md": "# Billing\n\nComputes synthetic invoices for tests.\n",
    "portfolio/billing/billing/core.py": "def total(xs):\n    return sum(xs)\n",
}


@pytest.fixture
def populated(cia_home, make_zip, run_pipeline_for):
    """A run analysed up to discovery, plus synthetic findings inserted directly."""
    z = make_zip(SAMPLE, name="portfolio.zip")
    run_id = run_pipeline_for(z, phases=["validation", "extraction", "inventory", "discovery"])
    with session_scope(cia_home.database_path) as s:
        shop = s.execute(select(Project).where(Project.run_id == run_id, Project.name == "shop")).scalar_one()
        cfg = s.execute(select(FileRecord).where(FileRecord.run_id == run_id, FileRecord.rel_path == "portfolio/shop/config.js")).scalar_one()
        s.add(
            SecurityFinding(
                uid="SEC-000001", run_id=run_id, project_id=shop.id, file_id=cfg.id, path=cfg.rel_path, line=3,
                rule_id="CIA-SECRET-PASSWORD", category="hardcoded_password", finding_class="secret", severity="high",
                confidence="medium", verification_status="potential_vulnerability", title="Hardcoded password",
                evidence="db_password = '[REDACTED value, 16 chars]'", remediation="Move to a secret store", scanner="cia",
            )
        )
        s.add(
            SecurityFinding(
                uid="SEC-000002", run_id=run_id, project_id=shop.id, file_id=cfg.id, path=cfg.rel_path, line=2,
                rule_id="CIA-HTTP", category="insecure_http", finding_class="weakness", severity="low",
                confidence="low", verification_status="heuristic_warning", title="=HYPERLINK(\"x\") test", scanner="cia",
            )
        )
        s.add(
            QualityFinding(
                uid="QLT-000001", run_id=run_id, project_id=shop.id, file_id=cfg.id, path=cfg.rel_path, line=1,
                rule_id="CIA-Q-LONG-FUNC", category="size", severity="medium", message="Function too long", metric_name="lines",
                metric_value=120, threshold=80, basis="measured", tool="cia",
            )
        )
    return run_id


# ------------------------------------------------------------------------------- security
def test_host_header_rejected(client):
    r = client.get("/api/health", headers={"host": "attacker.example"})
    assert r.status_code == 400
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health", headers={"host": "localhost:8000"}).status_code == 200


def test_state_changing_requests_need_token(client, token):
    assert client.post("/api/runs", json={"source_path": "x"}).status_code == 403
    assert client.post("/api/runs", json={"source_path": "x"}, headers={"X-CIA-Token": "wrong"}).status_code == 403
    r = client.post("/api/runs", json={"source_path": "/definitely/not/here.zip"}, headers=H(token))
    assert r.status_code == 400 and "not found" in r.json()["detail"]
    assert client.delete("/api/runs/RUN-x").status_code == 403


def test_cross_origin_refused_even_with_token(client, token):
    r = client.post("/api/runs", json={}, headers={**H(token), "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_security_headers_and_no_cors(client):
    r = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_token_is_persisted(cia_home, app):
    tok_file = cia_home.data_dir / ".cia_api_token"
    assert tok_file.read_text(encoding="ascii").strip() == app.state.api_token
    assert create_app(cia_home).state.api_token == app.state.api_token


# -------------------------------------------------------------------------------- uploads
def test_upload_zip_and_start(client, token, make_zip, launched, cia_home):
    z = make_zip({"a/readme.txt": "hello"})
    r = client.put("/api/uploads?filename=" + "my portfolio (1).zip", content=z.read_bytes(), headers=H(token))
    assert r.status_code == 200, r.text
    up = r.json()
    assert up["upload_id"].endswith("__my_portfolio_1.zip")
    assert (cia_home.uploads_dir / up["upload_id"]).read_bytes() == z.read_bytes()
    r = client.post("/api/runs", json={"upload_id": up["upload_id"], "label": "uploaded"}, headers=H(token))
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    assert launched == [run_id]
    with session_scope(cia_home.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        assert run.source_kind == "zip" and run.label == "uploaded"


def test_upload_rejects_non_zip_and_oversize(client, token, cia_home):
    r = client.put("/api/uploads?filename=notes.txt", content=b"PK\x03\x04data", headers=H(token))
    assert r.status_code == 400
    r = client.put("/api/uploads?filename=fake.zip", content=b"this is not a zip", headers=H(token))
    assert r.status_code == 400 and "not a ZIP" in r.json()["detail"]
    cia_home.limits.max_archive_size_bytes = 10
    r = client.put("/api/uploads?filename=big.zip", content=b"PK\x03\x04" + b"x" * 100, headers=H(token))
    assert r.status_code == 413
    assert not [p for p in cia_home.uploads_dir.iterdir() if p.name.endswith((".part", ".zip"))]


def test_upload_name_sanitised():
    assert sanitize_upload_name("../../evil/..\\x.zip") == "x.zip"
    assert sanitize_upload_name("weird name!!.ZIP").endswith(".zip")
    assert "/" not in sanitize_upload_name("a/b/c.zip")


def test_start_rejects_bad_inputs(client, token, tmp_path):
    assert client.post("/api/runs", json={"upload_id": "../../etc/passwd"}, headers=H(token)).status_code == 400
    assert client.post("/api/runs", json={}, headers=H(token)).status_code == 400
    txt = tmp_path / "file.zip"
    txt.write_text("not a zip", encoding="utf-8")
    r = client.post("/api/runs", json={"source_path": str(txt)}, headers=H(token))
    assert r.status_code == 400 and "not a ZIP" in r.json()["detail"]


def test_start_with_directory_path(client, token, tmp_path, launched):
    d = tmp_path / "extracted"
    (d / "p").mkdir(parents=True)
    (d / "p" / "main.py").write_text("print(1)\n", encoding="utf-8")
    r = client.post("/api/runs", json={"source_path": f'"{d}"'}, headers=H(token))
    assert r.status_code == 200, r.text
    assert r.json()["url"].startswith("/runs/RUN-")
    assert len(launched) == 1


# ------------------------------------------------------------------------- progress etc.
def test_progress_shape(client, populated):
    d = client.get(f"/api/runs/{populated}/progress").json()
    for key in ("run_id", "status", "overall_percent", "phases", "files", "errors", "warnings", "recent_events", "resources", "coverage", "finished"):
        assert key in d
    names = [p["phase"] for p in d["phases"]]
    assert names[:4] == ["validation", "extraction", "inventory", "discovery"]
    val = d["phases"][0]
    assert val["status"] == "completed" and val["percent"] == 100.0
    assert {"items_done", "items_total", "items_remaining", "eta_seconds", "eta_reason", "label"} <= set(val)
    assert "cpu_percent" in d["resources"] and "ram_used_percent" in d["resources"]
    assert 0 < d["overall_percent"] < 100
    assert d["finished"] is True
    assert d["coverage"]["complete"] is False  # analysis phases were not run


def test_eta_only_when_defensible():
    rt = RateTracker()
    assert rt.eta("r", "p", 10, None)[0] is None
    assert rt.eta("r", "p", 1, 100)[0] is None  # < 5 %
    rt.observe("r", "p", 10, now=1000.0)
    rt.observe("r", "p", 20, now=1010.0)
    eta, reason = rt.eta("r", "p", 20, 100, now=1010.0)
    assert eta is None and "collecting" in reason  # only 10 s observed
    rt.observe("r", "p", 40, now=1040.0)
    eta, reason = rt.eta("r", "p", 40, 100, now=1040.0)
    assert eta == pytest.approx(80.0)  # 30 items in 40 s = 0.75/s; 60 remaining -> 80 s
    assert "based on" in reason


def test_eta_math():
    rt = RateTracker()
    rt.observe("r", "p", 10, now=0.0)
    rt.observe("r", "p", 70, now=60.0)  # 1 item / s
    eta, _ = rt.eta("r", "p", 70, 100, now=60.0)
    assert eta == pytest.approx(30.0)


def test_cancel_and_resume_transitions(client, token, cia_home, make_zip, launched):
    from cia.services.runs import create_run

    run_id = create_run(cia_home, make_zip({"x/a.py": "a = 1\n"}))
    r = client.post(f"/api/runs/{run_id}/cancel", headers=H(token))
    assert r.status_code == 200 and r.json()["cancel_requested"] is True
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, run_id).status == RunStatus.CANCELLED
    r = client.post(f"/api/runs/{run_id}/cancel", headers=H(token))
    assert r.json()["cancel_requested"] is False
    r = client.post(f"/api/runs/{run_id}/resume", headers=H(token))
    assert r.status_code == 200, r.text
    assert launched[-1] == run_id
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, run_id).status == RunStatus.QUEUED
    assert client.post("/api/runs/RUN-unknown/cancel", headers=H(token)).status_code == 404


def test_delete_run(client, token, cia_home, make_zip):
    from cia.services.runs import create_run

    run_id = create_run(cia_home, make_zip({"x/a.py": "a = 1\n"}))
    ws = cia_home.workspace_dir / run_id
    assert ws.exists()
    # reports and a worker log for this run must also be removed on delete
    reports = cia_home.reports_dir / run_id
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "CIA_Executive_Report.pdf").write_bytes(b"%PDF-1.4 test\n")
    log = cia_home.logs_dir / f"worker-{run_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("log line\n", encoding="utf-8")
    with session_scope(cia_home.database_path) as s:
        s.get(AnalysisRun, run_id).status = RunStatus.CANCELLED
    assert client.delete(f"/api/runs/{run_id}", headers=H(token)).status_code == 200
    assert not ws.exists()
    assert not reports.exists()  # reports directory removed
    assert not log.exists()  # worker log removed
    assert client.get(f"/api/runs/{run_id}").status_code == 404


def test_delete_run_retries_transient_lock(cia_home, monkeypatch):
    """A transient 'database is locked' (e.g. a second CIA window) is retried, not surfaced as a 500."""
    from sqlalchemy.exc import OperationalError

    from cia.services import runs as R

    calls = {"n": 0}

    def flaky(settings, run_id):
        calls["n"] += 1
        if calls["n"] < 3:
            raise OperationalError("DELETE FROM analysis_runs", {}, Exception("database is locked"))
        return cia_home.workspace_dir / run_id  # does not exist -> file cleanup is skipped

    monkeypatch.setattr(R, "_delete_run_rows", flaky)
    monkeypatch.setattr(R.time, "sleep", lambda *_a: None)
    R.delete_run(cia_home, "RUN-x")  # must not raise
    assert calls["n"] == 3


def test_with_lock_retry_helper(monkeypatch):
    """The shared retry helper (used by create_run and delete_run) retries a transient lock, re-raises a
    non-lock OperationalError unchanged, and converts a persistent lock to a clear CIAError."""
    from sqlalchemy.exc import OperationalError

    from cia.core.errors import CIAError
    from cia.services import runs as R

    monkeypatch.setattr(R.time, "sleep", lambda *_a: None)

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise OperationalError("INSERT", {}, Exception("database is locked"))
        return "ok"

    assert R._with_lock_retry(flaky, "do a thing") == "ok" and calls["n"] == 3

    with pytest.raises(CIAError) as ei:
        R._with_lock_retry(lambda: (_ for _ in ()).throw(OperationalError("X", {}, Exception("database is locked"))), "start the analysis")
    assert "busy" in str(ei.value).lower() and "start the analysis" in str(ei.value)

    with pytest.raises(OperationalError):  # a non-lock error is not swallowed
        R._with_lock_retry(lambda: (_ for _ in ()).throw(OperationalError("X", {}, Exception("no such table"))), "x")


def test_delete_run_persistent_lock_raises_clear_error(cia_home, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from cia.core.errors import CIAError
    from cia.services import runs as R

    monkeypatch.setattr(R, "_delete_run_rows",
                        lambda s, r: (_ for _ in ()).throw(OperationalError("DELETE", {}, Exception("database is locked"))))
    monkeypatch.setattr(R.time, "sleep", lambda *_a: None)
    with pytest.raises(CIAError) as ei:
        R.delete_run(cia_home, "RUN-x")
    assert "busy" in str(ei.value).lower()


def test_mark_run_deleting_hides_run_immediately(cia_home, make_zip):
    """A delete flags the run (fast) so it leaves listings at once; the row + files go in the background."""
    from cia.core.constants import RunStatus
    from cia.services.runs import create_run, list_runs, mark_run_deleting

    run_id = create_run(cia_home, make_zip({"x/a.py": "a = 1\n"}))
    assert any(r["id"] == run_id for r in list_runs(cia_home))
    mark_run_deleting(cia_home, run_id)
    # Hidden from listings right away, but the row still exists (to be cleaned in the background).
    assert all(r["id"] != run_id for r in list_runs(cia_home))
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, run_id).status == RunStatus.DELETING


def test_immediate_txn_holds_write_lock_up_front(cia_home):
    """The delete path opens its transaction with BEGIN IMMEDIATE so it holds the write lock before it
    reads. That is what stops a concurrent writer (an active analysis) from advancing the WAL past the
    delete's snapshot and making the subsequent write fail instantly with 'database is locked' (SQLite
    refuses to honour busy_timeout for that snapshot-upgrade, to avoid a deadlock). Verify a second
    connection cannot acquire the write lock while _immediate_txn is open."""
    import sqlite3

    from cia.services.runs import _immediate_txn

    db = str(cia_home.database_path)
    with _immediate_txn(db) as con:
        con.execute("SELECT status FROM analysis_runs LIMIT 1")  # we read AFTER taking the write lock
        other = sqlite3.connect(db, timeout=0)
        other.execute("PRAGMA busy_timeout=0")  # do not wait - prove the lock is already held
        try:
            with pytest.raises(sqlite3.OperationalError) as ei:
                other.execute("BEGIN IMMEDIATE")
                other.execute("UPDATE schema_meta SET value = value WHERE key = 'schema_version'")
                other.commit()
            assert "locked" in str(ei.value).lower()
        finally:
            other.close()


def test_delete_run_succeeds_under_concurrent_writer(cia_home, make_zip):
    """Regression: deleting a previous run must not fail with 'database is locked' while another
    connection keeps committing writes (an active analysis). Before the fix, mark/delete read a row
    and then upgraded to a write in the same transaction, which SQLite rejected the instant a
    concurrent commit landed; now the write lock is taken up front so the delete waits and succeeds,
    cascading away the run's child rows."""
    import sqlite3
    import threading
    import time as _t

    from cia.database.models import SecurityFinding
    from cia.services.runs import create_run, delete_run, mark_run_deleting

    run_id = create_run(cia_home, make_zip({"x/a.py": "a = 1\n"}))
    with session_scope(cia_home.database_path) as s:
        for i in range(30):
            s.add(SecurityFinding(run_id=run_id, rule_id="X", category="c", finding_class="vulnerability",
                                  severity="low", confidence="low", verification_status="unverified",
                                  title="t", scanner="cia", path="f%d.py" % i, line=1))

    db = str(cia_home.database_path)
    stop = threading.Event()

    def hammer():
        con = sqlite3.connect(db, timeout=60)
        con.execute("PRAGMA busy_timeout=60000")
        try:
            while not stop.is_set():
                try:
                    con.execute("BEGIN IMMEDIATE")
                    con.execute("UPDATE schema_meta SET value = value WHERE key = 'schema_version'")
                    con.commit()
                except sqlite3.OperationalError:
                    pass
                _t.sleep(0.003)
        finally:
            con.close()

    t = threading.Thread(target=hammer, daemon=True)
    t.start()
    _t.sleep(0.02)
    try:
        mark_run_deleting(cia_home, run_id)
        delete_run(cia_home, run_id)
    finally:
        stop.set()
        t.join(timeout=5)

    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, run_id) is None
        assert s.query(SecurityFinding).filter_by(run_id=run_id).count() == 0


def test_list_runs_pagination_pages_through_all(cia_home, make_zip):
    """The runs listing pages through every run via offset, and count_runs reports the true total."""
    from cia.services.runs import count_runs, create_run, list_runs, mark_run_deleting

    ids = [create_run(cia_home, make_zip({"x/a.py": "a = %d\n" % i})) for i in range(5)]
    assert count_runs(cia_home) == 5
    # Page through in chunks of 2 using offset; the union must cover every run with no duplicates.
    seen: list[str] = []
    for off in (0, 2, 4):
        page = list_runs(cia_home, 2, off)
        assert len(page) <= 2
        seen.extend(r["id"] for r in page)
    assert sorted(seen) == sorted(ids)
    assert len(seen) == len(set(seen))  # no run appears on two pages
    assert list_runs(cia_home, 50, 100) == []  # offset past the end yields nothing
    # A run being deleted drops out of both the count and the pages.
    mark_run_deleting(cia_home, ids[0])
    assert count_runs(cia_home) == 4
    assert all(r["id"] != ids[0] for r in list_runs(cia_home, 50))


def test_mark_run_deleting_refuses_active_run(cia_home, make_zip):
    import os

    from cia.core.constants import RunStatus
    from cia.core.errors import CIAError
    from cia.services.runs import create_run, mark_run_deleting

    run_id = create_run(cia_home, make_zip({"x/a.py": "a = 1\n"}))
    with session_scope(cia_home.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        run.status = RunStatus.RUNNING
        run.worker_pid = os.getpid()  # a live pid -> must refuse until cancelled
    with pytest.raises(CIAError) as ei:
        mark_run_deleting(cia_home, run_id)
    assert "cancel" in str(ei.value).lower()


def test_sweep_deleting_runs_finishes_pending(cia_home, make_zip):
    """A run left in the 'deleting' state (crash mid-delete) is cleaned up by the startup sweep."""
    from cia.core.constants import RunStatus
    from cia.services.runs import create_run, sweep_deleting_runs

    run_id = create_run(cia_home, make_zip({"x/a.py": "a = 1\n"}))
    ws = cia_home.workspace_dir / run_id
    assert ws.exists()
    with session_scope(cia_home.database_path) as s:
        s.get(AnalysisRun, run_id).status = RunStatus.DELETING
    assert sweep_deleting_runs(cia_home) == 1
    assert not ws.exists()
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, run_id) is None
    assert sweep_deleting_runs(cia_home) == 0  # nothing left to do


# ----------------------------------------------------------------------- data endpoints
def test_projects_list_and_detail(client, populated):
    d = client.get(f"/api/runs/{populated}/projects").json()
    names = {p["name"] for p in d["projects"]}
    assert {"shop", "billing"} <= names
    shop = next(p for p in d["projects"] if p["name"] == "shop")
    assert shop["security"] == {"high": 1, "low": 1}
    assert client.get(f"/api/runs/{populated}/projects?q=billing").json()["projects"][0]["name"] == "billing"
    det = client.get(f"/api/runs/{populated}/projects/{shop['uid']}").json()
    assert det["stated_description"] == "Synthetic shop front"
    assert det["languages"] and isinstance(det["diagrams"], list)
    billing = next(p for p in d["projects"] if p["name"] == "billing")
    det = client.get(f"/api/runs/{populated}/projects/{billing['uid']}").json()
    assert det["stated_description"].startswith("Computes synthetic invoices")
    assert det["description_source"].startswith("portfolio/billing/README.md:")
    assert client.get(f"/api/runs/{populated}/projects/P9999").status_code == 404


def test_findings_filters_and_csv(client, populated):
    d = client.get(f"/api/runs/{populated}/findings").json()
    assert d["total"] == 2 and d["items"][0]["severity"] == "high"  # sorted by severity
    assert client.get(f"/api/runs/{populated}/findings?severity=low").json()["total"] == 1
    assert client.get(f"/api/runs/{populated}/findings?q=password").json()["total"] == 1
    assert client.get(f"/api/runs/{populated}/findings?file=config.js").json()["total"] == 2
    assert client.get(f"/api/runs/{populated}/findings?project=P9999").json()["total"] == 0
    q = client.get(f"/api/runs/{populated}/findings?type=quality").json()
    assert q["total"] == 1 and q["items"][0]["metric_value"] == 120
    assert client.get(f"/api/runs/{populated}/findings?type=bogus").status_code == 400
    r = client.get(f"/api/runs/{populated}/findings.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    text = r.text
    assert "SEC-000001" in text and "Sup3rS3cretValue" not in text
    assert "'=HYPERLINK" in text  # spreadsheet formula injection neutralised


def test_findings_include_suggested_fix(client, populated):
    d = client.get(f"/api/runs/{populated}/findings").json()
    for item in d["items"]:
        assert "suggested_fix" in item
        assert item["suggested_fix"]["summary"]  # never blank (falls back to remediation)


def test_findings_include_analysis_basis(client, populated):
    # every security finding carries the evidence-tier field (the two synthetic ones are a secret + a
    # non-CIA-SEC weakness, so both are "not applicable" / null — the key must still be present).
    d = client.get(f"/api/runs/{populated}/findings").json()
    for item in d["items"]:
        assert "analysis_basis" in item
        assert item["analysis_basis"] in (None, "dataflow", "pattern")


def test_analysis_basis_tiers():
    from cia.api.routes_data import analysis_basis

    # data-flow / taint reachability
    assert analysis_basis("cia-taint", "CIA-TAINT-JAVA-XF-SQLI", "vulnerability", {}) == "dataflow"
    assert analysis_basis("cia", "CIA-TAINT-JS-CMDI", "vulnerability", {"basis": "same_function"}) == "dataflow"
    assert analysis_basis("cia", "CIA-SEC-SQLI-JAVA", "weakness", {"basis": "cross_function_data_flow"}) == "dataflow"
    # pattern-rule match only
    assert analysis_basis("cia", "CIA-SEC-CRYPTO-WEAK-HASH-JAVA", "weakness", {}) == "pattern"
    assert analysis_basis("cia", "CIA-SEC-SQLI-JAVA", "vulnerability", None) == "pattern"
    # not applicable: dependency / secret / external-tool findings
    assert analysis_basis("cia-advisories", "CIA-ADV-CVE-2021-1", "dependency", {}) is None
    assert analysis_basis("cia", "CIA-SECRET-PASSWORD", "secret", {}) is None
    assert analysis_basis("semgrep", "java.lang.security.audit.xss", "vulnerability", {}) is None


def test_findings_triage_suppress(client, populated):
    # Suppress the CIA-HTTP (low) finding via a .ciaignore rule -> only the secret remains.
    d = client.get(f"/api/runs/{populated}/findings", params={"suppress": "CIA-HTTP"}).json()
    assert d["total"] == 1
    assert d["items"][0]["rule_id"] == "CIA-SECRET-PASSWORD"
    assert d["triage"]["suppressed"] == 1
    assert d["triage"]["shown"] == 1 and d["triage"]["total"] == 2


def test_findings_triage_baseline_new_only(client, populated):
    # Using the run as its own baseline means everything is pre-existing -> nothing new.
    d = client.get(f"/api/runs/{populated}/findings", params={"baseline_run": populated}).json()
    assert d["total"] == 0
    assert d["triage"]["baselined"] == 2 and d["triage"]["shown"] == 0


def test_findings_no_triage_block_without_params(client, populated):
    d = client.get(f"/api/runs/{populated}/findings").json()
    assert "triage" not in d  # the fast path stays unchanged when no triage is requested


def test_coverage_endpoint(client):
    d = client.get("/api/coverage").json()
    assert d["summary"]["cwe_top25"]["covered"] >= 1
    assert len(d["cwe_top25"]) == 25 and len(d["owasp_top10"]) == 10
    assert "detector" in d["disclaimer"].lower()


def test_report_sarif_format_accepted(client, token, populated):
    ok = client.post(f"/api/runs/{populated}/reports", json={"formats": ["sarif"]}, headers=H(token))
    assert ok.status_code == 200
    bad = client.post(f"/api/runs/{populated}/reports", json={"formats": ["bogus"]}, headers=H(token))
    assert bad.status_code == 400


def test_portfolio(client, populated):
    d = client.get(f"/api/runs/{populated}/portfolio").json()
    assert d["project_count"] >= 2
    assert d["security"]["by_severity"]["high"] == 1
    assert any(lang["language"] == "JavaScript" for lang in d["languages"])
    assert "Absence of findings" in d["security"]["note"]
    # portfolio security risk score (heuristic)
    assert d["risk"]["portfolio_risk_index"] > 0 and d["risk"]["band"] in ("low", "medium", "high", "critical")
    assert d["risk"]["projects_at_risk"] >= 1 and "Absence of findings" in d["risk"]["statement"]


def test_evidence_masks_secrets_and_blocks_traversal(client, populated):
    r = client.get(f"/api/runs/{populated}/evidence", params={"path": "portfolio/shop/config.js", "line": 3, "context": 5})
    assert r.status_code == 200, r.text
    body = json.dumps(r.json())
    assert "Sup3rS3cretValue" not in body
    line3 = next(ln for ln in r.json()["lines"] if ln["n"] == 3)
    assert line3["masked"] and line3["highlight"]
    for bad in ("../../../etc/passwd", "/etc/passwd", "portfolio/../../x", "C:/Windows/win.ini", "portfolio/shop/missing.js"):
        assert client.get(f"/api/runs/{populated}/evidence", params={"path": bad}).status_code == 404


def test_report_download_registry_only(client, populated, cia_home, tmp_path):
    inside = cia_home.reports_dir / populated / "CIA_Export.json"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text('{"ok": true}', encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("do not serve", encoding="utf-8")
    with session_scope(cia_home.database_path) as s:
        good = Report(run_id=populated, kind="json", path=str(inside), size_bytes=12)
        bad = Report(run_id=populated, kind="json", path=str(outside), size_bytes=12)
        s.add_all([good, bad])
        s.flush()
        good_id, bad_id = good.id, bad.id
    r = client.get(f"/api/reports/{good_id}/download")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert client.get(f"/api/reports/{bad_id}/download").status_code == 404
    assert client.get("/api/reports/999999/download").status_code == 404
    lst = client.get(f"/api/runs/{populated}/reports").json()
    assert {x["id"] for x in lst["reports"]} == {good_id, bad_id}


def test_report_generation_job(client, token, populated, launched):
    r = client.post(f"/api/runs/{populated}/reports", json={"formats": ["pdf", "json"]}, headers=H(token))
    assert r.status_code == 200, r.text
    assert ("report", populated, ["pdf", "json"]) in launched
    assert client.get(f"/api/runs/{populated}/reports/status").json()["state"] == "completed"
    assert client.post(f"/api/runs/{populated}/reports", json={"formats": ["exe"]}, headers=H(token)).status_code == 400


def test_compare_endpoint(client, populated):
    assert client.get("/api/compare", params={"a": populated, "b": populated}).status_code == 400
    assert client.get("/api/compare", params={"a": populated, "b": "RUN-nope"}).status_code == 404


def test_d365_endpoint_without_content(client, populated):
    d = client.get(f"/api/runs/{populated}/d365").json()
    assert d["available"] in (False, True)
    if not d["available"]:
        assert d["reason"]


def test_d365_graph_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/d365/graph").json()
    assert d["available"] in (False, True)
    if not d["available"]:
        assert d["reason"]
    else:
        g = d["graph"]
        assert isinstance(g["nodes"], list) and isinstance(g["edges"], list)
        assert "stats" in g and "limitations" in g
    assert client.get("/api/runs/RUN-nope/d365/graph").status_code == 404


def test_d365_process_risk_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/d365/process-risk").json()
    assert d["available"] in (False, True)
    if not d["available"]:
        assert d["reason"]
    else:
        pr = d["process_risk"]
        assert isinstance(pr["processes"], list)
        assert "stats" in pr and "limitations" in pr
    assert client.get("/api/runs/RUN-nope/d365/process-risk").status_code == 404


def test_d365_element_graph_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/d365/graph/elements", params={"package": "AppSuite"}).json()
    assert d["available"] in (False, True)
    if not d["available"]:
        assert d["reason"]
    else:
        assert isinstance(d["graph"]["nodes"], list) and d["graph"]["package"] == "AppSuite"
    # the package query parameter is required
    assert client.get(f"/api/runs/{populated}/d365/graph/elements").status_code == 422
    assert client.get("/api/runs/RUN-nope/d365/graph/elements", params={"package": "X"}).status_code == 404


def test_d365_hotspots_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/d365/hotspots").json()
    assert d["available"] in (False, True)
    if not d["available"]:
        assert d["reason"]
    else:
        assert isinstance(d["hotspots"]["hotspots"], list) and "stats" in d["hotspots"]
    assert client.get("/api/runs/RUN-nope/d365/hotspots").status_code == 404


def test_d365_blast_radius_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/d365/blast-radius", params={"element": "Whatever"}).json()
    assert d["available"] in (False, True)
    if d["available"]:
        assert "target" in d["blast"] and isinstance(d["blast"]["elements"], list)
    else:
        assert d["reason"]
    # the element query parameter is required
    assert client.get(f"/api/runs/{populated}/d365/blast-radius").status_code == 422
    assert client.get("/api/runs/RUN-nope/d365/blast-radius", params={"element": "X"}).status_code == 404


def test_code_graph_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/code/graph").json()
    assert d["available"] in (False, True)
    if d["available"]:
        g = d["graph"]
        assert isinstance(g["nodes"], list) and isinstance(g["edges"], list) and "stats" in g
        ids = {n["data"]["id"] for n in g["nodes"]}
        for e in g["edges"]:
            assert e["data"]["source"] in ids and e["data"]["target"] in ids
    else:
        assert d["reason"]
    assert client.get("/api/runs/RUN-nope/code/graph").status_code == 404


def test_code_hotspots_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/code/hotspots").json()
    assert d["available"] in (False, True)
    if d["available"]:
        assert isinstance(d["hotspots"]["hotspots"], list) and "stats" in d["hotspots"]
    else:
        assert d["reason"]
    assert client.get("/api/runs/RUN-nope/code/hotspots").status_code == 404


def test_code_blast_radius_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/code/blast-radius", params={"file": "nope/does-not-exist.py"}).json()
    assert d["available"] in (False, True)
    if d["available"]:
        assert "target" in d["blast"] and isinstance(d["blast"]["files"], list)
    else:
        assert d["reason"]
    # the file query parameter is required
    assert client.get(f"/api/runs/{populated}/code/blast-radius").status_code == 422
    assert client.get("/api/runs/RUN-nope/code/blast-radius", params={"file": "x.py"}).status_code == 404


def test_code_file_symbols_endpoint(client, populated):
    # a nonexistent file id is reported, not crashed
    miss = client.get(f"/api/runs/{populated}/code/file-symbols", params={"file_id": 999999}).json()
    assert miss["available"] is False and miss["reason"]
    # file_id is required; unknown run is 404
    assert client.get(f"/api/runs/{populated}/code/file-symbols").status_code == 422
    assert client.get("/api/runs/RUN-nope/code/file-symbols", params={"file_id": 1}).status_code == 404
    # drill into a real file drawn on the code graph, if any; assert the shape when symbols exist
    g = client.get(f"/api/runs/{populated}/code/graph").json()
    if g.get("available"):
        for node in g["graph"]["nodes"]:
            d = client.get(f"/api/runs/{populated}/code/file-symbols", params={"file_id": node["data"]["id"]}).json()
            assert d["available"] in (False, True)
            if d["available"]:
                assert "file" in d["drill"] and isinstance(d["drill"]["symbols"], list)
                assert all("risk_band" in sym and "depth" in sym for sym in d["drill"]["symbols"])
                break


def test_events_endpoint(client, populated):
    d = client.get(f"/api/runs/{populated}/events").json()
    assert isinstance(d["events"], list)


# -------------------------------------------------------------------------- browsing
def test_directory_browser(client, tmp_path):
    (tmp_path / "folder").mkdir()
    (tmp_path / "a.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    d = client.get("/api/browse", params={"path": str(tmp_path)}).json()
    names = {(e["name"], e["type"]) for e in d["entries"]}
    assert ("folder", "dir") in names and ("a.zip", "zip") in names
    assert not any(n == "notes.txt" for n, _ in names)
    assert d["parent"] == str(tmp_path.parent)
    assert client.get("/api/browse", params={"path": str(tmp_path / "missing")}).status_code == 404


def test_native_dialog_reports_unavailability(client, token, monkeypatch):
    import subprocess

    import cia.api.routes_runs as rr

    class CP:
        returncode = 3
        stdout = ""
        stderr = "TclError: no display name and no $DISPLAY environment variable"

    monkeypatch.setattr(rr.subprocess, "run", lambda *a, **k: CP())
    d = client.post("/api/browse/dialog", headers=H(token)).json()
    assert d["path"] is None and "not available" in d["error"]

    class OK:
        returncode = 0
        stdout = "D:/Archives/portfolio.zip"
        stderr = ""

    monkeypatch.setattr(rr.subprocess, "run", lambda *a, **k: OK())
    assert client.post("/api/browse/dialog", headers=H(token)).json()["path"] == "D:/Archives/portfolio.zip"
    assert subprocess  # keep import used


# ------------------------------------------------------------------------------- pages
@pytest.mark.parametrize(
    "suffix,heading",
    [
        ("", "Analysis progress"),
        ("/projects", "Project Explorer"),
        ("/findings", "Findings"),
        ("/portfolio", "Portfolio Dashboard"),
        ("/dependency-map", "Dependency &amp; Impact Map"),
        ("/reports", "Reports"),
        ("/d365", "Dynamics 365 Finance"),
        ("/evidence?path=portfolio/shop/config.js&line=3", "Evidence"),
    ],
)
def test_run_pages_render(client, populated, suffix, heading):
    r = client.get(f"/runs/{populated}{suffix}")
    assert r.status_code == 200
    assert heading in r.text
    assert 'name="cia-token"' in r.text
    assert populated in r.text


def test_home_and_compare_pages(client, populated):
    r = client.get("/")
    assert r.status_code == 200 and "Start a new analysis" in r.text and "Previous analyses" in r.text
    assert populated in r.text
    # each previous run offers a Delete action wired to the DELETE endpoint
    assert "btn-del-run" in r.text and f'data-run="{populated}"' in r.text
    assert "Compare analysis runs" in client.get("/compare").text


def test_static_links_carry_a_content_version(client, populated):
    """After an update the file names stay the same; the ?v= token makes the browser fetch the new CSS/JS."""
    token = static_version()
    assert re.fullmatch(r"[0-9a-f]{12}", token)
    for page in ("/", "/compare", f"/runs/{populated}"):
        html = client.get(page).text
        urls = re.findall(r'(?:href|src)="(/static/[^"]+)"', html)
        assert urls and all(u.endswith("?v=" + token) for u in urls), urls
        for u in urls:
            assert client.get(u).status_code == 200


def test_static_version_follows_file_contents(tmp_path):
    (tmp_path / "js").mkdir()
    app_js = tmp_path / "js" / "app.js"
    app_js.write_text("console.log(1);", encoding="utf-8")
    first = static_version(tmp_path)
    assert static_version(tmp_path) == first  # stable while nothing changes
    app_js.write_text("console.log(2);", encoding="utf-8")
    second = static_version(tmp_path)
    assert second != first
    (tmp_path / "css").mkdir()
    (tmp_path / "css" / "cia.css").write_text("body{}", encoding="utf-8")
    assert static_version(tmp_path) not in (first, second)


def test_project_page_and_unknown_run(client, populated):
    with session_scope(Path(client.app.state.settings.database_path)) as s:
        uid = s.execute(select(Project.uid).where(Project.run_id == populated)).scalars().first()
    r = client.get(f"/runs/{populated}/projects/{uid}")
    assert r.status_code == 200 and "Architecture diagrams" in r.text and "mermaid.min.js" in r.text
    r = client.get("/runs/RUN-unknown", headers={"accept": "text/html"})
    assert r.status_code == 404 and "Error 404" in r.text


def test_static_assets_served(client):
    assert client.get("/static/vendor/bootstrap.min.css").status_code == 200
    assert client.get("/static/js/app.js").status_code == 200
    assert client.get("/static/js/charts.js").status_code == 200


def test_stored_evidence_not_double_masked_but_raw_values_redacted():
    from cia.api.routes_data import safe_redact

    already = "db_password = '[REDACTED value, 16 chars]'"
    assert safe_redact(already) == already
    raw = "api_key = 'abcdEFGH12345678xyz'"
    out = safe_redact(raw)
    assert "abcdEFGH12345678xyz" not in out and "[REDACTED" in out
    assert safe_redact(None) is None


def test_finding_evidence_rendered_once(client, populated):
    item = next(i for i in client.get(f"/api/runs/{populated}/findings").json()["items"] if i["uid"] == "SEC-000001")
    assert item["evidence"] == "db_password = '[REDACTED value, 16 chars]'"
