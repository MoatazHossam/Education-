"""Business-process catalog: built-in categories (incl. public sector) and the organisation's d365.process_catalog_file.

The synthetic elements below use the fictional prefix "CIAX"; standard table names appear only as references.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.process_catalog import load_process_catalog
from cia.d365.rules import PROCESS_ELEMENTS, PROCESS_INDEX
from cia.d365.sample import XSI, _ax_class, _field, _table, write_synthetic_d365_repo
from cia.database.models import Insight, RunEvent
from cia.database.models_d365 import D365BusinessProcess
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]
NEW_CATEGORIES = {
    "Budget control and encumbrances", "Budget reservations", "Grants and project funding", "Fiscal periods and year-end closing",
    "Fund accounting", "Requests for quotation and tendering", "Billing codes",
}
MODEL = "Metadata/CIAXCore/CIAXCore"
EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "d365_processes.example.yaml"


def test_each_standard_name_belongs_to_one_category():
    assert NEW_CATEGORIES <= set(PROCESS_ELEMENTS)
    lowered = [n.lower() for names in PROCESS_ELEMENTS.values() for n in names]
    assert len(lowered) == len(set(lowered)) == len(PROCESS_INDEX)


def test_new_categories_named_by_function_and_existing_names_not_moved():
    for cat in NEW_CATEGORIES:
        assert "government" not in cat.lower() and "public sector" not in cat.lower()
    # names that were mapped before the public-sector categories keep their category
    assert PROCESS_INDEX["budgetcontrolconfiguration"] == "Budgeting"
    assert PROCESS_INDEX["budgetsource"] == "Budgeting"
    assert PROCESS_INDEX["purchreqtable"] == "Procurement and Sourcing"
    assert PROCESS_INDEX["projtable"] == "Project Management and Accounting"
    assert PROCESS_INDEX["custinvoicetable"] == "Accounts Receivable"
    assert PROCESS_INDEX["budgetreservationheader_psn"] == "Budget reservations"
    assert PROCESS_INDEX["ledgerfiscalcalendarperiod"] == "Fiscal periods and year-end closing"


def _public_sector_files() -> dict[str, str]:
    files: dict[str, str] = {}
    files[f"{MODEL}/AxTableExtension/BudgetReservationHeader_PSN.CIAXCore.xml"] = (
        f'<?xml version="1.0" encoding="utf-8"?>\n<AxTableExtension {XSI}>\n\t<Name>BudgetReservationHeader_PSN.CIAXCore</Name>\n'
        "\t<FieldGroupExtensions />\n\t<FieldGroups />\n\t<FieldModifications />\n\t<Fields />\n\t<FullTextIndexes />\n\t<Indexes />\n"
        "\t<Mappings />\n\t<PropertyModifications />\n\t<RelationExtensions />\n\t<Relations />\n</AxTableExtension>\n")
    files[f"{MODEL}/AxClass/CIAXLedgerFiscalCalendarPeriod_Extension.xml"] = _ax_class("CIAXLedgerFiscalCalendarPeriod_Extension", """
[ExtensionOf(tableStr(LedgerFiscalCalendarPeriod))]
final class CIAXLedgerFiscalCalendarPeriod_Extension
{
}
""", [("validateWrite", """
    public boolean validateWrite()
    {
        boolean ret = next validateWrite();
        return ret;
    }""")])
    files[f"{MODEL}/AxClass/CIAXEncumbranceReview.xml"] = _ax_class("CIAXEncumbranceReview", """
public class CIAXEncumbranceReview
{
}
""", [("run", """
    public void run()
    {
        BudgetSourceTracking        tracking;
        PurchEncumbranceSummary     summary;

        while select tracking
            join summary
            where summary.RecId == tracking.RecId
        {
            info("@CIAX:EncumbranceLine");
        }
    }""")])
    # negative evidence: a grant table named only in a comment and a string literal
    files[f"{MODEL}/AxClass/CIAXGrantNote.xml"] = _ax_class("CIAXGrantNote", """
