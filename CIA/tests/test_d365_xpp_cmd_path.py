"""X++ command-injection and path-traversal taint, plus the unified X++ injection finder.

See cia/d365/rules.find_dynamic_cmd / find_dynamic_path / find_xpp_injections and the d365 phase
(XPP-SEC-CMDI / XPP-SEC-PATH)."""

from __future__ import annotations

from cia.d365.rules import find_dynamic_cmd, find_dynamic_path, find_xpp_injections


# ----------------------------------------------------------------- command injection (CWE-78)
def test_cmd_injection_tainted_via_args_and_form():
    # command line concatenated from args.parm() -> tainted
    r = find_dynamic_cmd('void r(Args _args){ WinAPI::createProcess("cmd.exe /c " + _args.parm()); }')
    assert r == [{"line": 1, "tainted": True, "sink": "WinAPI::createProcess"}]
    # .NET Process::Start with the *arguments* parameter built from a form control (all args scanned)
    r = find_dynamic_cmd('void r(FormStringControl fsc){ System.Diagnostics.Process::Start("app.exe", "/f " + fsc.valueStr()); }')
    assert r and r[0]["tainted"] is True


def test_cmd_injection_pattern_without_source():
    r = find_dynamic_cmd('void r(){ WinAPIServer::createProcess("tool.exe " + fileName); }')
    assert r == [{"line": 1, "tainted": False, "sink": "WinAPIServer::createProcess"}]


def test_cmd_injection_safe_literal():
    assert find_dynamic_cmd('void r(){ WinAPI::createProcess("notepad.exe"); }') == []
    assert find_dynamic_cmd('void r(){ System.Diagnostics.Process::Start("app.exe"); }') == []


# ----------------------------------------------------------------- path traversal (CWE-22)
def test_path_traversal_tainted_and_safe():
    r = find_dynamic_path('void r(FormStringControl fsc){ new TextIo("uploads/" + fsc.valueStr(), "R"); }')
    assert r == [{"line": 1, "tainted": True, "sink": "TextIo"}]
    # System.IO surface
    assert find_dynamic_path('void r(Args _args){ System.IO.File::ReadAllText("base/" + _args.parm()); }')[0]["tainted"] is True
    # safe: a fixed literal path
    assert find_dynamic_path('void r(){ new TextIo("uploads/fixed.txt", "R"); }') == []
    # dynamic but no known user-input source -> pattern, not tainted
    assert find_dynamic_path('void r(){ new BinaryIo("base/" + fileId, "R"); }') == [{"line": 1, "tainted": False, "sink": "BinaryIo"}]


# ----------------------------------------------------------------- variable scoping (regression)
def test_variable_lookup_is_scoped_to_nearest_preceding_assignment():
    # Two methods in one element both use a local `sql`; the safe method must NOT inherit the other's dynamic build.
    src = (
        "class C {\n"
        "  void vuln(Args _args){ str sql = \"select * from T where k=\" + _args.parm(); stmt.executeQuery(sql); }\n"
        "  void safe(){ str sql = \"select * from T\"; stmt.executeQuery(sql); }\n"
        "}\n"
    )
    hits = [h for h in find_xpp_injections(src) if h["category"] == "sql_injection"]
    assert len(hits) == 1 and hits[0]["tainted"] is True  # only the vuln method's executeQuery


def test_later_safe_reassignment_overrides_earlier_dynamic_build():
    src = 'void r(Args _args){ str s = "x" + _args.parm(); s = "select 1"; stmt.executeQuery(s); }'
    # nearest preceding assignment before the sink is the safe literal -> not flagged
    assert find_xpp_injections(src) == []


# ----------------------------------------------------------------- unified finder
def test_find_xpp_injections_tags_category_cwe_and_rule():
    src = (
        'void r(Args _args){\n'
        '  WinAPI::createProcess("cmd /c " + _args.parm());\n'
        '  new TextIo("d/" + _args.parm(), "R");\n'
        '}\n'
    )
    by_rule = {h["rule_id"]: h for h in find_xpp_injections(src)}
    assert by_rule["XPP-SEC-CMDI"]["category"] == "command_injection" and by_rule["XPP-SEC-CMDI"]["cwe"] == "CWE-78"
    assert by_rule["XPP-SEC-PATH"]["category"] == "path_traversal" and by_rule["XPP-SEC-PATH"]["cwe"] == "CWE-22"
    assert all(h["tainted"] for h in by_rule.values())
