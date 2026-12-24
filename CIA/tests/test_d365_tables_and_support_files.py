"""Primary/clustered index rules follow the D365 defaults; configuration XML in Ax* folders is not an element.

A table without an explicit PrimaryIndex still has one (the unique index with the lowest ID, normally the RecId index,
CreateRecIdIndex defaults to Yes). Best Practice suppression lists (root IgnoreDiagnostics in AxIgnoreDiagnosticList) are
configuration: they are listed in the reports, not counted as elements. All names use the fictional prefix "CIAX".
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.metadata import is_support_file, parse_bp_suppressions, parse_element
from cia.d365.sample import XSI, _field, _index, _relation, _table, write_synthetic_d365_repo
from cia.database.models_d365 import D365Diagnostic, D365Element
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]
MODEL = "Metadata/CIAXCore/CIAXCore"

SUPPRESSIONS = f"""<?xml version="1.0" encoding="utf-8"?>
<IgnoreDiagnostics {XSI}>
  <Name>CIAXCore_BPSuppressions</Name>
  <Items>
    <Diagnostic>
      <DiagnosticType>BestPractices</DiagnosticType>
      <Severity>Warning</Severity>
      <Path>dynamics://Table/CIAXLegacyLog/Method/insert</Path>
      <Moniker>BPErrorSelectUsingFirstOnly</Moniker>
      <Justification>Legacy log, reviewed by the architecture board</Justification>
    </Diagnostic>
    <Diagnostic>
      <DiagnosticType>BestPractices</DiagnosticType>
      <Severity>Warning</Severity>
      <Path>dynamics://Class/CIAXRatingCalculator/Method/run</Path>
      <Moniker>BPUpgradeCodeLateBoundCall</Moniker>
    </Diagnostic>
  </Items>
