"""Reporting layer tests (synthetic data only).

The run is built by executing the real archive phases (validation -> discovery) on a small synthetic ZIP and
then inserting representative analysis rows directly, so these tests do not depend on analyzers that may
not be installed.
"""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from pathlib import Path

import pytest
from docx import Document
from openpyxl import load_workbook
from sqlalchemy import select, update

from cia.core.constants import AnalysisStatus, Basis, Eligibility, PhaseState, Verification
from cia.core.coverage import COMPLETE_BANNER, INCOMPLETE_BANNER, compute_coverage
from cia.database.models import (
    AIAnalysis,
    Component,
    Dependency,
    DuplicateCandidate,
    FileRecord,
    Insight,
    PhaseStatus,
    Project,
    ProjectSimilarity,
    QualityFinding,
    Recommendation,
    Report,
    SecurityFinding,
    Symbol,
    ToolRun,
)
from cia.database.session import session_scope
from cia.services.pipeline import run_pipeline
from cia.services.runs import create_run

# Built at runtime so the repository never contains a secret-looking literal.
PLANTED_SECRET = "Pl4nted" + "Zx" + "Secret" + "Value" + "9137"
XSS_NAME = "<script>alert(1)</script>"

D365_SECTION = {
    "title": "Microsoft Dynamics 365 Finance & Operations",
    "summary": ["Synthetic D365 summary paragraph."],
    "kpis": [{"label": "Models", "value": 2}, {"label": "Elements", "value": 17}],
    "tables": [
        {"title": "Models", "columns": ["Package", "Model", "Publisher"], "rows": [["ContosoPkg", "ContosoModel", "Contoso"]], "note": None},
        {"title": "Security: role to duty", "columns": ["Role", "Duty"], "rows": [["ContosoRole", "ContosoDuty"]], "note": "synthetic"},
    ],
    "limitations": ["Microsoft compiler not available in tests."],
}


def _zip_files() -> dict[str, str]:
    return {
        "portfolio/webapp/package.json": json.dumps({"name": "webapp", "version": "1.2.0", "description": "Synthetic web application"}),
        "portfolio/webapp/src/index.js": "const express = require('express');\nconst app = express();\napp.get('/api/items', (q, r) => r.send([]));\n",
        "portfolio/webapp/src/db.js": "module.exports = { query: () => 1 };\n",
        "portfolio/service/pyproject.toml": '[project]\nname = "service"\nversion = "0.3.0"\n',
        "portfolio/service/README.md": "# Service\n\nA synthetic service used for CIA reporting tests.\n",
        "portfolio/service/service/app.py": "def handler(x):\n    if x:\n        return 1\n    return 0\n",
        "portfolio/service/service/settings.py": f'PASSWORD = "{PLANTED_SECRET}"\n',
        "portfolio/service/service/util.py": "def helper():\n    return 42\n",
        "portfolio/service2/pyproject.toml": '[project]\nname = "service2"\nversion = "0.4.0"\n',
        "portfolio/service2/service/util.py": "def helper():\n    return 42\n",
        "portfolio/assets/logo.png": "\x89PNG\r\n\x1a\nbinary",
    }


