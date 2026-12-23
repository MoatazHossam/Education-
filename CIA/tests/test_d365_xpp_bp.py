"""X++ Best-Practice rules: leftover debug statements (XPP-BP-010) and hardcoded file paths (XPP-BP-011)."""

from __future__ import annotations

import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.sample import write_synthetic_d365_repo
from cia.d365.xpp import parse_code
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]


# ----------------------------------------------------------------- unit (parser)
def test_parser_detects_debug_statements_and_paths():
    cu = parse_code(
        'public class Foo{\n'
        '  public void bar(){\n'
        '    str p = @"C:\\temp\\out.txt";\n'
        '    print "x";\n'
        '    pause;\n'
        '  }\n'
        '  public void clean(){ str ok = "plain text"; }\n'
        '}\n'
    )
    kinds = [(s.kind, s.data.get("kind") or s.data.get("func")) for m in cu.all_methods() for s in m.statements
             if s.kind in ("debug", "literal")]
    assert ("debug", "print") in kinds and ("debug", "pause") in kinds
    assert ("literal", "path") in kinds
    # a plain text literal that is not a path/url/credential/company is not flagged
    assert not any(k == "literal" and v == "path" for (k, v) in
                   [(s.kind, s.data.get("kind")) for s in cu.all_methods()[1].statements])


def test_unc_and_plain_strings():
    assert any(s.data.get("kind") == "path" for s in parse_code('class F{ void m(){ str s = @"\\\\srv\\share\\f"; } }').all_methods()[0].statements)
    # a POSIX-looking string is intentionally not treated as a path (too many false positives)
    assert not any(s.data.get("kind") == "path" for s in parse_code('class F{ void m(){ str s = "/usr/local/x"; } }').all_methods()[0].statements)


# ----------------------------------------------------------------- pipeline
_BP_CLASS = """<?xml version="1.0" encoding="utf-8"?>
<AxClass xmlns:i="http://www.w3.org/2001/XMLSchema-instance">
\t<Name>CIAXHousekeeping</Name>
\t<SourceCode>
\t\t<Declaration><![CDATA[
public class CIAXHousekeeping
{
}
]]></Declaration>
\t\t<Methods>
\t\t\t<Method>
\t\t\t\t<Name>run</Name>
\t\t\t\t<Source><![CDATA[
public void run()
{
    str logFile;
    logFile = @"C:\\temp\\cia.log";
    print "trace";
    pause;
}
]]></Source>
\t\t\t</Method>
\t\t</Methods>
\t</SourceCode>
</AxClass>
"""


def _repo_zip_with_bp(tmp_path: Path) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    axclass_dir = next(p for p in root.rglob("AxClass") if p.is_dir())
    (axclass_dir / "CIAXHousekeeping.xml").write_text(_BP_CLASS, encoding="utf-8")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def test_pipeline_flags_bp_debug_and_path(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_repo_zip_with_bp(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        diags = [d for d in s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars()
                 if d.rule_id in ("XPP-BP-010", "XPP-BP-011") and "CIAXHousekeeping" in (d.artifact_name or "")]
    by_rule = {}
    for d in diags:
        by_rule.setdefault(d.rule_id, []).append(d)
    assert len(by_rule.get("XPP-BP-010", [])) == 2  # print + pause
    assert len(by_rule.get("XPP-BP-011", [])) == 1   # the C:\ path
    path_hit = by_rule["XPP-BP-011"][0]
    assert path_hit.severity == "medium" and "cia.log" in (path_hit.evidence or "")
