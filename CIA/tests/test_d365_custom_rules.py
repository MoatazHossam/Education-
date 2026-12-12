"""Organisational D365 rules (d365.custom_rules_file): loading/validation, evaluation, pipeline, reports, CLI."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.custom_rules import blank_comments, evaluate_custom_rules, load_custom_rules, report_code_hits, scan_code
from cia.d365.metadata import ElementInfo, parse_element
from cia.d365.rules import DiagSink, Elem
from cia.d365.sample import write_synthetic_d365_repo
from cia.d365.xpp import parse_code
from cia.database.models import RunEvent
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]
EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "d365_custom_rules.example.yaml"


def _rules(tmp_path: Path, text: str, name: str = "rules.yaml") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


# ---------------------------------------------------------------- loading and validation
def test_not_configured_and_example_file():
    assert load_custom_rules("").status == "not_configured" and load_custom_rules(None).rules == []
    rs = load_custom_rules(EXAMPLE)
    assert rs.status == "loaded" and not rs.errors and len(rs.rules) == 7
    assert {r.kind for r in rs.rules} == {"naming", "metadata_property", "code_pattern", "forbidden_reference"}
    assert len(rs.sha256) == 64 and rs.text and all(r.custom_only for r in rs.rules)
    public = next(r for r in rs.rules if r.id == "ORG-MD-003")
    assert public.condition == "not_equals" and public.value == "Yes"


def test_invalid_rules_are_reported_and_valid_ones_still_load(tmp_path):
    rs = load_custom_rules(_rules(tmp_path, """
version: 1
rules:
  - {id: XPP-MINE, kind: naming, title: reserved prefix, pattern: '^A'}
  - {id: ORG-1, kind: code_pattern, title: bad regex, pattern: '(unclosed'}
  - {id: ORG-2, kind: naming, title: typo, patern: '^A'}
  - {id: ORG-3, kind: metadata_property, title: two conditions, property: Label, required: true, matches: '^@'}
  - {id: ORG-4, kind: naming, pattern: '^A'}
  - {id: ORG-5, kind: naming, title: bad severity, pattern: '^A', severity: urgent}
  - {id: ORG-6, kind: unknown, title: bad kind}
  - {id: ORG-OK, kind: naming, title: fine, pattern: '^A', ignore_case: true}
  - {id: org-ok, kind: naming, title: duplicate id (case-insensitive), pattern: '^B'}
  - {id: ORG-OFF, kind: naming, title: switched off, pattern: '^A', enabled: false}
"""))
    assert rs.status == "partial" and [r.id for r in rs.rules] == ["ORG-OK"] and rs.disabled == ["ORG-OFF"]
    text = "\n".join(rs.errors)
    for expected in ("(XPP-MINE): id prefixes", "(ORG-1): 'pattern' is not a valid regular expression", "(ORG-2): unknown key(s) for kind naming: patern",
                     "(ORG-3): give exactly one condition", "(ORG-4): 'title' is required", "(ORG-5): 'severity' must be one of",
                     "(ORG-6): 'kind' must be one of", "(org-ok): duplicate id"):
        assert expected in text, expected
    assert len(rs.errors) == 8


def test_unusable_files_fail_without_raising(tmp_path):
    missing = load_custom_rules(tmp_path / "nope.yaml")
    assert missing.status == "failed" and "cannot be read" in missing.errors[0]
    broken = load_custom_rules(_rules(tmp_path, "rules: [\n"))
    assert broken.status == "failed" and "not valid YAML (line 2" in broken.errors[0]
    wrong = load_custom_rules(_rules(tmp_path, "just: text\n"))
    assert wrong.status == "failed" and "'rules:' list" in wrong.errors[0]
    version = load_custom_rules(_rules(tmp_path, "version: 2\nrules: []\n"))
    assert version.status == "failed" and "version" in version.errors[0]
    bare_list = load_custom_rules(_rules(tmp_path, "- {id: ORG-1, kind: naming, title: t, pattern: '^A'}\n"))
    assert bare_list.status == "loaded" and bare_list.rules[0].id == "ORG-1"


# ---------------------------------------------------------------- X++ code patterns
SRC = """class XYZDemo
{
    public void run()
    {
        // ttsAbort in a comment must not count
        str s = "// not a comment: ttsAbort";
        /* block comment
           ttsAbort */
        ttsAbort;
        info(@"verbatim "" ttsAbort");
        ttsAbort;
    }
}
"""


def _elem(name: str = "XYZDemo", etype: str = "AxClass", src: str | None = SRC, custom: bool = True, **props) -> Elem:
    info = ElementInfo(element_type=etype, name=name, name_line=3)
    info.properties.update(props)
    units = [parse_code(src)] if src else []
    return Elem(1, 1, f"Metadata/P/M/{etype}/{name}.xml", "P", "M", None, info, units, custom=custom)


def test_blank_comments_keeps_lines_code_and_strings():
    out = blank_comments(SRC)
    assert out.count("\n") == SRC.count("\n") and len(out) == len(SRC)
    assert "comment must not count" not in out and "block comment" not in out
    assert '"// not a comment: ttsAbort"' in out and '@"verbatim "" ttsAbort"' in out


def test_code_pattern_ignores_comments_maps_lines_and_caps(tmp_path):
    rs = load_custom_rules(_rules(tmp_path, r"""