public class CIAXGrantNote
{
}
""", [("describe", """
    public str describe()
    {
        // ProjGrant and ProjFundingSource are only mentioned in this comment
        return "ProjGrant appears only inside a string literal";
    }""")])
    return files


def _zip(src: Path, zpath: Path) -> Path:
    zpath.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                z.write(p, "portfolio/" + p.relative_to(src).as_posix())
    return zpath


def test_public_sector_processes_mapped_only_with_evidence(cia_home, run_pipeline_for, tmp_path):
    repo = write_synthetic_d365_repo(tmp_path / "src" / "CIAXDynamics")
    for rel, text in _public_sector_files().items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    run_id = run_pipeline_for(_zip(tmp_path / "src", tmp_path / "in" / "p.zip"), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        procs = s.execute(select(D365BusinessProcess).where(D365BusinessProcess.run_id == run_id)).scalars().all()
        rows = {(p.process, p.component_type, p.component_name): (p.role, p.confidence, json.loads(p.evidence_json)) for p in procs}

    role, conf, ev = rows[("Budget reservations", "AxTableExtension", "BudgetReservationHeader_PSN")]
    assert (role, conf) == ("data_model", "high") and ev[0]["path"].endswith("BudgetReservationHeader_PSN.CIAXCore.xml")

    role, conf, ev = rows[("Fiscal periods and year-end closing", "AxClass", "CIAXLedgerFiscalCalendarPeriod_Extension")]
    assert (role, conf) == ("validation", "high") and ev[0]["reference"] == "coc_extension"

    role, conf, ev = rows[("Budget control and encumbrances", "AxClass", "CIAXEncumbranceReview")]
    assert (role, conf) == ("data_access", "medium")
    assert {e["target"] for e in ev} == {"BudgetSourceTracking", "PurchEncumbranceSummary"}

    names = {p[0] for p in rows}
    assert "Grants and project funding" not in names  # only a comment and a string literal
    # the existing mapping of the synthetic repository is unchanged
    assert {"Accounts Receivable", "General Ledger", "Sales and Marketing (order to cash)"} <= names
    assert names - {"Accounts Receivable", "General Ledger", "Sales and Marketing (order to cash)"} == {
        "Budget reservations", "Fiscal periods and year-end closing", "Budget control and encumbrances"}


# ----------------------------------------------------------------------------- organisation process catalog file


def _catalog(tmp_path: Path, text: str, name: str = "processes.yaml") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_not_configured_and_example_catalog():
    none = load_process_catalog(None)
    assert none.status == "not_configured" and none.index == PROCESS_INDEX and not none.has_declarations
    cat = load_process_catalog(EXAMPLE)
    assert cat.status == "loaded" and not cat.errors
    assert [(p.name, p.extends_builtin) for p in cat.processes] == [
        ("Budget control and encumbrances", True), ("Employee loans", False), ("Government fees collection", False)]
    assert cat.lookup("XYZLoanTable") == "Employee loans" and cat.lookup("XYZLoanReportController") == "Employee loans"  # exact, pattern
    assert cat.lookup("XYZBudgetCheckService") == "Budget control and encumbrances"
    assert cat.lookup("VendTrans") == "Accounts Payable" and cat.lookup("SomethingElse") is None
    assert cat.declared("XYZFeeReceipt") == ("Government fees collection", "XYZFeeReceipt")
    assert cat.declared("XYZFeeWaiver") == ("Government fees collection", "XYZFee*")
    assert cat.declared("VendTrans") is None


def test_exact_names_move_and_win_over_patterns(tmp_path):
    cat = load_process_catalog(_catalog(tmp_path, """
version: 1
processes:
  - name: government fees collection
    elements: [CustBillingCode, "XYZFee*"]
  - name: accounts receivable          # a built-in process, any letter case
    elements: [XYZCustomerCard, "VendTra*"]
  - name: Fee calculations
    elements: ["XYZFeeCalc*"]
