"""X++ tokenizer / structural parser / analyzer tests (synthetic code only)."""

from __future__ import annotations

from pathlib import Path

from cia.analyzers.base import FileTask
from cia.d365.sample import write_synthetic_d365_repo
from cia.d365.xpp import extension_target, extract_source_blocks, extract_xpo_blocks, handler_targets, parse_code, tokenize
from cia.d365.xpp_analyzer import XppAnalyzer, parse_xml_code

XPP = '''
/// doc comment
[ExtensionOf(classStr(SalesFormLetter))]
final class CIAXDemo_Extension extends Object implements SysPackable, CIAXIface
{
    CustTable custTable;   // field
    #define.Version(1)
    #localmacro.CurrentList
        custTable
    #endmacro

    public void run()
    {
        str s = @"verbatim ""quoted"" {not a brace}";
        str t = 'single // not a comment';
        /* block { comment */
        next run();
        while select AccountNum from custTable
            join salesTable where salesTable.CustAccount == custTable.AccountNum
        {
            select firstonly forupdate custTrans where custTrans.AccountNum == custTable.AccountNum;
            custTrans.delete();
        }
        select crosscompany : companies custTable;
    }

    [PostHandlerFor(classStr(LedgerJournalCheckPost), methodStr(LedgerJournalCheckPost, run))]
    public static void onPost(XppPrePostArgs _args)
    {
        try
        {
            ttsbegin;
            update_recordset custTable setting Blocked = 1 where custTable.AccountNum == "X";
            ttscommit;
        }
        catch (Exception::UpdateConflict)
        {
            retry;
        }
    }

    delegate void ratingChanged(str _account)
    {
    }

    public abstract int abstractOne(int _a, int _b);
}
'''


def _analyze(text: str, filename: str, rel: str = "x") -> object:
    task = FileTask(file_id=1, abs_path=rel, rel_path=rel, filename=filename, language="X++", file_type="source", size=len(text),
                    sha256=None, encoding="utf-8", line_count=None)
    return XppAnalyzer().analyze(text, task, None)


def test_tokenizer_strings_comments_macros():
    tr = tokenize(XPP)
    strs = [t.value for t in tr.tokens if t.kind == "str"]
    assert 'verbatim "quoted" {not a brace}' in strs
    assert "single // not a comment" in strs
    ids = {t.value for t in tr.tokens if t.kind == "id"}
    assert "comment" not in ids  # block comment content is not tokenised
    macros = [t.value for t in tr.tokens if t.kind == "macro"]
    assert "#define.Version" in macros and "#localmacro.CurrentList" in macros
    assert not tr.errors


def test_structural_parse_classes_methods_attributes():
    unit = parse_code(XPP)
    assert len(unit.classes) == 1
    c = unit.classes[0]
    assert c.name == "CIAXDemo_Extension" and c.extends == "Object"
    assert c.implements == ["SysPackable", "CIAXIface"]
    assert "final" in c.modifiers
    assert extension_target(c.attributes) == ("AxClass", "SalesFormLetter", None)
    names = {m.name: m for m in c.methods}
    assert set(names) >= {"run", "onPost", "ratingChanged", "abstractOne"}
    assert names["run"].calls_next is True
    assert names["onPost"].is_static
    assert names["ratingChanged"].is_delegate
    assert names["abstractOne"].has_body is False and names["abstractOne"].params == 2
    h = handler_targets(names["onPost"].attributes)
    assert h and h[0]["handler"] == "post_handler" and h[0]["target"] == "LedgerJournalCheckPost" and h[0]["member"] == "run"
    assert c.fields.get("custtable") == "CustTable"


def test_statement_patterns_select_loops_tts_catch():
    unit = parse_code(XPP)
    run = next(m for m in unit.classes[0].methods if m.name == "run")
    sels = [s for s in run.statements if s.kind == "select"]
    outer = next(s for s in sels if s.data["is_while"])
    assert outer.data["field_list"] is True and outer.data["table"] == "CustTable"
    assert outer.data["joins"] and outer.data["joins"][0]["buffer"] == "salesTable"
    inner = next(s for s in sels if s.data["firstonly"])
    assert inner.data["in_loop"] is True and inner.data["forupdate"] is True and inner.data["where"] is True
    cc = next(s for s in sels if s.data["crosscompany"])
    assert cc.data["crosscompany_filtered"] is True
    row = next(s for s in run.statements if s.kind == "row_op")
    assert row.data["call"] == "delete" and row.data["in_loop"] is True
    on_post = next(m for m in unit.classes[0].methods if m.name == "onPost")
    summ = next(s for s in on_post.statements if s.kind == "tts_summary")
    assert summ.data["begin"] == 1 and summ.data["commit"] == 1
    catch = next(s for s in on_post.statements if s.kind == "catch")
    assert catch.data["retry"] is True and catch.data["type"].endswith("UpdateConflict")
    assert any(s.kind == "update_recordset" and s.data["where"] for s in on_post.statements)
    assert on_post.complexity >= 2