rules:
  - {id: ORG-TTS, kind: code_pattern, title: no ttsAbort, pattern: '^\s*ttsAbort\s*;'}
  - {id: ORG-ANY, kind: code_pattern, title: any ttsAbort, pattern: 'ttsAbort', search_comments: true, max_findings_per_element: 3}
  - {id: ORG-OTHER, kind: code_pattern, title: tables only, pattern: 'ttsAbort', element_types: [AxTable]}
"""))
    e = _elem()
    shifted = scan_code(rs.rules, e, [(SRC, 101)])  # code starting on line 101 of its file (e.g. a CDATA block)
    assert [h.line for h in shifted if h.rule.id == "ORG-TTS"] == [109, 111]
    rs.rules[1].truncated = 0
    hits = scan_code(rs.rules, e, [(SRC, 1)])
    tts = [h for h in hits if h.rule.id == "ORG-TTS"]
    assert [h.line for h in tts] == [9, 11] and tts[0].snippet == "ttsAbort;"  # not line 7: leading blank lines skipped
    assert len([h for h in hits if h.rule.id == "ORG-ANY"]) == 3 and rs.rules[1].truncated == 1
    assert not [h for h in hits if h.rule.id == "ORG-OTHER"]
    sink = DiagSink("RUN-T", extra_rules=rs.catalog)
    report_code_hits(sink, e, tts)
    row = sink.rows[0]
    assert row["source"] == "org_rule" and row["rule_id"] == "ORG-TTS" and row["classification"] == "static_risk_indicator"
    assert row["message"].startswith("no ttsAbort: XYZDemo.run line 9") and row["evidence"] == "ttsAbort;"
    standard = _elem(custom=False)
    sink2 = DiagSink("RUN-T", extra_rules=rs.catalog)
    report_code_hits(sink2, standard, scan_code(rs.rules, standard, [(SRC, 1)]))
    assert sink2.rows == []  # custom_only (default) skips models of standard publishers


# ---------------------------------------------------------------- naming / metadata / references
def test_naming_metadata_and_reference_rules(tmp_path):
    rs = load_custom_rules(_rules(tmp_path, """
rules:
  - {id: ORG-NAME, kind: naming, title: prefix, pattern: '^XYZ', element_types: [AxTable, AxClass]}
  - {id: ORG-CK, kind: metadata_property, title: config key, element_types: [AxTable], property: ConfigurationKey, required: true}
  - {id: ORG-SDPC, kind: metadata_property, title: per company, element_types: [AxTable], property: SaveDataPerCompany, equals: Yes, default: Yes}
  - {id: ORG-GRP, kind: metadata_property, title: group, element_types: [AxTable], property: TableGroup, one_of: [Main, Group]}
  - {id: ORG-REF, kind: forbidden_reference, title: no VendTrans, targets: ['Vend*Trans']}
