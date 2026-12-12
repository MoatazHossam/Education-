"""Business-process catalog: public-sector categories (budget control, reservations, grants, year-end closing, ...).

The synthetic elements below use the fictional prefix "CIAX"; standard table names appear only as references.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.rules import PROCESS_ELEMENTS, PROCESS_INDEX
from cia.d365.sample import XSI, _ax_class, write_synthetic_d365_repo
from cia.database.models_d365 import D365BusinessProcess
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]
NEW_CATEGORIES = {
    "Budget control and encumbrances", "Budget reservations", "Grants and project funding", "Fiscal periods and year-end closing",
    "Fund accounting", "Requests for quotation and tendering", "Billing codes",
}
MODEL = "Metadata/CIAXCore/CIAXCore"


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
