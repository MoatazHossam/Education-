"""End-to-end tests of the D365 F&O phase (synthetic repository + an ordinary Python project in one run)."""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from cia.core.constants import PhaseState
from cia.d365.sample import write_synthetic_d365_repo
from cia.database.models import FileRecord, Insight, PhaseStatus, Project, ToolRun
from cia.database.models_d365 import D365BusinessProcess, D365Diagnostic, D365Element, D365Integration, D365Model, D365Reference
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]
NEGATIVE_EVIDENCE_CLASS = """<?xml version="1.0" encoding="utf-8"?>
<AxClass xmlns:i="http://www.w3.org/2001/XMLSchema-instance">
\t<Name>CIAXTextOnly</Name>
\t<SourceCode>
\t\t<Declaration><![CDATA[
public class CIAXTextOnly
{
}
]]></Declaration>
\t\t<Methods>
\t\t\t<Method>
\t\t\t\t<Name>describe</Name>
\t\t\t\t<Source><![CDATA[
    public str describe()
    {
        // VendTrans and VendInvoiceInfoTable are only mentioned in this comment
        return "VendTable appears only inside a string literal";
    }
]]></Source>
\t\t\t</Method>
\t\t</Methods>
\t</SourceCode>
</AxClass>
"""


def _zip_dir(src: Path, zpath: Path, prefix: str, extra: dict[str, str] | None = None) -> Path:
    zpath.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                z.write(p, prefix + p.relative_to(src).as_posix())
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return zpath


PY_PROJECT = {
    "portfolio/pyapp/pyproject.toml": '[project]\nname = "pyapp"\nversion = "0.1.0"\ndescription = "Synthetic Python app"\n',
    "portfolio/pyapp/pyapp/__init__.py": "",
    "portfolio/pyapp/pyapp/main.py": "import os\n\n\ndef main():\n    return os.getcwd()\n\n\nif __name__ == '__main__':\n    main()\n",
}


@pytest.fixture
def d365_zip(tmp_path: Path) -> Path:
    repo = write_synthetic_d365_repo(tmp_path / "src" / "CIAXDynamics")
    (repo / "Metadata/CIAXCore/CIAXCore/AxClass/CIAXTextOnly.xml").write_text(NEGATIVE_EVIDENCE_CLASS, encoding="utf-8")
    return _zip_dir(tmp_path / "src", tmp_path / "in" / "portfolio.zip", "portfolio/", PY_PROJECT)


@pytest.fixture
def d365_run(cia_home, run_pipeline_for, d365_zip) -> str:
    return run_pipeline_for(d365_zip, phases=PHASES)


def _rows(settings, model, run_id, *where):
    with session_scope(settings.database_path) as s:
        return s.execute(select(model).where(model.run_id == run_id, *where)).scalars().all()


def test_phase_completed_and_models(cia_home, d365_run):
    ph = _rows(cia_home, PhaseStatus, d365_run, PhaseStatus.phase == "d365")[0]
    assert ph.status == PhaseState.COMPLETED
    models = {m.model_name: m for m in _rows(cia_home, D365Model, d365_run)}
    assert set(models) == {"CIAXCore", "CIAXIntegration", "CIAXReporting"}
    core = models["CIAXCore"]
    assert core.package_name == "CIAXCore" and core.publisher == "CIAX Synthetic Ltd" and core.layer == "usr" and core.version == "1.2.0.3"
    assert "ApplicationSuite" in json.loads(core.module_references_json)
    assert core.element_count > 40
    projects = _rows(cia_home, Project, d365_run)
    kinds = {p.name: p.kind for p in projects}
    assert kinds["CIAXCore"] == "d365fo_package" and kinds["pyapp"] == "project"


def test_metadata_inventory_and_element_types(cia_home, d365_run):
    els = _rows(cia_home, D365Element, d365_run)
    types = {e.element_type for e in els}
    for t in ("AxClass", "AxTable", "AxTableExtension", "AxForm", "AxFormExtension", "AxDataEntityView", "AxEdt", "AxEnum", "AxQuery",
              "AxReport", "AxSecurityRole", "AxSecurityDuty", "AxSecurityPrivilege", "AxMenuItemDisplay", "AxMenuItemAction",
              "AxMenuItemOutput", "AxWorkflowTemplate", "AxService", "AxServiceGroup", "AxLabelFile", "AxEnumExtension", "AxEdtExtension"):
        assert t in types, t
    assert all(e.parse_status == "parsed" for e in els)
    coc = next(e for e in els if e.name == "CIAXSalesFormLetter_Extension")
    assert coc.is_extension and coc.extends_target == "SalesFormLetter"
    calc = next(e for e in els if e.name == "CIAXRatingCalculator")
    assert calc.extends_target == "RunBaseBatch" and calc.method_count == 5 and calc.code_lines > 30