"""))
    good = _elem("XYZRating", "AxTable", None, ConfigurationKey="XYZKey", TableGroup="main")
    bad = _elem("Rating", "AxTable", None, TableGroup="Transaction")
    bad.info.top_properties["savedatapercompany"] = "No"
    ext = _elem("CustTable.XYZExtension", "AxTableExtension", None)
    ext.info.is_extension = True
    code = _elem("XYZPosting", "AxClass", "class XYZPosting\n{\n    void post()\n    {\n        VendTrans vt;\n        select vt;\n        select vt;\n    }\n}\n")
    unparsable = _elem("XYZBroken", "AxTable", None)
    unparsable.info.parse_error = "XML parse error: ParseError: bad"
    sink = DiagSink("RUN-T", extra_rules=rs.catalog)
    evaluate_custom_rules(rs.rules, [good, bad, ext, code, unparsable], sink)
    got = sorted((r["rule_id"], r["artifact_name"]) for r in sink.rows)
    assert got == [("ORG-CK", "Rating"), ("ORG-GRP", "Rating"), ("ORG-NAME", "Rating"), ("ORG-REF", "XYZPosting"), ("ORG-SDPC", "Rating")]
    ref = next(r for r in sink.rows if r["rule_id"] == "ORG-REF")
    assert "XYZPosting.post references VendTrans" in ref["message"]  # reported once per method and target
    assert all(r["source"] == "org_rule" for r in sink.rows)
    assert next(r for r in sink.rows if r["rule_id"] == "ORG-NAME")["category"] == "naming"


def test_requested_properties_are_read_from_the_element_xml():
    xml = "<AxTable><Name>XYZT</Name><ConfigurationKey>XYZKey</ConfigurationKey><Fields><AxTableField><Name>F</Name></AxTableField></Fields></AxTable>"
    assert parse_element(xml, "AxTable").top_properties == {}
    info = parse_element(xml, "AxTable", {"configurationkey", "fields"})
    assert info.top_properties == {"configurationkey": "XYZKey"}  # only simple values, only what rules ask for


def test_a_failing_rule_is_stopped_not_the_phase(tmp_path, monkeypatch):
    import cia.d365.custom_rules as cr

    rs = load_custom_rules(_rules(tmp_path, "rules:\n  - {id: ORG-CK, kind: metadata_property, title: t, property: X, required: true}\n"
                                            "  - {id: ORG-N, kind: naming, title: n, pattern: '^XYZ'}\n"))
    monkeypatch.setattr(cr, "_check_property", lambda *a: 1 / 0)
    sink = DiagSink("RUN-T", extra_rules=rs.catalog)
    evaluate_custom_rules(rs.rules, [_elem("Bad", "AxTable", None)], sink)
    assert rs.rules[0].stopped and "ZeroDivisionError" in rs.rules[0].stop_reason
    assert [r["rule_id"] for r in sink.rows] == ["ORG-N"]


# ---------------------------------------------------------------- through the pipeline
PIPELINE_RULES = r"""
version: 1
rules:
  - {id: ORG-NAME-001, kind: naming, title: CIAX prefix, pattern: '^CIAX', element_types: [AxClass, AxTable]}
  - {id: ORG-MD-001, kind: metadata_property, title: Config key, element_types: [AxTable], property: ConfigurationKey, required: true}
  - {id: ORG-MD-002, kind: metadata_property, title: Label reference, element_types: [AxTable], property: Label, matches: '^@'}
  - {id: ORG-XPP-001, kind: code_pattern, title: No doUpdate, pattern: '\bdoUpdate\s*\(', severity: high}