"""))
    assert cat.status == "loaded", cat.errors
    fees, ar, calc = cat.processes
    assert (fees.name, fees.extends_builtin, fees.moved) == ("government fees collection", False, {"CustBillingCode": "Billing codes"})
    assert (ar.name, ar.extends_builtin) == ("Accounts Receivable", True)
    assert cat.lookup("CustBillingCode") == "government fees collection"
    assert PROCESS_INDEX["custbillingcode"] == "Billing codes"  # the built-in list itself is never changed
    assert cat.lookup("VendTrans") == "Accounts Payable"  # an exact built-in name wins over a pattern
    assert cat.lookup("VendTraXYZ") == "Accounts Receivable"
    assert cat.lookup("XYZFeeCalcTable") == "government fees collection"  # the first matching pattern in file order
    effective = cat.effective()
    assert "CustBillingCode" in effective["government fees collection"]["names"]
    assert "CustBillingCode" not in effective["Billing codes"]["names"]
    assert effective["Accounts Receivable"]["patterns"] == ["VendTra*"]


def test_invalid_catalog_entries_are_reported_and_valid_ones_used(tmp_path):
    cat = load_process_catalog(_catalog(tmp_path, """
version: 1
owner: finance team
processes:
  - name: Employee loans
    elements: [XYZLoanTable, "Bad Name", "A*", "XYZ-*", 42, XYZLoanTable]
  - just a string
  - elements: [XYZThing]
  - name: Extra keys
    elements: [XYZExtra]
    owner: someone
  - name: Empty
    elements: []
  - name: EMPLOYEE LOANS
    elements: [XYZOther]
  - name: Only invalid
    elements: ["?", XYZLoanTable]
"""))
    assert cat.status == "partial"
    assert [p.name for p in cat.processes] == ["Employee loans"] and cat.processes[0].names == ["XYZLoanTable"]
    text = "\n".join(cat.errors)
    for expected in ("unknown top-level key(s): owner", "'Bad Name' is not a valid element name", "'A*' is too broad",
                     "'XYZ-*' is not a valid pattern", "element #5: must be an element name", "'XYZLoanTable' is already listed in this process",
                     "process #2: each process must be a mapping", "process #3: 'name' is required", "process #4 (Extra keys): unknown key(s): owner",
                     "process #5 (Empty): 'elements' must be a non-empty list", "process #6 (EMPLOYEE LOANS): this process is listed twice",
                     "process #7 (Only invalid), element #1: '?' is too broad", "'XYZLoanTable' is already listed under 'Employee loans'",
                     "process #7 (Only invalid): no valid element name"):
        assert expected in text, expected
    assert len(cat.errors) == 14


def test_unusable_catalog_files_leave_the_builtin_list(tmp_path):
    cases = {
        "missing": (tmp_path / "nope.yaml", "process catalog file cannot be read"),
        "yaml": (_catalog(tmp_path, "processes: [\n", "a.yaml"), "process catalog file is not valid YAML (line 2"),
        "shape": (_catalog(tmp_path, "name: x\n", "b.yaml"), "must contain a 'processes:' list"),
        "version": (_catalog(tmp_path, "version: 2\nprocesses: []\n", "c.yaml"), "unsupported process catalog version 2"),
        "nothing valid": (_catalog(tmp_path, "processes:\n  - name: X\n    elements: ['*']\n", "d.yaml"), "too broad"),
    }
    for label, (path, message) in cases.items():
        cat = load_process_catalog(path)
        assert cat.status == "failed" and message in cat.errors[0], (label, cat.errors)
        assert cat.index == PROCESS_INDEX and not cat.has_declarations and not cat.processes, label


PIPELINE_CATALOG = """version: 1
processes:
  - name: Employee loans
    elements: [CIAXLoanTable, "CIAXLoanCalc*"]
  - name: Customer master data
    elements: [CustTable]
  - name: Records retention
    elements: ["CIAXRetention*"]