def test_model_dependency_discovery(cia_home, d365_run):
    diags = _rows(cia_home, D365Diagnostic, d365_run)
    rules = {}
    for d in diags:
        rules.setdefault(d.rule_id, []).append(d)
    missing = rules["PKG-001"]
    assert any("CIAXMissingLib" in d.message for d in missing) and not any("ApplicationSuite" in d.message for d in missing)
    cyc = rules["PKG-002"][0]
    assert "CIAXCore" in cyc.message and "CIAXIntegration" in cyc.message
    wrong = rules["PKG-003"]
    assert any(d.artifact_name == "CIAXRatingSummary" and "CIAXCustomerRating" in d.message for d in wrong)
    dups = rules["PKG-004"]
    assert {d.package_name for d in dups} == {"CIAXCore", "CIAXReporting"}
    assert any(d.artifact_name == "RatingHelperNoPrefix" for d in rules["PKG-005"])


def test_extension_classification_and_coc(cia_home, d365_run):
    refs = _rows(cia_home, D365Reference, d365_run)
    coc = [r for r in refs if r.kind == "coc_extension"]
    assert {(r.source_name, r.target_name) for r in coc} == {("CIAXSalesFormLetter_Extension", "SalesFormLetter"), ("CIAXCustTable_Extension", "CustTable")}
    handlers = {(r.target_type, r.target_name) for r in refs if r.kind == "event_handler"}
    assert handlers == {("AxTable", "CustTable"), ("AxForm", "CustTable"), ("AxClass", "LedgerJournalCheckPost")}
    ext = {(r.source_type, r.target_name) for r in refs if r.kind == "extension_of"}
    assert ("AxTableExtension", "CustTable") in ext and ("AxFormExtension", "CustTable") in ext and ("AxEnumExtension", "SalesStatus") in ext
    diags = _rows(cia_home, D365Diagnostic, d365_run)
    nonext = [d for d in diags if d.rule_id == "XPP-COC-001"]
    assert len(nonext) == 1 and "validate" in nonext[0].message and nonext[0].artifact_name == "CIAXSalesFormLetter_Extension"
    assert not any(d.rule_id.startswith("XPP-OVL") for d in diags)  # no overlayering claimed without evidence
    ins = _rows(cia_home, Insight, d365_run, Insight.category == "d365_overlayering")
    assert ins and "No overlayering evidence" in ins[0].statement


def test_security_graph_and_audit(cia_home, d365_run):
    refs = _rows(cia_home, D365Reference, d365_run)
    edges = {(r.kind, r.source_name, r.target_name) for r in refs}
    assert ("role_duty", "CIAXRatingManager", "CIAXRatingMaintainDuty") in edges
    assert ("duty_privilege", "CIAXRatingMaintainDuty", "CIAXCustomerRatingMaintain") in edges
    assert ("privilege_entrypoint", "CIAXCustomerRatingMaintain", "CIAXCustomerRating") in edges
    assert ("role_duty", "AccountsReceivableClerk", "CIAXRatingMaintainDuty") in edges  # via role extension
    diags = {d.rule_id: d for d in _rows(cia_home, D365Diagnostic, d365_run) if d.rule_id.startswith("SEC-D365")}
    assert diags["SEC-D365-001"].artifact_name == "CIAXUnsecuredRating"
    assert "CIAXUnusedPrivilege" in diags["SEC-D365-004"].message
    sod = diags["SEC-D365-003"]
    assert "SoD assessment requires business" in (sod.metadata_json or "") and sod.classification == "static_risk_indicator"