def test_credential_literal_detected_and_masked_in_diagnostics():
    unit = parse_code('class A { public void m() { str password; password = "ciax-not-real-value"; } }')
    lit = [s for m in unit.all_methods() for s in m.statements if s.kind == "literal"]
    assert lit and lit[0].data["kind"] == "credential"
    from cia.d365.metadata import ElementInfo
    from cia.d365.rules import DiagSink, Elem, evaluate_code

    sink = DiagSink("RUN-T")
    evaluate_code(Elem(1, None, "a.xpp", "P", "M", None, ElementInfo("AxClass", "A"), [unit]), sink, {}, {})
    sec = [r for r in sink.rows if r["rule_id"] == "XPP-SEC-001"]
    assert sec and "ciax-not-real-value" not in (sec[0]["message"] + (sec[0]["evidence"] or "") + (sec[0]["metadata_json"] or ""))


def test_xml_cdata_line_numbers_map_back_to_file(tmp_path: Path):
    repo = write_synthetic_d365_repo(tmp_path / "repo")
    p = repo / "Metadata/CIAXCore/CIAXCore/AxClass/CIAXRatingCalculator.xml"
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    run_line = next(i for i, ln in enumerate(lines, 1) if "public void run()" in ln)
    while_line = next(i for i, ln in enumerate(lines, 1) if "while select custTable" in ln)
    units, notes = parse_xml_code(text, "AxClass", "CIAXRatingCalculator")
    assert not notes
    cls = next(c for u in units for c in u.classes)
    run = next(m for m in cls.methods if m.name == "run")
    assert run.line_start == run_line
    w = next(s for s in run.statements if s.kind == "select" and s.data["is_while"])
    assert w.line == while_line
    blocks = extract_source_blocks(text)
    assert {b.method for b in blocks if b.context == "method"} >= {"run", "recalc", "construct", "main", "description"}


def test_form_datasource_methods_owner(tmp_path: Path):
    repo = write_synthetic_d365_repo(tmp_path / "repo")
    text = (repo / "Metadata/CIAXCore/CIAXCore/AxForm/CIAXCustomerRating.xml").read_text(encoding="utf-8")
    blocks = extract_source_blocks(text)
    ds = [b for b in blocks if b.context == "datasource_method"]
    assert ds and ds[0].owner == "CIAXCustomerRating" and ds[0].method == "active"


def test_analyzer_symbols_components_and_method_label(tmp_path: Path):
    repo = write_synthetic_d365_repo(tmp_path / "repo")
    rel = "Metadata/CIAXCore/CIAXCore/AxClass/CIAXSalesFormLetter_Extension.xml"
    res = _analyze((repo / rel).read_text(encoding="utf-8"), "CIAXSalesFormLetter_Extension.xml", rel)
    assert res.method == "mixed"  # never claimed as full parser/compiler semantics
    cls = next(s for s in res.symbols if s.kind == "class")
    assert cls.metadata["extension_of"]["name"] == "SalesFormLetter" and cls.metadata["chain_of_command"]
    methods = {s.name: s for s in res.symbols if s.kind == "method"}
    assert methods["run"].metadata.get("calls_next") is True
    assert "calls_next" not in methods["validate"].metadata
    rel2 = "Metadata/CIAXCore/CIAXCore/AxTable/CIAXCustomerRating.xml"
    res2 = _analyze((repo / rel2).read_text(encoding="utf-8"), "CIAXCustomerRating.xml", rel2)
    assert any(c.kind == "db_table" and c.name == "CIAXCustomerRating" for c in res2.components)
    assert any(c.kind == "db_relation" and c.metadata["to_table"] == "CustTable" for c in res2.components)
    rel3 = "Metadata/CIAXCore/CIAXCore/AxDataEntityView/CIAXCustomerRatingEntity.xml"
    res3 = _analyze((repo / rel3).read_text(encoding="utf-8"), "CIAXCustomerRatingEntity.xml", rel3)
    assert any(c.kind == "endpoint" and c.name == "OData /data/CustomerRatings" for c in res3.components)
    assert res3.method == "config"


def test_raw_xpp_and_xpo_files():
    res = _analyze(XPP, "demo.xpp")
    assert any(s.kind == "class" and s.name == "CIAXDemo_Extension" for s in res.symbols)
    xpo = "Exportfile for AOT version 1.0 or later\nCLASS #CIAXLegacy\n  METHODS\n    SOURCE #run\n      #void run()\n      #{\n      #    ttsbegin;\n      #}\n    ENDSOURCE\n  ENDMETHODS\nENDCLASS\n"
    et, en, blocks = extract_xpo_blocks(xpo)
    assert et == "AxClass" and en == "CIAXLegacy" and blocks[0].method == "run"
    res2 = _analyze(xpo, "legacy.xpo")
    assert res2.partial is True and any("XPO" in n for n in res2.notes)


def test_unbalanced_braces_reported_not_crashing():
    unit = parse_code("class Broken { public void m() { if (x) { } ")
    assert unit.errors
