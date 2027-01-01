"""Core: configuration, masking, coverage, database (persistence, transactions, backup/restore), cancel/resume."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from sqlalchemy import func, select

from cia.core.cancel import CancelToken
from cia.core.config import load_settings
from cia.core.coverage import COMPLETE_BANNER, INCOMPLETE_BANNER, compute_coverage
from cia.core.masking import mask_value, redact_line, redact_text, secret_fingerprint
from cia.database.models import AnalysisRun, FileRecord, PhaseStatus, Project
from cia.database.session import backup_database, init_db, integrity_check, restore_database, session_scope


# ---------------------------------------------------------------- configuration
def test_config_layering(tmp_path):
    home = tmp_path / "h"
    (home / "config").mkdir(parents=True)
    (home / "config" / "cia.yaml").write_text("analysis:\n  workers: 3\nserver:\n  port: 8100\n", encoding="utf-8")
    s = load_settings(home=home, environ={"CIA_ANALYSIS__WORKERS": "4", "CIA_LIMITS__MAX_NESTED_DEPTH": "1"})
    assert s.analysis.workers == 4  # env beats file
    assert s.server.port == 8100
    assert s.limits.max_nested_depth == 1
    s2 = load_settings(home=home, environ={}, overrides={"analysis": {"workers": 1}})
    assert s2.analysis.workers == 1
    assert s2.database_path == home / "data" / "cia.db"


def test_config_refuses_public_bind(tmp_path):
    with pytest.raises(ValueError):
        load_settings(home=tmp_path, environ={}, overrides={"server": {"host": "0.0.0.0"}})
    s = load_settings(home=tmp_path, environ={}, overrides={"server": {"host": "0.0.0.0", "allow_remote": True}})
    assert s.server.host == "0.0.0.0"


def test_ai_disabled_by_default(tmp_path):
    s = load_settings(home=tmp_path, environ={})
    assert s.ai.enabled is False and s.ai.provider == "none" and s.ai.require_confirmation is True
    assert s.server.host == "127.0.0.1" and s.server.port == 8000


def test_d365_dev_example_config_enables_compiler_and_overlayering():
    # The dev-machine example must stay valid against the config schema and actually turn both features on.
    example = Path(__file__).resolve().parents[1] / "config" / "cia.d365-dev.example.yaml"
    s = load_settings(config_path=example)
    assert s.d365.allow_compiler_runs is True           # compiler / Best Practice diagnostics enabled
    assert s.d365.xppc_path and s.d365.packages_dir      # tooling + standard metadata (overlayering) configured
    assert s.analysis.workers == 2                       # unrelated sections keep their defaults (partial config)


# ---------------------------------------------------------------- masking
def test_masking(cia_home):
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    assert token not in mask_value(token)
    assert mask_value(token).startswith("ghp_")
    pw = "Sup3r" + "Secret" + "Value!"
    assert pw not in mask_value(pw)
    line = f'password = "{pw}"'
    assert pw not in redact_line(line) and "password" in redact_line(line)
    url = "postgres://admin:" + pw + "@db.example.invalid/x"
    assert pw not in redact_line(url)
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow" + "IBAAKCAQEA\nabc\n-----END RSA PRIVATE KEY-----\n"
    red, n = redact_text(pem)
    assert "MIIEow" not in red and n >= 2
    assert redact_line("password = os.environ['DB_PASSWORD']") == "password = os.environ['DB_PASSWORD']"
    assert secret_fingerprint(pw) == secret_fingerprint(pw) != secret_fingerprint(pw + "x")
    assert len(secret_fingerprint(pw)) == 12


# ---------------------------------------------------------------- coverage
def _seed_run(settings, statuses: list[tuple[str, str, str]]):
    """statuses: (extraction_status, eligibility, analysis_status)"""
    from cia.services.runs import create_run

    src = settings.home_path / "dummy.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("a.txt", "x")
    run_id = create_run(settings, src)
    with session_scope(settings.database_path) as s:
        for i, (x, e, a) in enumerate(statuses):
            s.add(FileRecord(run_id=run_id, rel_path=f"f{i}", filename=f"f{i}", extraction_status=x, inventory_status="done",
                             analysis_eligibility=e, analysis_status=a))
        for ph in s.execute(select(PhaseStatus).where(PhaseStatus.run_id == run_id)).scalars():
            ph.status = "completed"
    return run_id


def test_coverage_complete_and_incomplete(cia_home):
    rid = _seed_run(cia_home, [("extracted", "eligible", "analyzed"), ("extracted", "ineligible", "metadata_only"),
                               ("extracted", "ineligible", "excluded")])
    with session_scope(cia_home.database_path) as s:
        cov = compute_coverage(s, rid)
    assert cov["complete"] and cov["banner"] == COMPLETE_BANNER
    assert cov["inventory_coverage_pct"] == 100.0 and cov["content_analysis_coverage_pct"] == 100.0
    assert cov["eligible_files"] == 1 and cov["metadata_only"] == 1 and cov["excluded"] == 1

    rid2 = _seed_run(cia_home, [("extracted", "eligible", "analyzed"), ("extracted", "eligible", "partial"),
                                ("extracted", "eligible", "failed"), ("extracted", "eligible", "pending"), ("encrypted", "ineligible", "metadata_only")])
    with session_scope(cia_home.database_path) as s:
        cov = compute_coverage(s, rid2)
    assert not cov["complete"] and cov["banner"] == INCOMPLETE_BANNER
    assert cov["content_analysis_coverage_pct"] == 25.0
    assert cov["content_analysis_coverage_incl_partial_pct"] == 50.0
    assert cov["inventory_coverage_pct"] == 100.0  # inventory coverage is NOT content coverage
    unmet = {c["condition"] for c in cov["conditions"] if not c["satisfied"]}
    assert "every eligible file fully analysed" in unmet and "no encrypted entries left unread" in unmet
    assert cov["project_discovery_coverage"]["measurable"] is False


def test_project_discovery_coverage_with_expected_roots(cia_home, make_zip):
    from cia.services.pipeline import run_pipeline
    from cia.services.runs import create_run

    p = make_zip({"a/package.json": "{}", "a/i.js": "1", "b/pyproject.toml": '[project]\nname="b"\n'})
    rid = create_run(cia_home, p, expected_projects=["a", "b", "c"])
    run_pipeline(cia_home, rid, only_phases=["validation", "extraction", "inventory", "discovery"])
    with session_scope(cia_home.database_path) as s:
        cov = compute_coverage(s, rid)
    pc = cov["project_discovery_coverage"]
    assert pc["measurable"] and pc["expected"] == 3 and pc["detected"] == 2 and pc["missing"] == ["c"]


# ---------------------------------------------------------------- database
def test_persistence_backup_restore_and_integrity(cia_home, run_pipeline_for, make_zip, tmp_path):
    rid = run_pipeline_for(make_zip({"a/package.json": '{"name":"a"}', "a/x.js": "1\n"}), phases=["validation", "extraction", "inventory", "discovery"])
    assert integrity_check(cia_home.database_path)["ok"]
    backup = backup_database(cia_home.database_path, cia_home.backups_dir)
    assert backup.exists()
    with session_scope(cia_home.database_path) as s:
        s.execute(Project.__table__.delete())
    restore_database(backup, cia_home.database_path)
    init_db(cia_home.database_path)
    with session_scope(cia_home.database_path) as s:
        assert s.execute(select(func.count(Project.id)).where(Project.run_id == rid)).scalar_one() == 1
    bogus = tmp_path / "bogus.db"
    bogus.write_bytes(b"not a database")
    with pytest.raises(Exception):
        restore_database(bogus, cia_home.database_path)


def test_transaction_rollback(cia_home):
    with pytest.raises(RuntimeError):
        with session_scope(cia_home.database_path) as s:
            s.add(AnalysisRun(id="RUN-X", source_path="x", source_kind="zip", workspace_path="w", extraction_path="e"))
            s.flush()
            raise RuntimeError("boom")
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, "RUN-X") is None


def test_delete_run_cascades(cia_home, run_pipeline_for, make_zip):
    from cia.services.runs import delete_run

    rid = run_pipeline_for(make_zip({"a/package.json": "{}"}), phases=["validation", "extraction", "inventory", "discovery"])
    ws = Path(cia_home.workspace_dir) / rid
    assert ws.exists()
    delete_run(cia_home, rid)
    with session_scope(cia_home.database_path) as s:
        assert s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == rid)).scalar_one() == 0
        assert s.execute(select(func.count(Project.id)).where(Project.run_id == rid)).scalar_one() == 0
    assert not ws.exists()


# The foreign-key columns a run delete cascades through. Without an index on each, SQLite full-scans the
# referenced table for every cascaded row, so deleting a run from a large database takes minutes and holds
# the write lock (the dashboard delete "hangs" and other work fails with "database is locked").
_FK_INDEXES = {
    "ix_files_archive_id", "ix_files_project_id", "ix_components_file_id",
    "ix_projects_parent_id", "ix_archives_parent_archive_id",
}


def test_cascade_fk_columns_are_indexed(cia_home):
    from sqlalchemy import inspect

    from cia.database.session import get_engine

    insp = inspect(get_engine(cia_home.database_path))
    present = set()
    for table in ("files", "components", "projects", "archives"):
        present |= {i["name"] for i in insp.get_indexes(table)}
    assert _FK_INDEXES <= present, f"missing FK indexes: {_FK_INDEXES - present}"


def test_init_db_adds_missing_fk_indexes_on_existing_database(tmp_path):
    """Upgrade path: a database created by an older version lacks the new FK indexes; init_db must add them
    (create_all only builds a table's indexes when it first creates the table)."""
    import sqlite3

    from sqlalchemy import inspect

    from cia.database.session import dispose_engine, get_engine, init_db

    dbp = tmp_path / "old.db"
    init_db(dbp)
    dispose_engine(dbp)
    con = sqlite3.connect(str(dbp))  # simulate the older schema: drop the indexes
    for name in _FK_INDEXES:
        con.execute(f"DROP INDEX IF EXISTS {name}")
    con.commit()
    con.close()

    init_db(dbp)  # the migration must re-create them
    insp = inspect(get_engine(dbp))
    present = set()
    for table in ("files", "components", "projects", "archives"):
        present |= {i["name"] for i in insp.get_indexes(table)}
    dispose_engine(dbp)
    assert _FK_INDEXES <= present, f"init_db did not add: {_FK_INDEXES - present}"


# ---------------------------------------------------------------- cancel / resume
def test_cancel_and_resume_extraction(cia_home, tmp_path, monkeypatch):
    from cia.archive import phase as archive_phase
    from cia.services.pipeline import run_pipeline
    from cia.services.runs import create_run, prepare_resume

    src = tmp_path / "many.zip"
    with zipfile.ZipFile(src, "w") as zf:
        for i in range(300):
            zf.writestr(f"p/f{i:03d}.txt", f"file {i}\n" * 20)
    rid = create_run(cia_home, src)
    token = CancelToken()
    real = archive_phase._extract_one
    calls = {"n": 0}

    def counting(*a, **k):
        calls["n"] += 1
        if calls["n"] == 120:
            token.cancel("test cancel")
        return real(*a, **k)

    monkeypatch.setattr(archive_phase, "_extract_one", counting)
    status = run_pipeline(cia_home, rid, cancel=token, only_phases=["validation", "extraction", "inventory"])
    assert status == "cancelled"
    with session_scope(cia_home.database_path) as s:
        done = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == rid, FileRecord.extraction_status == "extracted")).scalar_one()
        ph = {p.phase: p.status for p in s.execute(select(PhaseStatus).where(PhaseStatus.run_id == rid)).scalars()}
    assert 0 < done < 300
    assert ph["validation"] == "completed" and ph["extraction"] == "cancelled"
    monkeypatch.setattr(archive_phase, "_extract_one", real)
    prepare_resume(cia_home, rid)
    calls["n"] = 0
    status = run_pipeline(cia_home, rid, only_phases=["validation", "extraction", "inventory"])
    with session_scope(cia_home.database_path) as s:
        done = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == rid, FileRecord.extraction_status == "extracted")).scalar_one()
        total = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == rid)).scalar_one()
    assert done == 300 and total == 300  # no duplicates created by the resume
    root = Path(cia_home.workspace_dir) / rid / "extracted"
    assert not list(root.rglob("*.cia-part"))