def build_populated_run(settings, tmp_path: Path, complete: bool = False, name: str = "portfolio.zip", variant: int = 0) -> str:
    files = _zip_files()
    if variant:
        files["portfolio/webapp/src/extra.js"] = "module.exports = 2;\n"
    if not complete:
        files["portfolio/../escape.txt"] = "x"  # blocked entry -> INCOMPLETE
    zpath = tmp_path / "inputs" / name
    zpath.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, d in files.items():
            zf.writestr(n, d)
    run_id = create_run(settings, zpath)
    run_pipeline(settings, run_id, only_phases=["validation", "extraction", "inventory", "discovery"])
    with session_scope(settings.database_path) as s:
        projects = {p.name: p for p in s.execute(select(Project).where(Project.run_id == run_id)).scalars()}
        files_by_path = {f.rel_path: f for f in s.execute(select(FileRecord).where(FileRecord.run_id == run_id)).scalars()}
        web, svc, svc2 = projects["webapp"], projects["service"], projects["service2"]
        svc.name = svc.name  # unchanged
        web.name = "webapp " + XSS_NAME
        web.frameworks_json = json.dumps(["Express"])
        web.architecture_json = json.dumps({
            "style": "layered (hypothesis)",
            "diagrams": {"component_diagram": {"mermaid": "graph TD\n  A[index.js] --> B[db.js]\n  A -.-> C[(Database)]",
                                               "legend": "solid = observed, dashed = inferred"}},
        })
        svc.quality_json = json.dumps({"quality_index": 71.5, "basis": "heuristic", "tests": {"test_files": 0}})
        svc.risk_json = json.dumps({"security_risk_index": 42.0, "basis": "heuristic"})
        settings_file = files_by_path["portfolio/service/service/settings.py"]
        app_file = files_by_path["portfolio/service/service/app.py"]
        js_file = files_by_path["portfolio/webapp/src/index.js"]
        # Analysis statuses
        for f in files_by_path.values():
            if f.analysis_eligibility == Eligibility.ELIGIBLE:
                f.analysis_status = AnalysisStatus.ANALYZED
                f.analysis_method = "parser" if f.language == "Python" else "pattern"
                f.code_lines = f.line_count
        if not complete:
            files_by_path["portfolio/webapp/src/db.js"].analysis_status = AnalysisStatus.PARTIAL
            files_by_path["portfolio/webapp/src/db.js"].error = "fallback analyzer used"
        s.add(Symbol(run_id=run_id, project_id=svc.id, file_id=app_file.id, kind="function", name="handler", qualified_name="service.app.handler",
                     line_start=1, line_end=4, language="Python", complexity=2, length=4, nesting=1, params=1, method="parser"))
        s.add(Component(run_id=run_id, project_id=web.id, file_id=js_file.id, kind="endpoint", name="GET /api/items", detail="express", line=3,
                        language="JavaScript", method="pattern", confidence="high"))
        s.add(Component(run_id=run_id, project_id=web.id, file_id=js_file.id, kind="db_access", name="sql", line=2, method="pattern"))
        s.add(SecurityFinding(
            run_id=run_id, project_id=svc.id, file_id=settings_file.id, path=settings_file.rel_path, line=1, rule_id="CIA-SECRET-PASSWORD",
            category="hardcoded_secret", finding_class="secret", severity="critical", confidence="high", verification_status=Verification.POTENTIAL,
            title="Hard-coded password", description="A password literal is assigned in source code.",
            evidence='PASSWORD = "[REDACTED value, 22 chars]"', remediation="Move the secret to a secret store and rotate it.",
            scanner="cia", fingerprint="fp-secret-1", secret_fingerprint="abc123def456",
            metadata_json=json.dumps({"raw_for_test_only": PLANTED_SECRET}),
        ))
        s.add(SecurityFinding(
            run_id=run_id, project_id=web.id, file_id=js_file.id, path=js_file.rel_path, line=3, rule_id="CIA-HTTP-NOAUTH",
            category="authorization", finding_class="weakness", severity="low", confidence="low", verification_status=Verification.HEURISTIC,
            title="Endpoint without visible authorization </script><b>x</b>", evidence="app.get('/api/items', ...)", scanner="cia", fingerprint="fp-low-1",
        ))
        s.add(QualityFinding(run_id=run_id, project_id=svc.id, file_id=app_file.id, path=app_file.rel_path, line=1, rule_id="CIA-Q-COMPLEXITY",
                             category="complexity", severity="low", message="=cmd|' /C calc'!A0 complexity note", symbol="handler", metric_name="complexity",
                             metric_value=2, threshold=15, basis="measured", tool="cia", fingerprint="q-1"))
        s.add(Dependency(run_id=run_id, project_id=web.id, ecosystem="npm", name="express", version_spec="^4.18.0", resolved_version=None,
                         is_direct=True, is_pinned=False, manifest_path="portfolio/webapp/package.json", line=1, purl="pkg:npm/express"))
        s.add(Dependency(run_id=run_id, project_id=svc.id, ecosystem="pypi", name="requests", version_spec="==2.31.0", resolved_version="2.31.0",
                         is_direct=True, is_pinned=True, manifest_path="portfolio/service/pyproject.toml", line=3, license="Apache-2.0", license_source="test"))
        s.add(Insight(run_id=run_id, project_id=svc.id, category="architecture_style", statement="Single-module service.", basis=Basis.STATIC,
                      confidence="medium", evidence_json=json.dumps([{"path": app_file.rel_path, "line": 1}])))
        s.add(Insight(run_id=run_id, project_id=None, category="portfolio", statement="Two Python services share an identical util module.",
                      basis=Basis.HYPOTHESIS, confidence="low", evidence_json=json.dumps([{"path": "portfolio/service/service/util.py", "line": 1}])))
        s.add(Recommendation(run_id=run_id, project_id=svc.id, priority=1, category="security", title="Rotate the hard-coded password",
                             rationale="A critical secret finding exists.", evidence_json=json.dumps([{"path": settings_file.rel_path, "line": 1}])))
        s.add(Recommendation(run_id=run_id, project_id=None, priority=2, category="consolidation", title="Consolidate service and service2",
                             rationale="High content overlap."))
        s.add(ProjectSimilarity(run_id=run_id, project_a_id=svc.id, project_b_id=svc2.id, content_jaccard=0.5, containment_a_in_b=0.3,
                                containment_b_in_a=1.0, structure_jaccard=0.4, dependency_jaccard=0.0, combined=0.45,
                                classification="shared_code", confidence="medium", evidence_json=json.dumps({"shared_files": 1})))
        s.add(DuplicateCandidate(run_id=run_id, kind="shared_component", left_ref="portfolio/service/service", right_ref="portfolio/service2/service",
                                 left_project_id=svc.id, right_project_id=svc2.id, similarity=0.5, method="tree-hash", classification="shared folder"))
        s.add(ToolRun(run_id=run_id, tool="ruff", version="ruff 0.9.0", status="ok", duration_seconds=1.2, findings_count=0))
        s.add(ToolRun(run_id=run_id, tool="gitleaks", status="missing", error="not installed"))
        s.add(AIAnalysis(run_id=run_id, project_id=svc.id, provider="none", status="packet_ready", packet_path="x.json"))
        if complete:
            s.execute(update(PhaseStatus).where(PhaseStatus.run_id == run_id).values(status=PhaseState.COMPLETED))
    return run_id