</IgnoreDiagnostics>
"""
RULESET = '<?xml version="1.0" encoding="utf-8"?>\n<RuleSet Name="CIAX rules" ToolsVersion="16.0">\n  <Rules />\n</RuleSet>\n'


def _with_rec_id(xml: str, value: str) -> str:
    return xml.replace("\t<TableGroup>", f"\t<CreateRecIdIndex>{value}</CreateRecIdIndex>\n\t<TableGroup>", 1)


def _diag_ids(xml: str) -> list[str]:
    from cia.d365.rules import DiagSink, Elem, evaluate_metadata

    info = parse_element(xml, "AxTable")
    sink = DiagSink("RUN-T")
    evaluate_metadata(Elem(1, None, f"{MODEL}/AxTable/{info.name}.xml", "CIAXCore", "CIAXCore", None, info), sink)
    return [r["rule_id"] for r in sink.rows]


def test_primary_index_rule_follows_the_d365_defaults():
    fields = _field("Code", "String", edt="Name")
    # no PrimaryIndex property, no index at all, CreateRecIdIndex default (Yes): the RecId index is the primary index
    assert "MD-TBL-001" not in _diag_ids(_table("CIAXDefaults", fields, group="Group", cache="Found"))
    # CreateRecIdIndex = No but a unique index exists: that index is the fallback primary index
    assert "MD-TBL-001" not in _diag_ids(_with_rec_id(_table("CIAXUniqueIdx", fields, group="Group", cache="Found",
                                                             indexes=_index("CodeIdx", ["Code"])), "No"))
    # CreateRecIdIndex = No and only an index that allows duplicates: no unique index, so no primary index
    dup = _index("CodeIdx", ["Code"]).replace("\t\t\t<Fields>", "\t\t\t<AllowDuplicates>Yes</AllowDuplicates>\n\t\t\t<Fields>", 1)
    assert "MD-TBL-001" in _diag_ids(_with_rec_id(_table("CIAXNoKey", fields, group="Group", cache="Found", indexes=dup), "No"))
    # an explicit PrimaryIndex is always accepted
    assert "MD-TBL-001" not in _diag_ids(_with_rec_id(_table("CIAXExplicit", fields, group="Group", cache="Found", primary="CodeIdx",
                                                             indexes=dup), "No"))


def test_clustered_index_rule_only_for_large_tables():
    fields = _field("Code", "String", edt="Name")
    assert "MD-TBL-002" in _diag_ids(_table("CIAXTrans", fields, group="Transaction", cache=None))
    assert "MD-TBL-002" in _diag_ids(_table("CIAXMain", fields, group="Main", cache="Found"))
    assert "MD-TBL-002" not in _diag_ids(_table("CIAXSetup", fields, group="Group", cache="Found"))
    assert "MD-TBL-002" not in _diag_ids(_table("CIAXParam", fields, group="Parameter", cache="EntireTable"))
    assert "MD-TBL-002" not in _diag_ids(_table("CIAXClustered", fields, group="Transaction", cache=None, clustered="CodeIdx",
                                                indexes=_index("CodeIdx", ["Code"])))


def test_suppression_list_and_other_configuration_xml_are_not_elements():
    sup = parse_element(SUPPRESSIONS, "AxIgnoreDiagnosticList")
    assert is_support_file(sup) and sup.element_type == "IgnoreDiagnostics"
    assert is_support_file(parse_element(RULESET, "AxRuleSet"))
    assert not is_support_file(parse_element(_table("CIAXX", "", cache=None), "AxTable"))
    assert not is_support_file(parse_element("<AxClass><Name>broken", "AxClass"))  # unparsed elements stay visible as elements
    parsed = parse_bp_suppressions(SUPPRESSIONS)
    assert parsed["name"] == "CIAXCore_BPSuppressions" and parsed["total"] == 2
    first, second = parsed["entries"]
    assert (first["diagnostic_type"], first["severity"], first["rule"]) == ("BestPractices", "Warning", "BPErrorSelectUsingFirstOnly")
    assert first["path"] == "dynamics://Table/CIAXLegacyLog/Method/insert" and first["justification"].startswith("Legacy log")
    assert second["justification"] is None and second["fields"]["Moniker"] == "BPUpgradeCodeLateBoundCall"
    # unknown field names are kept as they are
    other = parse_bp_suppressions("<IgnoreDiagnostics><Items><Diagnostic><RuleCode>X1</RuleCode></Diagnostic></Items></IgnoreDiagnostics>")
    assert other["entries"][0]["rule"] is None and other["entries"][0]["fields"] == {"RuleCode": "X1"}
    assert parse_bp_suppressions("<IgnoreDiagnostics><Items>")["entries"] == []


def _table_component(xml: str, name: str):
    """Run an AxTable XML through the per-file analyzer and return its db_table component."""
    from cia.analyzers.base import FileTask
    from cia.d365.xpp_analyzer import XppAnalyzer

    rel = f"{MODEL}/AxTable/{name}.xml"
    task = FileTask(file_id=1, abs_path=f"/src/{rel}", rel_path=rel, filename=f"{name}.xml", language="X++",
                    file_type="source", size=len(xml), sha256="x", encoding="utf-8", line_count=xml.count("\n") + 1,
                    is_test=False, project_root="/src")
    res = XppAnalyzer().analyze(xml, task, None)
    return next(c for c in res.components if c.kind == "db_table" and c.name == name), res


def test_axtable_db_table_component_carries_columns_with_types_and_marks_the_key():
    # A table whose business key is a unique (alternate-key) index on two fields, plus a foreign-key relation.
    fields = (_field("AccountNum", "String", edt="CustAccount") + _field("Rating", "Enum", enum="CIAXRatingLevel")
              + _field("RatingDate", "Date", edt="TransDate"))
    xml = _table("CIAXCustomerRating", fields, group="Main", cache="Found", primary="AccountIdx",
                 indexes=_index("AccountIdx", ["AccountNum", "RatingDate"], alternate=True),
                 relations=_relation("Cust", "CustTable", "AccountNum", "AccountNum"))
    comp, res = _table_component(xml, "CIAXCustomerRating")

    # Columns are now the real field list (not just a count), each "name : type", with the key fields marked.
    cols = comp.metadata["columns"]
    assert cols == ["AccountNum : CustAccount (PK)", "Rating : CIAXRatingLevel", "RatingDate : TransDate (PK)"]
    assert comp.metadata["fields"] == 3  # the count is still exposed for callers that used it
    assert set(comp.metadata["primary_key"]) == {"accountnum", "ratingdate"}
    # The relation still becomes a db_relation the ERD draws as a crow's-foot FK edge.
    rel = next(c for c in res.components if c.kind == "db_relation")
    assert rel.metadata["from_table"] == "CIAXCustomerRating" and rel.metadata["to_table"] == "CustTable"


def test_axtable_without_a_declared_key_still_lists_columns_but_marks_none():
    xml = _table("CIAXLoose", _field("Code", "String", edt="Name") + _field("Note", "String"), group="Group",
                 cache="Found")
    comp, _ = _table_component(xml, "CIAXLoose")
    assert comp.metadata["columns"] == ["Code : Name", "Note : String"]
    assert comp.metadata["primary_key"] == []  # no PrimaryIndex / alternate-key index declared in this XML


def test_d365_analyzer_version_is_wired_into_the_per_file_cache_key(monkeypatch):
    """A change to what the D365 analyzer emits must bump its version, or the per-file analysis cache is
    silently reused across the upgrade. (That is how, after columns were added, a re-run still showed
    "(columns not detected)": the stale, column-less cache was a hit.) The analyzer's version flows into the
    cache key, so bumping MODULE_VERSION changes the key and invalidates old entries."""
    from cia.analyzers.base import FileTask
    from cia.analyzers.registry import get_analyzer
    from cia.analyzers.worker import cache_key

    task = FileTask(file_id=1, abs_path="/x/Foo.xml", rel_path="Ledger/AxTable/Foo.xml", filename="Foo.xml",
                    language="X++", file_type="xml", size=10, sha256="deadbeef", encoding="utf-8", line_count=1)
    before = cache_key(task)
    an, _ = get_analyzer("X++")
    monkeypatch.setattr(type(an), "version", "bumped-for-test", raising=False)
    assert cache_key(task) != before  # bumping the D365 analyzer version busts its files' cache


def _zip(src: Path, zpath: Path) -> Path:
    zpath.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                z.write(p, "portfolio/" + p.relative_to(src).as_posix())
    return zpath


def test_pipeline_reports_suppressions_and_skips_configuration_files(cia_home, run_pipeline_for, tmp_path):
    repo = write_synthetic_d365_repo(tmp_path / "src" / "CIAXDynamics")
    extra = {
        f"{MODEL}/AxIgnoreDiagnosticList/CIAXCore_BPSuppressions.xml":
            SUPPRESSIONS.replace("reviewed by the architecture board", "reviewed, password=Sup3rSecret! ok"),
        f"{MODEL}/AxRuleSet/CIAXCore.xml": RULESET,
    }
    for rel, text in extra.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    run_id = run_pipeline_for(_zip(tmp_path / "src", tmp_path / "in" / "p.zip"), phases=PHASES)

    with session_scope(cia_home.database_path) as s:
        types = set(s.execute(select(D365Element.element_type).where(D365Element.run_id == run_id)).scalars())
        rules = set(s.execute(select(D365Diagnostic.rule_id).where(D365Diagnostic.run_id == run_id)).scalars())
    assert "IgnoreDiagnostics" not in types and "RuleSet" not in types and "AxTable" in types
    assert "MD-TBL-001" not in rules and "MD-TBL-002" in rules

    summary = json.loads((Path(cia_home.workspace_dir) / run_id / "outputs" / "d365_summary.json").read_text(encoding="utf-8"))
    assert summary["support_files"]["by_type"] == {"IgnoreDiagnostics": 1, "RuleSet": 1}
    bp = summary["bp_suppressions"]
    assert (bp["files"], bp["count"], bp["without_justification"]) == (1, 2, 1)
    assert bp["entries"][0]["package"] == "CIAXCore" and bp["entries"][0]["file"].endswith("CIAXCore_BPSuppressions.xml")
    assert "Sup3rSecret" not in json.dumps(summary)  # justifications are masked like any other free text

    from docx import Document
    from openpyxl import load_workbook

    from cia.d365.report import build_d365_section, generate_d365_reports

    with session_scope(cia_home.database_path) as s:
        sec = build_d365_section(s, run_id)
        docx_p, xlsx_p, json_p = generate_d365_reports(s, run_id, tmp_path / "rep", cia_home)
    line = "Best Practice suppressions: 2 warning(s) suppressed by the developers in 1 suppression file(s) (AxIgnoreDiagnosticList); 1 without a justification."
    assert line in sec["summary"]
    doc_text = "\n".join(p.text for p in Document(str(docx_p)).paragraphs)
    assert line in doc_text and "2 configuration file(s) in Ax* folders are not metadata elements" in doc_text
    ws = load_workbook(str(xlsx_p), read_only=True)["BP suppressions"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][3] == "Suppressed rule" and {r[3] for r in rows[1:]} == {"BPErrorSelectUsingFirstOnly", "BPUpgradeCodeLateBoundCall"}
    assert "(none)" in {r[6] for r in rows[1:]}
    assert "Sup3rSecret" not in json_p.read_text(encoding="utf-8")