def test_performance_and_metadata_classification(cia_home, d365_run):
    diags = _rows(cia_home, D365Diagnostic, d365_run)
    by = {}
    for d in diags:
        by.setdefault(d.rule_id, []).append(d)
    # CIAXRatingLine has no PrimaryIndex property but keeps the default RecId index: it has a primary index (no MD-TBL-001);
    # as a Transaction table without ClusteredIndex it only needs runtime verification.
    assert "MD-TBL-001" not in by
    assert by["MD-TBL-002"][0].artifact_name == "CIAXRatingLine" and by["MD-TBL-002"][0].classification == "runtime_verification_required"
    assert by["MD-TBL-002"][0].severity == "low"
    assert all(d.classification in ("static_risk_indicator", "runtime_verification_required") for d in by["XPP-PERF-001"])
    assert by["XPP-PERF-006"][0].classification == "runtime_verification_required"
    assert by["XPP-TTS-001"][0].artifact_name == "CIAXRatingCalculator"
    assert by["RPT-002"][0].artifact_name == "CIAXRatingDP" and by["RPT-003"][0].artifact_name == "CIAXRatingContract"
    assert by["RPT-001"][0].artifact_name == "CIAXOrphanReport"
    assert {d.artifact_name for d in by["MD-ENT-001"]} == {"CIAXRatingLineEntity"}
    for d in diags:  # evidence traceability: every diagnostic carries a rule, source and location
        assert d.rule_id and d.source == "cia_static" and d.classification and d.remediation
        assert d.path, d.rule_id
        assert d.uid and d.uid.startswith("D365-")
    sec = by["XPP-SEC-001"][0]
    assert "ciax-demo-value-not-a-secret" not in (sec.message + (sec.evidence or "") + (sec.metadata_json or ""))


def test_evidence_line_points_to_real_xml_line(cia_home, d365_run):
    d = next(x for x in _rows(cia_home, D365Diagnostic, d365_run) if x.rule_id == "XPP-TTS-001")
    with session_scope(cia_home.database_path) as s:
        from cia.database.models import AnalysisRun

        run = s.get(AnalysisRun, d365_run)
    text = (Path(run.extraction_path) / d.path).read_text(encoding="utf-8").splitlines()
    assert "public void run()" in text[d.line - 1]


def test_integration_catalog(cia_home, d365_run):
    integ = {(i.kind, i.name): i for i in _rows(cia_home, D365Integration, d365_run)}
    kinds = {k for k, _ in integ}
    assert {"odata_entity", "dmf", "custom_service", "business_event", "rest", "file"} <= kinds
    rest = next(i for (k, _), i in integ.items() if k == "rest")
    assert rest.destination == "api.ciax-example.invalid" and rest.direction == "outbound" and "masked" in rest.authentication
    odata = integ[("odata_entity", "OData entity CustomerRatings")]
    assert odata.destination == "/data/CustomerRatings" and "CIAXCustomerRating" in odata.dependencies_json
    svc = next(i for (k, _), i in integ.items() if k == "custom_service")
    assert svc.destination == "/api/services/CIAXRatingServices/CIAXRatingService"


def test_business_process_mapping_requires_evidence(cia_home, d365_run):
    procs = _rows(cia_home, D365BusinessProcess, d365_run)
    names = {p.process for p in procs}
    assert {"Accounts Receivable", "General Ledger", "Sales and Marketing (order to cash)"} <= names
    assert "Accounts Payable" not in names  # only mentioned in a comment/string of CIAXTextOnly
    gl = next(p for p in procs if p.process == "General Ledger")
    assert gl.component_name == "CIAXEventHandlers" and gl.role == "posting" and json.loads(gl.evidence_json)[0]["path"].endswith("CIAXEventHandlers.xml")


def test_compiler_absent_recorded_not_simulated(cia_home, d365_run):
    tr = _rows(cia_home, ToolRun, d365_run, ToolRun.tool == "d365-xppc")
    assert len(tr) == 1 and tr[0].status == "missing"
    diags = _rows(cia_home, D365Diagnostic, d365_run)
    assert not any(d.source in ("ms_compiler", "ms_best_practice") for d in diags)


def test_reports_generation(cia_home, d365_run, tmp_path):
    from docx import Document
    from openpyxl import load_workbook

    from cia.d365.report import DOCX_SECTIONS, build_d365_section, generate_d365_reports

    with session_scope(cia_home.database_path) as s:
        sec = build_d365_section(s, d365_run)
        paths = generate_d365_reports(s, d365_run, tmp_path / "rep", cia_home)
    assert sec and sec["title"].startswith("Microsoft Dynamics 365") and sec["limitations"]
    assert any("NOT included" in x for x in sec["summary"])
    assert {t["title"] for t in sec["tables"]} >= {"Integration catalog", "D365 packages and models (comparison)"}
    docx_p, xlsx_p, json_p = paths
    heads = [p.text for p in Document(str(docx_p)).paragraphs if p.style.name == "Heading 1"]
    assert heads == DOCX_SECTIONS
    wb = load_workbook(xlsx_p)
    assert {"Diagnostics", "Metadata inventory", "Security graph", "Technical debt register", "Package comparison"} <= set(wb.sheetnames)
    ws = wb["Diagnostics"]
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref
    data = json.loads(json_p.read_text(encoding="utf-8"))
    assert data["diagnostics"] and data["access_analysis"] and data["header"]["Analysis ID"] == d365_run
    assert "ciax-demo-value-not-a-secret" not in json_p.read_text(encoding="utf-8")