def test_stale_run_reconciled_as_interrupted(cia_home, make_zip):
    from cia.services.runs import create_run, reconcile_stale_runs

    rid = create_run(cia_home, make_zip({"a.txt": "x"}))
    with session_scope(cia_home.database_path) as s:
        run = s.get(AnalysisRun, rid)
        run.status = "running"
        run.worker_pid = 999_999_9
    assert rid in reconcile_stale_runs(cia_home)
    with session_scope(cia_home.database_path) as s:
        assert s.get(AnalysisRun, rid).status == "interrupted"


def test_cli_smoke(cia_home, make_zip, monkeypatch):
    from typer.testing import CliRunner

    from cia.cli import app

    runner = CliRunner()
    assert runner.invoke(app, ["version"]).exit_code == 0
    assert runner.invoke(app, ["init"]).exit_code == 0
    z = make_zip({"a/b.py": "x = 1\n"})
    res = runner.invoke(app, ["validate", str(z)])
    assert res.exit_code == 0 and '"status": "valid"' in res.output
    res = runner.invoke(app, ["db", "check"])
    assert res.exit_code == 0 and '"ok": true' in res.output
    res = runner.invoke(app, ["runs"])
    assert res.exit_code == 0


def test_cli_findings_sarif_output_and_gate(cia_home, make_zip, tmp_path):
    # The GitHub Action flow: analyse -> SARIF to a file -> severity gate (docs/GITHUB_ACTION.md).
    import json

    from typer.testing import CliRunner

    from cia.cli import app

    runner = CliRunner()
    z = make_zip({"app/vuln.py": "import os\ndef h(req):\n    os.system('ping ' + req.args['t'])\n"})
    assert runner.invoke(app, ["analyze", str(z)]).exit_code == 0

    out = tmp_path / "cia.sarif"
    res = runner.invoke(app, ["findings", "--format", "sarif", "--output", str(out)])
    assert res.exit_code == 0
    assert out.is_file(), "--output must write the SARIF file"
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["runs"][0]["results"], "expected at least one finding for the vulnerable sample"
    # stdout stays clean (the 'Wrote ...' status goes to stderr), so the file is the only machine output
    assert not res.stdout.strip().startswith("{")

    # the severity gate: a medium command-injection finding fails --fail-on low but not --fail-on critical
    assert runner.invoke(app, ["findings", "--fail-on", "low"]).exit_code == 1
    assert runner.invoke(app, ["findings", "--fail-on", "critical"]).exit_code == 0