"""


def _catalog_files() -> dict[str, str]:
    return {
        f"{MODEL}/AxTable/CIAXLoanTable.xml": _table("CIAXLoanTable", _field("LoanId", "String")),
        f"{MODEL}/AxClass/CIAXPayrollDeduction.xml": _ax_class("CIAXPayrollDeduction", """
public class CIAXPayrollDeduction
{
}
""", [("run", """
    public void run()
    {
        CIAXLoanTable loan;

        select firstonly loan where loan.LoanId == "L1";
    }""")]),
        f"{MODEL}/AxClass/CIAXLoanCalculator.xml": _ax_class("CIAXLoanCalculator", "public class CIAXLoanCalculator\n{\n}", []),
        f"{MODEL}/AxClass/CIAXRetentionPolicy.xml": _ax_class("CIAXRetentionPolicy", "public class CIAXRetentionPolicy\n{\n}", []),
    }


def _catalog_zip(tmp_path: Path) -> Path:
    repo = write_synthetic_d365_repo(tmp_path / "src" / "CIAXDynamics")
    for rel, text in _catalog_files().items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    return _zip(tmp_path / "src", tmp_path / "in" / "p.zip")


def _process_rows(cia_home, run_id):
    with session_scope(cia_home.database_path) as s:
        procs = s.execute(select(D365BusinessProcess).where(D365BusinessProcess.run_id == run_id)).scalars().all()
        return {(p.process, p.component_type, p.component_name): (p.role, p.confidence, p.basis, json.loads(p.evidence_json)) for p in procs}


def test_pipeline_uses_the_organisation_catalog(cia_home, run_pipeline_for, tmp_path):
    z = _catalog_zip(tmp_path)
    baseline = _process_rows(cia_home, run_pipeline_for(z, phases=PHASES))
    assert ("Accounts Receivable", "AxTableExtension", "CustTable") in baseline
    assert not any(k[2].startswith(("CIAXLoan", "CIAXPayroll", "CIAXRetention")) for k in baseline)

    cia_home.d365.process_catalog_file = str(_catalog(tmp_path, PIPELINE_CATALOG))
    run_id = run_pipeline_for(z, phases=PHASES)
    rows = _process_rows(cia_home, run_id)
    role, conf, basis, ev = rows[("Employee loans", "AxTable", "CIAXLoanTable")]
    assert (role, conf, basis) == ("data_model", "high", "declared") and ev[0]["reference"] == "process_catalog"
    role, conf, basis, ev = rows[("Employee loans", "AxClass", "CIAXPayrollDeduction")]
    assert (role, conf, basis) == ("data_access", "medium", "static_analysis") and ev[0]["target"] == "CIAXLoanTable"
    assert rows[("Employee loans", "AxClass", "CIAXLoanCalculator")][2:] == (
        "declared", [{"path": ev[0]["path"].replace("CIAXPayrollDeduction", "CIAXLoanCalculator"), "line": 3,
                      "reference": "process_catalog", "target": "CIAXLoanCalc*"}])
    assert rows[("Records retention", "AxClass", "CIAXRetentionPolicy")][2] == "declared"
    # CustTable moved to the organisation's process: its customisations follow it
    assert ("Customer master data", "AxTableExtension", "CustTable") in rows
    assert ("Accounts Receivable", "AxTableExtension", "CustTable") not in rows
    # rows that do not involve the catalog are unchanged
    untouched = {k: v for k, v in baseline.items() if not any(e["target"] == "CustTable" for e in v[3])}
    assert untouched and all(rows[k] == v for k, v in untouched.items())

    out = Path(cia_home.workspace_dir) / run_id / "outputs"
    summary = json.loads((out / "d365_summary.json").read_text(encoding="utf-8"))["process_catalog"]
    assert summary["status"] == "loaded" and summary["processes"][1]["moved"] == {"CustTable": "Accounts Receivable"}
    assert {p["name"]: p["components"] for p in summary["processes"]}["Employee loans"] == 3
    assert (out / "d365_process_catalog.yaml").read_text(encoding="utf-8") == PIPELINE_CATALOG
    with session_scope(cia_home.database_path) as s:
        statements = [i.statement for i in s.execute(select(Insight).where(Insight.run_id == run_id, Insight.category == "d365_business_processes"))
                      .scalars()]
    assert any("named only in the organisation's process catalog" in x and "Records retention" in x and "Employee loans" not in x
               for x in statements)

    from docx import Document

    from cia.d365.report import build_d365_section, generate_d365_reports

    with session_scope(cia_home.database_path) as s:
        sec = build_d365_section(s, run_id)
        docx_p, _xlsx, json_p = generate_d365_reports(s, run_id, tmp_path / "rep", cia_home)
    assert any(x.startswith("Process catalog: processes.yaml") and "adds 3 process(es)" in x and "1 standard name(s) moved" in x
               for x in sec["summary"])
    table = next(t for t in sec["tables"] if t["title"].startswith("ERP business logic map"))
    assert table["columns"][-1] == "Basis" and ["Records retention", "CIAXRetentionPolicy", "AxClass", "customization", "high",
                                                 "declared by the organisation"] in table["rows"]
    doc_text = "\n".join(p.text for p in Document(str(docx_p)).paragraphs)
    assert "Process catalog: processes.yaml" in doc_text
    data = json.loads(json_p.read_text(encoding="utf-8"))
    assert {p["basis"] for p in data["business_processes"]} == {"static_analysis", "declared"}


def test_unusable_catalog_is_reported_and_the_run_continues(cia_home, run_pipeline_for, tmp_path):
    cia_home.d365.process_catalog_file = str(_catalog(tmp_path, "processes: [\n"))
    run_id = run_pipeline_for(_catalog_zip(tmp_path), phases=PHASES)
    rows = _process_rows(cia_home, run_id)
    assert ("Accounts Receivable", "AxTableExtension", "CustTable") in rows and not any(v[2] == "declared" for v in rows.values())
    with session_scope(cia_home.database_path) as s:
        codes = {e.code for e in s.execute(select(RunEvent).where(RunEvent.run_id == run_id)).scalars()}
    assert {"d365_process_catalog", "d365_process_catalog_failed"} <= codes
    out = Path(cia_home.workspace_dir) / run_id / "outputs"
    assert json.loads((out / "d365_summary.json").read_text(encoding="utf-8"))["process_catalog"]["status"] == "failed"
    assert (out / "d365_process_catalog.yaml").read_text(encoding="utf-8") == "processes: [\n"
    cia_home.d365.process_catalog_file = ""
    rerun = run_pipeline_for(_catalog_zip(tmp_path / "again"), phases=PHASES)
    assert not (Path(cia_home.workspace_dir) / rerun / "outputs" / "d365_process_catalog.yaml").exists()


def test_check_processes_command(cia_home, tmp_path):
    from typer.testing import CliRunner

    from cia.cli import app

    runner = CliRunner()
    ok = runner.invoke(app, ["check-processes", str(EXAMPLE)])
    assert ok.exit_code == 0 and "3 process(es) ready: all entries are valid" in ok.output and "[new process]" in ok.output
    moved = runner.invoke(app, ["check-processes", str(_catalog(tmp_path, PIPELINE_CATALOG)), "--show"])
    assert moved.exit_code == 0 and "CustTable moves here from built-in process 'Accounts Receivable'" in moved.output
    assert "Employee loans (1 name(s), 1 pattern(s))" in moved.output and "    CIAXLoanTable, CIAXLoanCalc*" in moved.output
    bad = runner.invoke(app, ["check-processes", str(_catalog(tmp_path, "processes:\n  - name: X\n    elements: ['*']\n", "bad.yaml"))])
    assert bad.exit_code == 1 and "ERROR" in bad.output and "only the built-in process list will be applied" in bad.output
    none = runner.invoke(app, ["check-processes"])
    assert none.exit_code == 1  # nothing configured
    builtin = runner.invoke(app, ["check-processes", "--show"])
    assert builtin.exit_code == 0 and f"the {len(PROCESS_ELEMENTS)} built-in processes are used" in builtin.output
