"""X++ dynamic-code (code injection) taint: form / dialog / args input reaching runBuf / evalBuf.
See cia/d365/rules.find_dynamic_exec and the d365 phase (XPP-SEC-EXEC)."""

from __future__ import annotations

import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.rules import find_dynamic_exec
from cia.d365.sample import write_synthetic_d365_repo
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]


# ----------------------------------------------------------------- unit
def test_find_dynamic_exec_tainted_via_form_control():
    # a form control value concatenated into the X++ source, then compiled by runBuf (two args)
    r = find_dynamic_exec('void clicked(){ str x = "while(1){" + fsc.valueStr() + "}"; runBuf(x, container); }')
    assert r == [{"line": 1, "tainted": True, "sink": "runBuf"}]


def test_find_dynamic_exec_inline_strfmt_args_and_global():
    assert find_dynamic_exec('void r(){ evalBuf(strFmt("return %1;", _args.parm())); }')[0]["tainted"] is True
    assert find_dynamic_exec('void r(){ Global::runBuf("x" + dialogField.value()); }')  # Global::runBuf is a sink too


def test_find_dynamic_exec_pattern_without_source():
    r = find_dynamic_exec('void r(){ str s = "print " + recId; runBuf(s); }')
    assert r == [{"line": 1, "tainted": False, "sink": "runBuf"}]


def test_find_dynamic_exec_safe_cases():
    assert find_dynamic_exec('void r(){ runBuf("static code", conn); }') == []   # literal source
    assert find_dynamic_exec('void r(){ str s = "static"; runBuf(s); }') == []    # literal via variable
    # a later parameter that is dynamic must not count - only the first (code) argument matters
    assert find_dynamic_exec('void r(){ runBuf("fixed code", "p" + userVal); }') == []


# ----------------------------------------------------------------- pipeline
_EXEC_CLASS = """<?xml version="1.0" encoding="utf-8"?>
<AxClass xmlns:i="http://www.w3.org/2001/XMLSchema-instance">
\t<Name>CIAXRunner</Name>
\t<SourceCode>
\t\t<Declaration><![CDATA[
public class CIAXRunner extends RunBase
{
}
]]></Declaration>
\t\t<Methods>
\t\t\t<Method>
\t\t\t\t<Name>runUnsafe</Name>
\t\t\t\t<Source><![CDATA[
public void runUnsafe(FormStringControl _ctrl)
{
    str code;
    code = "info('" + _ctrl.valueStr() + "');";
    runBuf(code, null);
}
]]></Source>
\t\t\t</Method>
\t\t\t<Method>
\t\t\t\t<Name>runSafe</Name>
\t\t\t\t<Source><![CDATA[
public void runSafe()
{
    runBuf("info('fixed');", null);
}
]]></Source>
\t\t\t</Method>
\t\t</Methods>
\t</SourceCode>
</AxClass>
"""


def _repo_zip_with_exec(tmp_path: Path) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    axclass_dir = next(p for p in root.rglob("AxClass") if p.is_dir())
    (axclass_dir / "CIAXRunner.xml").write_text(_EXEC_CLASS, encoding="utf-8")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def test_pipeline_flags_xpp_code_injection(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_repo_zip_with_exec(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        exec_hits = [d for d in s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars()
                     if d.rule_id == "XPP-SEC-EXEC"]
    assert len(exec_hits) == 1, [(d.artifact_name, d.message) for d in exec_hits]  # runSafe not flagged
    d = exec_hits[0]
    assert d.severity == "high" and "CIAXRunner" in (d.artifact_name or "")
    assert "user input reaches X++ compiled" in d.message  # valueStr() is a known source -> data-flow