def test_capability_report_is_honest_about_missing_tools(cia_home):
    from cia.services.toolcheck import TOOL_CAPABILITIES, capability_report, live_sca_available

    rep = capability_report(cia_home)
    assert {r["tool"] for r in rep} == {t[0] for t in TOOL_CAPABILITIES}
    for r in rep:
        # every entry explains what it adds and what CIA does without it — no silent gaps
        assert r["adds"] and r["without"]
        assert isinstance(r["installed"], bool)
    # live SCA availability is a pure function of whether osv-scanner / trivy are installed
    assert live_sca_available(rep) == any(r["installed"] for r in rep if r["tool"] in ("osv-scanner", "trivy"))


def test_cli_capabilities_command(cia_home):
    from typer.testing import CliRunner

    from cia.cli import app

    res = CliRunner().invoke(app, ["capabilities"])
    assert res.exit_code == 0
    assert "Optional scanners:" in res.output
    assert "osv-scanner" in res.output and "semgrep" in res.output
    assert "always runs" in res.output  # the honest "core scan always runs" line


def test_safe_print_survives_cp1252_stream(monkeypatch):
    """Progress/event output must never crash on a cp1252 stream (Windows) with non-Latin text."""
    import io
    import sys

    from cia.services.context import _safe_print

    buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict", write_through=True)
    monkeypatch.setattr(sys, "stdout", buf)
    _safe_print("  [architecture] P0296 مشروع-التقارير ١٢٣ \u2502\u2500 box")  # must not raise
    buf.flush()
    buf.seek(0)
    assert buf.buffer.getvalue()  # something was written (lossy is fine)