"""


def _repo_zip(tmp_path: Path) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def _diags(settings, run_id):
    with session_scope(settings.database_path) as s:
        return s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars().all()


def test_pipeline_applies_organisation_rules_without_touching_builtin_findings(cia_home, run_pipeline_for, tmp_path):
    z = _repo_zip(tmp_path)
    baseline = run_pipeline_for(z, phases=PHASES)
    cia_home.d365.custom_rules_file = str(_rules(tmp_path, PIPELINE_RULES))
    run_id = run_pipeline_for(z, phases=PHASES)
    diags = _diags(cia_home, run_id)
    org = [d for d in diags if d.source == "org_rule"]
    builtin = sorted((d.rule_id, d.path, d.line) for d in diags if d.source != "org_rule")
    assert builtin == sorted((d.rule_id, d.path, d.line) for d in _diags(cia_home, baseline))
    by_rule = {}
    for d in org:
        by_rule.setdefault(d.rule_id, []).append(d)
    assert [d.artifact_name for d in by_rule["ORG-NAME-001"]] == ["RatingHelperNoPrefix"]
    assert len(by_rule["ORG-MD-001"]) == 5  # no synthetic table sets a configuration key
    assert [d.artifact_name for d in by_rule["ORG-MD-002"]] == ["CIAXRatingLine"]  # Label="Rating line" is fixed text
    upd = by_rule["ORG-XPP-001"]
    assert len(upd) == 1 and upd[0].severity == "high" and "CIAXRatingCalculator.run" in upd[0].message and "doUpdate" in upd[0].evidence
    out = Path(cia_home.workspace_dir) / run_id / "outputs"
    summary = json.loads((out / "d365_summary.json").read_text(encoding="utf-8"))["custom_rules"]
    assert summary["status"] == "loaded" and {r["id"]: r["findings"] for r in summary["rules"]} == {
        "ORG-NAME-001": 1, "ORG-MD-001": 5, "ORG-MD-002": 1, "ORG-XPP-001": 1}
    assert (out / "d365_custom_rules.yaml").read_text(encoding="utf-8") == PIPELINE_RULES

    from docx import Document

    from cia.d365.report import DOCX_SECTIONS, build_d365_section, generate_d365_reports

    with session_scope(cia_home.database_path) as s:
        sec = build_d365_section(s, run_id)
        docx_p, _xlsx, json_p = generate_d365_reports(s, run_id, tmp_path / "rep", cia_home)
    assert any(x.startswith("Organisation rules: 4 rule(s) from rules.yaml") and "8 finding(s)" in x for x in sec["summary"])
    assert {"label": "Organisation-rule findings", "value": 8} in sec["kpis"]
    doc = Document(str(docx_p))
    assert [p.text for p in doc.paragraphs if p.style.name == "Heading 1"] == DOCX_SECTIONS
    assert "Organisation rules (d365.custom_rules_file)" in [p.text for p in doc.paragraphs if p.style.name == "Heading 2"]
    data = json.loads(json_p.read_text(encoding="utf-8"))
    assert data["source_labels"]["org_rule"].startswith("Organisation rule")
    assert sum(1 for d in data["diagnostics"] if d["source"] == "org_rule") == 8


def test_unusable_rules_file_is_reported_and_the_run_continues(cia_home, run_pipeline_for, tmp_path):
    cia_home.d365.custom_rules_file = str(_rules(tmp_path, "rules: [\n"))
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    diags = _diags(cia_home, run_id)
    assert diags and not [d for d in diags if d.source == "org_rule"]
    with session_scope(cia_home.database_path) as s:
        codes = {e.code for e in s.execute(select(RunEvent).where(RunEvent.run_id == run_id)).scalars()}
    assert {"d365_custom_rules", "d365_custom_rules_failed"} <= codes
    out = Path(cia_home.workspace_dir) / run_id / "outputs"
    assert json.loads((out / "d365_summary.json").read_text(encoding="utf-8"))["custom_rules"]["status"] == "failed"
    assert (out / "d365_custom_rules.yaml").read_text(encoding="utf-8") == "rules: [\n"  # kept as read, to find the problem
    cia_home.d365.custom_rules_file = ""
    rerun = run_pipeline_for(_repo_zip(tmp_path / "again"), phases=PHASES)
    assert not (Path(cia_home.workspace_dir) / rerun / "outputs" / "d365_custom_rules.yaml").exists()


def test_check_rules_command(cia_home, tmp_path):
    from typer.testing import CliRunner

    from cia.cli import app

    runner = CliRunner()
    ok = runner.invoke(app, ["check-rules", str(EXAMPLE)])
    assert ok.exit_code == 0 and "7 rule(s) ready: all rules are valid" in ok.output
    bad = runner.invoke(app, ["check-rules", str(_rules(tmp_path, "rules:\n  - {id: ORG-1, kind: naming, title: t, pattern: '('}\n"))])
    assert bad.exit_code == 1 and "ERROR" in bad.output and "NO organisational rule will run" in bad.output
    none = runner.invoke(app, ["check-rules"])
    assert none.exit_code == 1  # nothing configured
