"""X++ dynamic-SQL (SQL injection) taint: user input / dynamic strings reaching executeQuery/executeUpdate.
See cia/d365/rules.find_dynamic_sql and the d365 phase (XPP-SEC-SQLI)."""

from __future__ import annotations

import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.rules import find_dynamic_sql
from cia.d365.sample import write_synthetic_d365_repo
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]


# ----------------------------------------------------------------- unit
def test_find_dynamic_sql_positive_and_negative():
    # concatenation with a user-input source -> tainted
    r = find_dynamic_sql('void r(){ str s = "select * from T where k=\'" + this.ctrl.valueStr() + "\'"; stmt.executeQuery(s); }')
    assert r == [{"line": 1, "tainted": True, "sink": "executeQuery"}]

    # inline strFmt with args.parm -> tainted
    r = find_dynamic_sql('void r(){ conn.createStatement().executeQuery(strFmt("select * from T where id=%1", _args.parm())); }')
    assert r and r[0]["tainted"] is True

    # dynamic concatenation, no known source -> flagged but not tainted (pattern)
    r = find_dynamic_sql('void r(){ str q = "delete from T where id=" + recId; stmt.executeUpdate(q); }')
    assert r == [{"line": 1, "tainted": False, "sink": "executeUpdate"}]

    # safe: a plain string literal is not dynamic
    assert find_dynamic_sql('void r(){ stmt.executeQuery("select * from CustTable"); }') == []
    assert find_dynamic_sql('void r(){ str q = "select 1"; stmt.executeQuery(q); }') == []
    # comments / strings that merely contain "+" must not trip it
    assert find_dynamic_sql('void r(){ stmt.executeQuery("a + b"); /* x = y + z */ }') == []


# ----------------------------------------------------------------- pipeline
_SQLI_CLASS = """<?xml version="1.0" encoding="utf-8"?>
<AxClass xmlns:i="http://www.w3.org/2001/XMLSchema-instance">
\t<Name>CIAXSqlBuilder</Name>
\t<SourceCode>
\t\t<Declaration><![CDATA[
public class CIAXSqlBuilder extends RunBase
{
}
]]></Declaration>
\t\t<Methods>
\t\t\t<Method>
\t\t\t\t<Name>runUnsafe</Name>
\t\t\t\t<Source><![CDATA[
public void runUnsafe(Args _args)
{
    str sql;
    Statement stmt = conn.createStatement();
    sql = "select * from CustTable where AccountNum = '" + _args.parm() + "'";
    stmt.executeQuery(sql);
}
]]></Source>
\t\t\t</Method>
\t\t\t<Method>
\t\t\t\t<Name>runSafe</Name>
\t\t\t\t<Source><![CDATA[
public void runSafe()
{
    Statement stmt = conn.createStatement();
    stmt.executeQuery("select * from CustTable");
}
]]></Source>
\t\t\t</Method>
\t\t</Methods>
\t</SourceCode>
</AxClass>
"""


def _repo_zip_with_sqli(tmp_path: Path) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    axclass_dir = next(p for p in root.rglob("AxClass") if p.is_dir())
    (axclass_dir / "CIAXSqlBuilder.xml").write_text(_SQLI_CLASS, encoding="utf-8")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def test_pipeline_flags_xpp_sql_injection(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_repo_zip_with_sqli(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        sqli = [d for d in s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars()
                if d.rule_id == "XPP-SEC-SQLI"]
    assert len(sqli) == 1, [(d.artifact_name, d.message) for d in sqli]  # only the unsafe method, not runSafe
    d = sqli[0]
    assert d.severity == "high" and "CIAXSqlBuilder" in (d.artifact_name or "")
    assert "user input reaches dynamic SQL" in d.message  # args.parm() is a known source -> data-flow (tainted)