def _pdf_text(path: Path) -> bytes:
    data = path.read_bytes()
    out = [data]
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            out.append(zlib.decompress(m.group(1)))
        except zlib.error:
            pass
    return b"\n".join(out)


def _all_output_text(paths: list[Path]) -> str:
    chunks = []
    for p in paths:
        if p.suffix == ".docx":
            d = Document(str(p))
            chunks.append("\n".join(par.text for par in d.paragraphs))
            for t in d.tables:
                for row in t.rows:
                    chunks.append(" ".join(c.text for c in row.cells))
        elif p.suffix == ".xlsx":
            wb = load_workbook(str(p), read_only=True)
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    chunks.append(" ".join("" if v is None else str(v) for v in row))
        elif p.suffix == ".pdf":
            chunks.append(_pdf_text(p).decode("latin-1", "replace"))
        else:
            chunks.append(p.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


@pytest.fixture
def d365_section(monkeypatch):
    import cia.reporting.context as ctxmod

    monkeypatch.setattr(ctxmod, "load_d365_section", lambda session, run_id: json.loads(json.dumps(D365_SECTION)))
    return D365_SECTION


def test_generate_all_formats_incomplete(cia_home, tmp_path, d365_section):
    from cia.reporting.generate import generate_reports

    run_id = build_populated_run(cia_home, tmp_path, complete=False)
    outputs = generate_reports(cia_home, run_id, formats=["pdf", "docx", "xlsx", "html", "json"])
    kinds = {k for k, _ in outputs}
    assert {"pdf", "docx", "xlsx", "html", "json"} <= kinds
    paths = {k: p for k, p in outputs}
    for p in paths.values():
        assert p.exists() and p.stat().st_size > 0
    with session_scope(cia_home.database_path) as s:
        cov = compute_coverage(s, run_id)
        reps = s.execute(select(Report).where(Report.run_id == run_id)).scalars().all()
        assert {r.kind for r in reps if r.status == "ok"} >= {"pdf", "docx", "xlsx", "html", "json"}
        assert all(r.sha256 and r.size_bytes for r in reps if r.status == "ok")
        assert not any(r.coverage_complete for r in reps)
    assert cov["complete"] is False and cov["banner"] == INCOMPLETE_BANNER

    # PDF: valid file, metadata + text carry the run id and banner
    pdf = paths["pdf"].read_bytes()
    assert pdf.startswith(b"%PDF")
    assert run_id.encode() in pdf  # document info dictionary (uncompressed)
    from cia.reporting.context import build_context
    from cia.reporting.pdf import write_executive_pdf

    with session_scope(cia_home.database_path) as s:
        ctx = build_context(s, run_id, cia_home)
    plain = write_executive_pdf(ctx, tmp_path / "plain.pdf", font_mode="standard", compress=False)
    txt = _pdf_text(plain)
    assert run_id.encode() in txt
    assert b"INCOMPLETE" in txt
    assert b"FULL COVERAGE NOT ACHIEVED" in txt
    assert b"Executive summary" in txt and b"Recommended priorities" in txt
    assert b"Microsoft Dynamics 365" in txt  # D365 summary section rendered

    # DOCX: headings for the 16 per-project sections, banner, evidence path:line
    doc = Document(str(paths["docx"]))
    heads = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    from cia.reporting.docx_report import PROJECT_SECTIONS

    for sec in PROJECT_SECTIONS:
        assert sec in heads, sec
    body = _all_output_text([paths["docx"]])
    assert INCOMPLETE_BANNER in body
    assert run_id in body
    assert "portfolio/service/service/settings.py:1" in body
    assert "Evidence insufficient" in body  # project without description
    assert "A synthetic service used for CIA reporting tests." in body  # quoted README, with its source
    assert "portfolio/service/README.md:3-3" in body
    assert "[Hypothesis (inferred)" in body and "[Recommendation" in body
    assert "graph TD" in body  # Mermaid diagram source
    assert "Microsoft Dynamics 365 Finance & Operations" in body

    # XLSX: all required sheets, frozen header, auto-filter, formula injection neutralised
    wb = load_workbook(str(paths["xlsx"]))
    required = ["Executive Summary", "Projects", "Files", "Languages", "Dependencies", "Security Findings", "Quality Findings",
                "Duplicate Files", "Similar Projects", "Architecture Components", "Excluded Files", "Failed Analysis", "Coverage Statistics"]
    for name in required:
        assert name in wb.sheetnames, name
        ws = wb[name]
        assert ws.freeze_panes == "A2"
        assert ws.auto_filter.ref and ws.auto_filter.ref.startswith("A1:")
    assert wb.sheetnames[0] == "Executive Summary"
    assert any(n.startswith("D365 ") for n in wb.sheetnames)
    q = wb["Quality Findings"]
    msgs = [r[7] for r in q.iter_rows(min_row=2, values_only=True)]
    assert any(isinstance(m, str) and m.startswith("'=cmd") for m in msgs)
    sec_rows = list(wb["Security Findings"].iter_rows(min_row=2, values_only=True))
    assert any(r[4] == "portfolio/service/service/settings.py:1" for r in sec_rows)
    files_rows = list(wb["Files"].iter_rows(min_row=2, values_only=True))
    assert len(files_rows) == cov["files_discovered"]
    cov_ws = {r[0]: r[1] for r in wb["Coverage Statistics"].iter_rows(min_row=2, values_only=True)}
    assert cov_ws["Files inventoried"] == cov["files_inventoried"]
    assert cov_ws["Eligible files"] == cov["eligible_files"]
    excluded = list(wb["Excluded Files"].iter_rows(min_row=2, values_only=True))
    assert any("escape.txt" in (r[2] or "") for r in excluded)  # blocked entry visible with reason
    failed = list(wb["Failed Analysis"].iter_rows(min_row=2, values_only=True))
    assert any("db.js" in (r[2] or "") for r in failed)

    # HTML: self-contained, banner, run id, escaped data
    html = paths["html"].read_text(encoding="utf-8")
    assert run_id in html and INCOMPLETE_BANNER in html
    assert XSS_NAME not in html
    assert "</script><b>x</b>" not in html
    assert "http://" not in html.split("<script type=\"application/json\"")[0].replace("http://www.w3.org", "")
    assert "cdn" not in html.lower()
    m = re.search(r'<script type="application/json" id="cia-data">(.*?)</script>', html, re.S)
    data = json.loads(m.group(1))
    assert data["coverage"]["files_discovered"] == cov["files_discovered"]
    assert any(p["name"] == "webapp " + XSS_NAME for p in data["projects"])  # data intact, just escaped
    assert data["d365"]["title"].startswith("Microsoft Dynamics 365")

    # JSON export: parses; separate inventory and content coverage metrics
    exp = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert exp["analysis_id"] == run_id
    assert exp["coverage"]["inventory_coverage_pct"] == cov["inventory_coverage_pct"]
    assert exp["coverage"]["content_analysis_coverage_pct"] == cov["content_analysis_coverage_pct"]
    assert exp["coverage"]["inventory_coverage_pct"] != exp["coverage"]["content_analysis_coverage_pct"]
    assert exp["coverage_status"]["complete"] is False
    assert len(exp["files"]) == cov["files_discovered"]
    assert any(f["evidence_ref"] == "portfolio/service/service/settings.py:1" for f in exp["security_findings"])
    assert exp["limitations"] and exp["tool_versions"]
    assert exp["d365"]["kpis"][0]["label"] == "Models"

    # The raw secret (present in the source file and in a non-evidence DB column) never reaches a report.
    text = _all_output_text(list(paths.values()) + [plain])
    assert PLANTED_SECRET not in text


def test_pdf_shapes_arabic_rtl():
    """Arabic in the PDF is reshaped into connected forms and reordered to visual order; Latin is untouched."""
    from cia.reporting import pdf as P

    if not P._RTL_OK:
        pytest.skip("arabic-reshaper / python-bidi not installed")
    assert P._shape_rtl("Odoo ERP 224") == "Odoo ERP 224"  # no RTL -> unchanged
    arabic = "\u0645\u0631\u062d\u0628\u0627"  # "مرحبا"
    shaped = P._shape_rtl(arabic)
    assert shaped != arabic  # reshaped + reordered
    assert any("\uFB50" <= c <= "\uFDFF" or "\uFE70" <= c <= "\uFEFF" for c in shaped)  # Arabic presentation forms
    assert "Odoo 224" in P._shape_rtl(arabic + " Odoo 224")  # the Latin/number run stays intact


def test_pdf_rtl_wraps_in_logical_order():
    """A wrapping Arabic cell must wrap in LOGICAL order (first words on the first line). Reordering the whole
    string to visual order before wrapping reverses the line order - the broken-Arabic-PDF bug."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    from cia.reporting import pdf as P

    if not P._RTL_OK:
        pytest.skip("arabic-reshaper / python-bidi not installed")
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",):
        try:
            pdfmetrics.registerFont(TTFont("AR_TEST", path))
            break
        except Exception:
            pytest.skip("no TTF font available to measure text width")
    words = ["وحدة", "الموردين", "إطار", "عام", "للحسابات"]
    s = "وحدة الموردين - إطار عام للحسابات"
    lines = P._rtl_wrap_lines(s, "AR_TEST", 7.6, 90.0)  # narrow -> forces >1 line
    assert len(lines) >= 2
    assert lines[0].startswith("وحدة")       # first logical word on the first line (not reversed)
    assert lines[-1].endswith("للحسابات")    # last logical word on the last line
    # every word appears exactly once, left-to-right reading order preserved across the wrap
    assert [w for ln in lines for w in ln.split() if w != "-"] == words


def test_complete_banner_when_conditions_met(cia_home, tmp_path):
    from cia.reporting.generate import generate_reports

    run_id = build_populated_run(cia_home, tmp_path, complete=True)
    with session_scope(cia_home.database_path) as s:
        cov = compute_coverage(s, run_id)
    assert cov["complete"] is True, [c for c in cov["conditions"] if not c["satisfied"]]
    outputs = dict((k, p) for k, p in generate_reports(cia_home, run_id, formats=["html", "json", "docx"]))
    assert COMPLETE_BANNER in outputs["html"].read_text(encoding="utf-8")
    assert INCOMPLETE_BANNER not in outputs["html"].read_text(encoding="utf-8")
    assert json.loads(outputs["json"].read_text(encoding="utf-8"))["coverage_status"]["complete"] is True
    assert COMPLETE_BANNER in _all_output_text([outputs["docx"]])
    with session_scope(cia_home.database_path) as s:
        assert all(r.coverage_complete for r in s.execute(select(Report).where(Report.run_id == run_id)).scalars())


def test_reports_for_sparse_run(cia_home, make_zip):
    """A run that stopped after discovery (no findings at all) still produces valid reports."""
    from cia.reporting.generate import generate_reports

    z = make_zip({"a/package.json": "{\"name\": \"a\"}", "a/x.js": "var a = 1;\n"})
    run_id = create_run(cia_home, z)
    run_pipeline(cia_home, run_id, only_phases=["validation", "extraction", "inventory", "discovery"])
    outputs = generate_reports(cia_home, run_id, formats=["pdf", "docx", "xlsx", "html", "json"])
    assert len({k for k, _ in outputs}) == 5
    text = _all_output_text([p for _, p in outputs if p.suffix != ".pdf"])
    assert INCOMPLETE_BANNER in text


def test_one_format_failure_does_not_stop_others(cia_home, tmp_path, monkeypatch):
    import cia.reporting.pdf as pdfmod
    from cia.reporting.generate import generate_reports

    run_id = build_populated_run(cia_home, tmp_path)

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(pdfmod, "write_executive_pdf", boom)
    outputs = generate_reports(cia_home, run_id, formats=["pdf", "json"])
    assert [k for k, _ in outputs] == ["json"]
    with session_scope(cia_home.database_path) as s:
        failed = s.execute(select(Report).where(Report.run_id == run_id, Report.status == "failed")).scalars().all()
        assert [r.kind for r in failed] == ["pdf"] and "synthetic failure" in failed[0].error
        from cia.database.models import RunEvent

        assert s.execute(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.code == "report_failed")).scalars().first() is not None


def test_xlsx_cap_writes_full_csv(cia_home, tmp_path):
    from cia.reporting.context import build_context
    from cia.reporting.xlsx import write_findings_xlsx

    run_id = build_populated_run(cia_home, tmp_path)
    with session_scope(cia_home.database_path) as s:
        ctx = build_context(s, run_id, cia_home)
        xpath, csv_path = write_findings_xlsx(ctx, s, tmp_path / "out" / "w.xlsx", max_rows=3)
    assert csv_path is not None and csv_path.exists()
    lines = csv_path.read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(lines) - 1 == ctx.coverage["files_discovered"]
    wb = load_workbook(str(xpath))
    assert len(list(wb["Files"].iter_rows(min_row=2, max_row=4, values_only=True))) == 3
    summary = " ".join(str(r[1]) for r in wb["Executive Summary"].iter_rows(min_row=2, values_only=True))
    assert "capped" in summary and csv_path.name in summary


def test_limitations_include_run_specific(cia_home, tmp_path):
    from cia.reporting.limitations import collect_limitations

    run_id = build_populated_run(cia_home, tmp_path)
    with session_scope(cia_home.database_path) as s:
        lims = collect_limitations(s, run_id)
    joined = " ".join(lims)
    assert "gitleaks" in joined  # missing tool
    assert "AI-assisted interpretation was not used" in joined
    assert "partially analysed" in joined
    assert "not measurable" in joined
    assert "static analysis only" in joined


def test_reporting_phase_runs_in_pipeline(cia_home, tmp_path):
    run_id = build_populated_run(cia_home, tmp_path)
    cia_home.reports.formats = ["json", "html"]
    run_pipeline(cia_home, run_id, only_phases=["reporting"])
    with session_scope(cia_home.database_path) as s:
        st = s.execute(select(PhaseStatus.status).where(PhaseStatus.run_id == run_id, PhaseStatus.phase == "reporting")).scalar_one()
        kinds = {r.kind for r in s.execute(select(Report).where(Report.run_id == run_id, Report.status == "ok")).scalars()}
    assert st == PhaseState.COMPLETED
    assert {"json", "html"} <= kinds


def test_xlsx_duplicate_groups_and_component_paths(cia_home, tmp_path):
    """Guard the bulk-query rewrites: duplicate-file members and component file paths resolve correctly."""
    from sqlalchemy import select

    from cia.core.constants import ExtractionStatus
    from cia.database.models import FileRecord
    from cia.reporting.context import build_context
    from cia.reporting.xlsx import write_findings_xlsx

    run_id = build_populated_run(cia_home, tmp_path)
    with session_scope(cia_home.database_path) as s:
        files = s.execute(select(FileRecord).where(FileRecord.run_id == run_id, FileRecord.size_bytes > 0).order_by(FileRecord.id)).scalars().all()
        a, b = files[0], files[1]
        a_rel, b_rel = a.rel_path, b.rel_path
        a.sha256 = b.sha256 = "d" * 64
        a.size_bytes = b.size_bytes = 321
        a.extraction_status = b.extraction_status = ExtractionStatus.EXTRACTED
    with session_scope(cia_home.database_path) as s:
        ctx = build_context(s, run_id, cia_home)
        xpath, _ = write_findings_xlsx(ctx, s, tmp_path / "out" / "dup.xlsx")
    wb = load_workbook(str(xpath))
    dup_paths = {r[5] for r in wb["Duplicate Files"].iter_rows(min_row=2, values_only=True) if r and r[1] == "d" * 64}
    assert {a_rel, b_rel} <= dup_paths  # both members of the identical-content group are listed
    comps = list(wb["Architecture Components"].iter_rows(min_row=2, values_only=True))
    assert any(r[2] == "GET /api/items" and r[4] for r in comps)  # component's File path column is resolved


def test_drawio_architecture_output(cia_home, tmp_path):
    """Per-run architecture .drawio is produced, is well-formed mxGraph, and has a Portfolio page."""
    import xml.etree.ElementTree as ET

    from cia.reporting.generate import generate_reports

    run_id = build_populated_run(cia_home, tmp_path)
    outs = generate_reports(cia_home, run_id, formats=["drawio"])
    dpaths = [p for k, p in outs if k == "drawio"]
    assert dpaths, "no drawio output produced"
    dp = dpaths[0]
    assert dp.suffix == ".drawio" and dp.exists()
    root = ET.fromstring(dp.read_text(encoding="utf-8"))  # well-formed mxfile
    assert root.tag == "mxfile"
    names = [d.get("name") for d in root.findall("diagram")]
    assert "Portfolio" in names and len(names) >= 1
    # the webapp project has an endpoint + db_access, so a level-1 DFD page is produced
    assert any((n or "").startswith("DFD:") for n in names)


def test_drawio_erd_and_dfd_builders(tmp_path):
    """ERD (tables + FK edges) and DFD (stores + external entities) are built from component data."""
    import xml.etree.ElementTree as ET

    from cia.reporting import drawio as D

    p = {"id": 1, "uid": "P1", "name": "shop", "primary_language": "Python", "kind": "app"}
    tables = [
        {"kind": "db_table", "name": "users", "metadata": {"columns": [{"name": "id", "type": "int", "pk": True}, {"name": "email", "type": "text"}]}},
        {"kind": "db_table", "name": "orders", "metadata": {"columns": [{"name": "id", "type": "int", "pk": True}, {"name": "user_id", "type": "int"}]}},
    ]
    rels = [{"kind": "db_relation", "name": "fk", "metadata": {"from_table": "orders", "to_table": "users", "columns": ["user_id"]}}]
    erd = D._erd_page(p, tables, rels)
    assert erd is not None and erd.name.startswith("ERD:")
    assert {n.title for n in erd.nodes} >= {"users", "orders"}
    assert erd.edges and erd.edges[0].label  # a foreign-key edge with a label

    flows = [
        {"kind": "endpoint", "name": "GET /x", "metadata": {}},
        {"kind": "integration", "name": "stripe", "metadata": {"host": "api.stripe.com"}},
        {"kind": "queue", "name": "q", "metadata": {"technology": "RabbitMQ"}},
    ]
    dfd = D._dfd_page(p, flows + tables)
    assert dfd is not None and dfd.name.startswith("DFD:")
    titles = {n.title for n in dfd.nodes}
    assert any(t.startswith("External: api.stripe.com") for t in titles)
    assert any(t.startswith("Queue: RabbitMQ") for t in titles)

    out = D.write_drawio([erd, dfd], tmp_path / "x.drawio")
    root = ET.fromstring(out.read_text(encoding="utf-8"))  # well-formed
    styles = [c.get("style", "") for d in root.findall("diagram")
              for c in d.find("mxGraphModel").find("root").findall("mxCell")]
    assert any("cylinder3" in s for s in styles)  # data stores render as cylinders
    # ERD foreign-key edge connects two table cells
    edges = [c for d in root.findall("diagram") for c in d.find("mxGraphModel").find("root").findall("mxCell") if c.get("edge") == "1"]
    assert edges and all(c.get("source") and c.get("target") for c in edges)


def test_erd_relation_matching_by_model_or_dotted_name():
    """A relation that names the model/class (Django) or a dotted Odoo _name must still connect to the table
    node even when the node is named after the SQL table - otherwise edges silently vanish."""
    from cia.reporting import drawio as D

    p = {"id": 1, "uid": "P1", "name": "shop"}
    # Node is named after the SQL table "customers"; the model/class is "Customer".
    tables = [
        {"kind": "db_table", "name": "orders", "metadata": {"model": "Order", "columns": []}},
        {"kind": "db_table", "name": "customers", "metadata": {"model": "Customer", "columns": []}},
    ]
    # Django FK records to_table as the model name "Customer" (not the table "customers").
    rels = [{"kind": "db_relation", "name": "fk", "metadata": {"from_table": "orders", "to_table": "Customer", "columns": ["customer_id"]}}]
    erd = D._erd_page(p, tables, rels)
    assert erd is not None and len(erd.edges) == 1  # matched by model name

    # Odoo dotted names: _name 'sale.order' relates to comodel 'res.partner'.
    odoo_tables = [
        {"kind": "db_table", "name": "sale.order", "metadata": {"model": "SaleOrder", "columns": ["partner_id"]}},
        {"kind": "db_table", "name": "res.partner", "metadata": {"model": "ResPartner", "columns": ["name"]}},
    ]
    odoo_rels = [{"kind": "db_relation", "name": "m2o", "metadata": {"from_table": "sale.order", "to_table": "res.partner", "columns": ["partner_id"]}}]
    erd2 = D._erd_page(p, odoo_tables, odoo_rels)
    assert erd2 is not None and len(erd2.edges) == 1
    # A relation to a table outside the project (e.g. a core model) is simply not drawn, never crashes.
    extra = odoo_rels + [{"kind": "db_relation", "name": "x", "metadata": {"from_table": "sale.order", "to_table": "ir.ui.view", "columns": ["view_id"]}}]
    assert len(D._erd_page(p, odoo_tables, extra).edges) == 1


def test_erd_entities_fit_content_and_use_crowfoot(tmp_path):
    """ERD tables render as proper entity tables (header + per-column child rows), are sized to their content
    (no giant near-empty boxes), and foreign keys use crow's-foot notation."""
    import xml.etree.ElementTree as ET

    from cia.reporting import drawio as D

    p = {"id": 1, "uid": "P1", "name": "shop"}
    tables = [
        {"kind": "db_table", "name": "users", "metadata": {"columns": [{"name": "id", "type": "int", "pk": True}, {"name": "email", "type": "text"}]}},
        {"kind": "db_table", "name": "orders", "metadata": {"columns": [{"name": "id", "type": "int", "pk": True}, {"name": "user_id", "type": "int"}]}},
        {"kind": "db_table", "name": "no_cols", "metadata": {"columns": []}},
    ]
    rels = [{"kind": "db_relation", "name": "fk", "metadata": {"from_table": "orders", "to_table": "users", "columns": ["user_id"]}}]
    erd = D._erd_page(p, tables, rels)
    # every ER node is small and sized to content, never the old fixed ~13in (832px) floor
    er_nodes = [n for n in erd.nodes if n.shape == "er"]
    assert len(er_nodes) == 3 and all(2.0 <= n.w <= 6.0 for n in er_nodes)
    # a table with no recoverable columns is labelled, not drawn empty
    assert any(n.rows == ["(columns not detected)"] for n in er_nodes)
    # the FK edge is crow's foot (many -> one)
    assert erd.edges and erd.edges[0].start == "ERmany" and erd.edges[0].end == "ERone"

    root = ET.fromstring(D.write_drawio([erd], tmp_path / "erd.drawio").read_text(encoding="utf-8"))
    cells = root.find("diagram").find("mxGraphModel").find("root").findall("mxCell")
    assert any("swimlane" in (c.get("style") or "") for c in cells)  # entity containers
    # child column rows are parented to an entity container, not the page layer
    swim_ids = {c.get("id") for c in cells if "swimlane" in (c.get("style") or "")}
    assert any((c.get("parent") in swim_ids) for c in cells)
    assert any("startArrow=ERmany" in (c.get("style") or "") for c in cells if c.get("edge") == "1")


def test_dfd_collapses_db_access_mechanisms_into_one_database():
    """A DFD must not draw access libraries (JdbcTemplate, SQLAlchemy, sqlite3.connect, 'raw SQL') as separate
    databases; it shows one logical database, naming a real engine when one is identifiable."""
    from cia.reporting import drawio as D

    p = {"id": 1, "uid": "P1", "name": "svc"}
    # four db_access rows that are really one SQL Server reached several ways + an endpoint
    comps = [
        {"kind": "endpoint", "name": "GET /x", "metadata": {}},
        {"kind": "db_access", "name": "ADO.NET SQL Server", "metadata": {"technology": "ADO.NET SQL Server"}},
        {"kind": "db_access", "name": "SqlCommand", "metadata": {"technology": "SqlCommand"}},
        {"kind": "db_access", "name": "SqlConnection", "metadata": {"technology": "SqlConnection"}},
        {"kind": "db_access", "name": "raw SQL", "metadata": {"technology": "raw SQL"}},
    ]
    dfd = D._dfd_page(p, comps)
    stores = [n for n in dfd.nodes if n.shape == "store"]
    assert len(stores) == 1 and stores[0].title == "Database: SQL Server"
    # data stores and external systems are sized to content, not the old fixed 13in (832px)
    assert all(n.w <= 6.0 for n in dfd.nodes if n.shape == "store" or (n.shape == "ext" and n.title.startswith("External:")))

    # no recognisable engine -> one generic logical database, still not one-per-mechanism
    comps2 = [{"kind": "db_access", "name": "repository CustomerRepository", "metadata": {"technology": "repository CustomerRepository"}},
              {"kind": "db_access", "name": "JdbcTemplate", "metadata": {"technology": "JdbcTemplate"}}]
    stores2 = [n for n in D._dfd_page(p, comps2).nodes if n.shape == "store"]
    assert len(stores2) == 1 and stores2[0].title == "Database"


def test_vsdx_architecture_output(cia_home, tmp_path):
    """Per-run architecture .vsdx is produced as a valid OPC package: well-formed XML parts, one page part +
    content-type override per page, and the Portfolio page present (native Visio, not an SVG picture)."""
    import xml.dom.minidom as minidom
    import zipfile

    from cia.reporting.generate import generate_reports

    run_id = build_populated_run(cia_home, tmp_path)
    outs = generate_reports(cia_home, run_id, formats=["vsdx"])
    vpaths = [p for k, p in outs if k == "vsdx"]
    assert vpaths, "no vsdx output produced"
    vp = vpaths[0]
    assert vp.suffix == ".vsdx" and vp.exists()
    with zipfile.ZipFile(vp) as z:
        assert z.testzip() is None  # intact ZIP/OPC container
        names = set(z.namelist())
        # required OPC + Visio parts
        # Visio validates strictly ("parts are missing or invalid"): the windows part and a document with its
        # full default stylesheet set are both required, alongside the usual OPC + Visio parts.
        for req in ("[Content_Types].xml", "_rels/.rels", "visio/document.xml",
                    "visio/_rels/document.xml.rels", "visio/windows.xml",
                    "visio/pages/pages.xml", "visio/pages/_rels/pages.xml.rels"):
            assert req in names, f"missing part {req}"
        for n in names:  # every XML/rels part is well-formed
            if n.endswith((".xml", ".rels")):
                minidom.parseString(z.read(n))
        page_parts = [n for n in names if n.startswith("visio/pages/page") and n[len("visio/pages/page")].isdigit()]
        ct = z.read("[Content_Types].xml").decode("utf-8")
        assert ct.count("vnd.ms-visio.page+xml") == len(page_parts)  # one override per page
        assert "vnd.ms-visio.windows+xml" in ct  # windows part declared
        pages_xml = z.read("visio/pages/pages.xml").decode("utf-8")
        assert 'NameU="Portfolio"' in pages_xml and len(page_parts) >= 1
        assert "vnd.ms-visio.drawing.main+xml" in ct  # document declared as a Visio drawing
        doc_xml = z.read("visio/document.xml").decode("utf-8")
        assert "<StyleSheets>" in doc_xml and "<DocumentSheet" in doc_xml  # full default style set Visio expects
        # the drawing window references a real page, and document.xml.rels wires up both pages and windows
        assert "ContainerType=" in z.read("visio/windows.xml").decode("utf-8")
        doc_rels = z.read("visio/_rels/document.xml.rels").decode("utf-8")
        assert "pages/pages.xml" in doc_rels and "windows.xml" in doc_rels


def test_vsdx_write_renders_shapes_and_connecting_right_angle_connectors(tmp_path):
    """write_vsdx turns the shared Page model into native Visio shapes (with text) joined by self-contained
    right-angle connectors that run border-to-border between the two entity shapes, in Visio's
    bottom-left-origin inch coordinates. Each page is sized to its own content, not a fixed 10x10."""
    import re
    import zipfile

    from cia.reporting import drawio as D
    from cia.reporting.vsdx import write_vsdx

    p = {"id": 1, "uid": "P1", "name": "shop", "primary_language": "Python", "kind": "app"}
    tables = [
        {"kind": "db_table", "name": "users", "metadata": {"columns": [{"name": "id", "type": "int", "pk": True}, {"name": "email", "type": "text"}]}},
        {"kind": "db_table", "name": "orders", "metadata": {"columns": [{"name": "id", "type": "int", "pk": True}, {"name": "user_id", "type": "int"}]}},
        {"kind": "db_table", "name": "profiles", "metadata": {"columns": [{"name": "user_id", "type": "int", "pk": True}, {"name": "bio", "type": "text"}]}},
    ]
    rels = [
        {"kind": "db_relation", "name": "fk", "metadata": {"from_table": "orders", "to_table": "users", "columns": ["user_id"]}},
        # a profile whose foreign key IS its primary key -> a one-to-one relationship, not many-to-one
        {"kind": "db_relation", "name": "fk2", "metadata": {"from_table": "profiles", "to_table": "users", "columns": ["user_id"]}},
    ]
    erd = D._erd_page(p, tables, rels)
    # cardinality is inferred: a plain FK is many-to-one (crow's foot at the child), a unique/PK FK is one-to-one
    cards = {(e.a, e.b): e.start for e in erd.edges}
    assert cards[("t1", "t0")] == "ERmany"  # orders.user_id -> users (many-to-one)
    assert cards[("t2", "t0")] == "ERone"   # profiles.user_id (PK) -> users (one-to-one)
    out = write_vsdx([erd], tmp_path / "x.vsdx")
    assert out.suffix == ".vsdx" and out.exists()
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        page = z.read("visio/pages/page1.xml").decode("utf-8")
        pages_xml = z.read("visio/pages/pages.xml").decode("utf-8")
        # no connector master is shipped — connectors are self-contained polylines
        assert not any(nm.startswith("visio/masters/") for nm in names)
    # entity tables render as shapes carrying their name as text, with declared object type
    assert "<Shape " in page and "users" in page and "orders" in page
    assert 'LineStyle="3" FillStyle="3" TextStyle="3"' in page and 'N="ObjType"' in page
    # the FK edge becomes an unrotated right-angle polyline (>=2 LineTo segments, no 1-D glue cells) so its
    # label stays horizontal and the line itself joins the two boxes
    assert page.count("<Row T=\"LineTo\"") >= 2
    assert "BeginX" not in page and "Master=" not in page and 'N="Angle" V="0"' in page
    # ER edges carry crow's-foot / bar cardinality marks drawn as extra geometry sections, not an arrowhead
    assert '<Section N="Geometry" IX="1"' in page and 'N="EndArrow" V="0"' in page
    # a labelled connector gets its own horizontal text block (TxtWidth/TxtAngle) so a vertical line's label
    # is not wrapped to one character per line
    assert 'N="TxtWidth"' in page and 'N="TxtAngle" V="0"' in page
    # pages.xml is written from the content-sized page (finalized before pages.xml), not a stale 10x10 default
    pw = [float(v) for v in re.findall(r'N="PageWidth" V="([0-9.]+)"', pages_xml)]
    ph = [float(v) for v in re.findall(r'N="PageHeight" V="([0-9.]+)"', pages_xml)]
    assert pw and pw[0] == round(erd.w, 2) and ph[0] == round(erd.h, 2)