def test_no_d365_content_quick_exit(cia_home, run_pipeline_for, make_zip):
    z = make_zip(PY_PROJECT, name="plain.zip")
    run_id = run_pipeline_for(z, phases=PHASES)
    ph = _rows(cia_home, PhaseStatus, run_id, PhaseStatus.phase == "d365")[0]
    assert ph.status == PhaseState.COMPLETED and "no Dynamics 365" in (ph.message or "")
    from cia.d365.report import build_d365_section

    with session_scope(cia_home.database_path) as s:
        assert build_d365_section(s, run_id) is None


def test_overlayering_detected_with_metadata_evidence(cia_home, run_pipeline_for, tmp_path):
    repo = write_synthetic_d365_repo(tmp_path / "src2" / "CIAXDynamics")
    from cia.d365.sample import _ax_class, _descriptor

    (repo / "Metadata/ApplicationSuite/Descriptor").mkdir(parents=True)
    (repo / "Metadata/ApplicationSuite/Descriptor/CIAXOverlay.xml").write_text(
        _descriptor("CIAXOverlay", "ApplicationSuite", ["ApplicationPlatform"], publisher="Contoso Synthetic"), encoding="utf-8")
    (repo / "Metadata/ApplicationSuite/CIAXOverlay/AxClass").mkdir(parents=True)
    (repo / "Metadata/ApplicationSuite/CIAXOverlay/AxClass/CIAXShadowed.xml").write_text(
        _ax_class("CIAXShadowed", "public class CIAXShadowed\n{\n}", []), encoding="utf-8")
    # configured standard metadata containing an element with the same type and name as a custom element
    std = tmp_path / "PackagesLocalDirectory" / "ApplicationSuite" / "Foundation" / "AxClass"
    std.mkdir(parents=True)
    (std / "CIAXRatingContract.xml").write_text("<AxClass><Name>CIAXRatingContract</Name></AxClass>", encoding="utf-8")
    cia_home.d365.packages_dir = str(tmp_path / "PackagesLocalDirectory")
    z = _zip_dir(tmp_path / "src2", tmp_path / "in2" / "p.zip", "")
    run_id = run_pipeline_for(z, phases=PHASES)
    diags = _rows(cia_home, D365Diagnostic, run_id)
    ovl1 = [d for d in diags if d.rule_id == "XPP-OVL-001"]
    assert ovl1 and ovl1[0].model_name == "CIAXOverlay" and ovl1[0].classification == "confirmed_metadata_issue"
    ovl2 = {d.artifact_name for d in diags if d.rule_id == "XPP-OVL-002"}
    assert ovl2 == {"CIAXShadowed", "CIAXRatingContract"}


@pytest.mark.skipif(importlib.util.find_spec("cia.analyzers.generic") is None, reason="generic analyzer module not available yet")
def test_same_run_generic_and_d365_static_analysis(cia_home, run_pipeline_for, d365_zip):
    run_id = run_pipeline_for(d365_zip, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "d365"])
    with session_scope(cia_home.database_path) as s:
        st = {p.phase: p.status for p in s.execute(select(PhaseStatus).where(PhaseStatus.run_id == run_id)).scalars()}
        assert st["static_analysis"] == PhaseState.COMPLETED and st["d365"] == PhaseState.COMPLETED
        py = s.execute(select(FileRecord).where(FileRecord.run_id == run_id, FileRecord.filename == "main.py")).scalar_one()
        xpp = s.execute(select(FileRecord).where(FileRecord.run_id == run_id, FileRecord.filename == "CIAXRatingCalculator.xml")).scalar_one()
        assert py.analysis_status in ("analyzed", "partial") and xpp.analysis_status in ("analyzed", "partial")
        assert xpp.analyzer.startswith("cia-xpp") and xpp.analysis_method == "mixed"
        from cia.database.models import Symbol

        syms = s.execute(select(Symbol).where(Symbol.run_id == run_id, Symbol.file_id == xpp.id, Symbol.kind == "method")).scalars().all()
        assert {x.name for x in syms} >= {"run", "recalc", "main"}
