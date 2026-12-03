"""End-to-end: the complete pipeline (all phases incl. reports) on the synthetic sample archives."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import func, select

from cia.database.models import (
    AnalysisRun,
    DuplicateCandidate,
    FileRecord,
    PhaseStatus,
    Project,
    Report,
    SecurityFinding,
)
from cia.database.models_d365 import D365Diagnostic, D365Element
from cia.database.session import session_scope
from cia.services.sample import build_edge_case_archive, build_sample_archive, portfolio_files


def test_full_pipeline_on_sample_portfolio(cia_home, run_pipeline_for, tmp_path):
    archive = build_sample_archive(tmp_path / "sample_portfolio.zip")
    run_id = run_pipeline_for(archive)
    with session_scope(cia_home.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        assert run.status == "completed", run.error
        phases = {p.phase: p.status for p in s.execute(select(PhaseStatus).where(PhaseStatus.run_id == run_id)).scalars()}
        assert all(v == "completed" for v in phases.values()), phases
        cov = json.loads(run.coverage_json)
        n_entries = len(zipfile.ZipFile(archive).infolist())
        assert cov["files_discovered"] >= n_entries  # + nested archive contents
        assert cov["inventory_coverage_pct"] == 100.0
        projects = {p.name: p for p in s.execute(select(Project).where(Project.run_id == run_id)).scalars()}
        for name in ("inventory-api", "inventory-api-v2", "web-portal", "admin-dashboard", "legacy-crm", "Billing.Api"):
            assert name in projects, name
        assert any(p.kind == "d365fo_package" for p in projects.values())
        rules = {r for (r,) in s.execute(select(SecurityFinding.rule_id).where(SecurityFinding.run_id == run_id)).all()}
        assert any("LOG4J" in r.upper() or "44228" in r for r in rules), rules
        assert any("SECRET" in r for r in rules)
        dup_kinds = {k for (k,) in s.execute(select(DuplicateCandidate.kind).where(DuplicateCandidate.run_id == run_id)).all()}
        assert {"similar_project", "shared_component", "exact_file_group"} <= dup_kinds
        assert s.execute(select(func.count(D365Element.id)).where(D365Element.run_id == run_id)).scalar_one() > 10
        assert s.execute(select(func.count(D365Diagnostic.id)).where(D365Diagnostic.run_id == run_id)).scalar_one() > 0
        reports = {r.kind: r for r in s.execute(select(Report).where(Report.run_id == run_id)).scalars()}
    for kind in ("pdf", "docx", "xlsx", "html", "json"):
        assert kind in reports and reports[kind].status == "ok", kind
        assert Path(reports[kind].path).stat().st_size > 1000
    assert Path(reports["pdf"].path).read_bytes().startswith(b"%PDF")
    wb = load_workbook(reports["xlsx"].path, read_only=True)
    for sheet in ("Projects", "Files", "Security Findings", "Coverage Statistics", "Excluded Files", "Failed Analysis"):
        assert sheet in wb.sheetnames
    export = json.loads(Path(reports["json"].path).read_text(encoding="utf-8"))
    blob = json.dumps(export)
    # synthetic secrets planted in the sample must never appear in a report
    for name, content in portfolio_files().items():
        if name.endswith(("db.py", "appsettings.json")):
            text = content if isinstance(content, str) else content.decode()
            for token in ("Demo-Only-Pa55word!", "Billing-Demo-2024"):
                if token in text:
                    assert token not in blob
                    assert token not in Path(reports["html"].path).read_text(encoding="utf-8")
    d365_files = [p.name for p in Path(reports["pdf"].path).parent.rglob("CIA_D365_*")]
    assert any(n.endswith(".docx") for n in d365_files) and any(n.endswith(".xlsx") for n in d365_files), d365_files


def test_edge_case_archive_reports_incomplete(cia_home, run_pipeline_for, tmp_path):
    archive = build_edge_case_archive(tmp_path / "edge.zip")
    run_id = run_pipeline_for(archive, skip=["reporting"])
    with session_scope(cia_home.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        cov = json.loads(run.coverage_json)
        files = s.execute(select(FileRecord).where(FileRecord.run_id == run_id)).scalars().all()
    assert run.status == "completed"
    assert cov["complete"] is False and cov["banner"].startswith("INCOMPLETE")
    unmet = {c["condition"] for c in cov["conditions"] if not c["satisfied"]}
    assert {"no encrypted entries left unread", "no entries blocked by safety rules"} <= unmet
    statuses = {f.archive_path: (f.extraction_status, f.extraction_reason) for f in files}
    assert statuses["../escape.txt"][0] == "blocked"
    assert statuses["edge/big/zeros.bin"][0] == "blocked" and "compression ratio" in statuses["edge/big/zeros.bin"][1]
    assert statuses["edge/secret-notes.txt"][0] == "encrypted"
    assert any(f.extraction_status == "duplicate_path" for f in files)
    assert any("~cia-case" in f.rel_path for f in files)
    assert any(f.rel_path == "edge/_CON.txt" for f in files)
    # nothing silently skipped: every entry has a record and every non-extracted one a reason
    assert len(files) == len(zipfile.ZipFile(archive).infolist())
    for f in files:
        if f.extraction_status != "extracted":
            assert f.extraction_reason


def test_incremental_rerun_uses_cache(cia_home, run_pipeline_for, tmp_path):
    archive = build_sample_archive(tmp_path / "s.zip", include_d365=False)
    first = run_pipeline_for(archive, phases=["validation", "extraction", "inventory", "discovery", "static_analysis"])
    second = run_pipeline_for(archive, phases=["validation", "extraction", "inventory", "discovery", "static_analysis"])
    with session_scope(cia_home.database_path) as s:
        msg = s.execute(select(PhaseStatus.message).where(PhaseStatus.run_id == second, PhaseStatus.phase == "static_analysis")).scalar_one()
        a = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == first, FileRecord.analysis_status == "analyzed")).scalar_one()
        b = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == second, FileRecord.analysis_status == "analyzed")).scalar_one()
    assert a == b and a > 0
    hits = int(msg.split("(")[1].split()[0])
    assert hits >= a  # every file of the second run came from the content-addressed cache


def test_background_worker_process_end_to_end(cia_home, make_zip, monkeypatch, tmp_path):
    """The dashboard's real launch path: a detached `python -m cia worker` process, started from another directory."""
    import time

    from cia.services.runs import create_run, launch_worker

    (cia_home.home_path / "config").mkdir(exist_ok=True)
    (cia_home.home_path / "config" / "cia.yaml").write_text("tools:\n  enabled: false\nanalysis:\n  workers: 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    archive = make_zip({"svc/package.json": '{"name": "svc"}', "svc/index.js": "const a = 1;\nmodule.exports = a;\n"})
    run_id = create_run(cia_home, archive)
    pid = launch_worker(cia_home, run_id)
    assert pid > 0
    deadline = time.time() + 240
    status = None
    while time.time() < deadline:
        with session_scope(cia_home.database_path) as s:
            status = s.get(AnalysisRun, run_id).status
        if status in ("completed", "failed", "cancelled", "interrupted"):
            break
        time.sleep(1)
    log = (cia_home.logs_dir / f"worker-{run_id}.log").read_text(encoding="utf-8", errors="replace")
    assert status == "completed", log[-2000:]
    with session_scope(cia_home.database_path) as s:
        assert s.execute(select(func.count(Report.id)).where(Report.run_id == run_id, Report.status == "ok")).scalar_one() >= 5
