"""Run comparison tests (synthetic data)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy import delete, select

from cia.d365.sample import _field, _table, write_synthetic_d365_repo
from cia.database.models import Dependency, Project, SecurityFinding
from cia.database.session import session_scope
from cia.reporting.compare import compare_runs, compare_runs_to_files
from tests.test_reporting import XSS_NAME, build_populated_run


def test_compare_runs_finds_added_and_resolved(cia_home, tmp_path):
    run_a = build_populated_run(cia_home, tmp_path / "a", name="v1.zip")
    run_b = build_populated_run(cia_home, tmp_path / "b", name="v2.zip", variant=1)
    with session_scope(cia_home.database_path) as s:
        # In B the low-severity finding was fixed and a new one appeared; one dependency was upgraded.
        s.execute(delete(SecurityFinding).where(SecurityFinding.run_id == run_b, SecurityFinding.fingerprint == "fp-low-1"))
        web = s.execute(select(Project).where(Project.run_id == run_b, Project.root_path == "portfolio/webapp")).scalar_one()
        s.add(SecurityFinding(run_id=run_b, project_id=web.id, path="portfolio/webapp/src/extra.js", line=1, rule_id="CIA-NEW",
                              category="injection", finding_class="vulnerability", severity="high", confidence="medium",
                              verification_status="potential_vulnerability", title="New issue", scanner="cia", fingerprint="fp-new-1"))
        dep = s.execute(select(Dependency).where(Dependency.run_id == run_b, Dependency.name == "requests")).scalar_one()
        dep.resolved_version = "2.32.3"
    with session_scope(cia_home.database_path) as s:
        c = compare_runs(s, run_a, run_b)
    sec = c["findings"]["security"]
    assert sec["new_count"] == 1 and sec["new"][0]["rule_id"] == "CIA-NEW"
    assert sec["resolved_count"] == 1 and sec["resolved"][0]["rule_id"] == "CIA-HTTP-NOAUTH"
    assert sec["unchanged_count"] == 1
    assert c["projects"]["added"] == [] and c["projects"]["removed"] == []
    assert any(p["root_path"] == "portfolio/webapp" for p in c["projects"]["changed"])  # one more file
    assert any(d["name"] == "requests" and d["b"] == ["2.32.3"] for d in c["dependencies"]["version_changed"])
    js = next(x for x in c["languages"] if x["language"] == "JavaScript")
    assert js["files_b"] == js["files_a"] + 1
    assert c["coverage"]["files_discovered"]["delta"] == 1
    assert c["same_archive"] is False
    assert c["d365"] is None and "d365" not in c["findings"]  # no D365 metadata: earlier output unchanged
    # portfolio risk trend: B swapped a low finding for a high one, so its risk index is higher (worsened)
    assert set(c["risk"]) == {"a", "b", "index_delta", "direction"}
    assert c["risk"]["index_delta"] == round(c["risk"]["b"]["portfolio_risk_index"] - c["risk"]["a"]["portfolio_risk_index"], 1)
    assert c["risk"]["b"]["portfolio_risk_index"] > c["risk"]["a"]["portfolio_risk_index"] and c["risk"]["direction"] == "worsened"

    paths = compare_runs_to_files(cia_home, run_a, run_b)
    assert {p.suffix for p in paths} == {".json", ".html"}
    data = json.loads(paths[0].read_text(encoding="utf-8"))
    assert data["findings"]["security"]["new_count"] == 1
    html = paths[1].read_text(encoding="utf-8")
    assert run_a in html and run_b in html
    assert XSS_NAME not in html  # autoescaped


def _d365_zip(root: Path, zpath: Path) -> Path:
    zpath.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                z.write(p, "portfolio/" + p.relative_to(root).as_posix())
    return zpath


def test_compare_includes_d365_findings_and_elements(cia_home, run_pipeline_for, tmp_path):
    phases = ["validation", "extraction", "inventory", "discovery", "d365"]
    run_a = run_pipeline_for(_d365_zip(write_synthetic_d365_repo(tmp_path / "a" / "CIAXDynamics").parent, tmp_path / "in" / "a.zip"), phases=phases)
    # version B: the orphan report was removed (RPT-001 resolved), a table without any unique index was added (MD-TBL-001 new)
    repo_b = write_synthetic_d365_repo(tmp_path / "b" / "CIAXDynamics")
    (repo_b / "Metadata/CIAXCore/CIAXCore/AxReport/CIAXOrphanReport.xml").unlink()
    table = _table("CIAXAuditTrail", _field("Note", "String", edt="Notes"), group="Group", cache="Found")
    table = table.replace("\t<TableGroup>", "\t<CreateRecIdIndex>No</CreateRecIdIndex>\n\t<TableGroup>", 1)
    (repo_b / "Metadata/CIAXCore/CIAXCore/AxTable/CIAXAuditTrail.xml").write_text(table, encoding="utf-8")
    run_b = run_pipeline_for(_d365_zip(repo_b.parent, tmp_path / "in" / "b.zip"), phases=phases)

    with session_scope(cia_home.database_path) as s:
        c = compare_runs(s, run_a, run_b)
    d = c["d365"]
    assert d["available"] == {"a": True, "b": True}
    assert d["elements"]["delta"] == 0 and d["elements"]["a"] > 40  # one element removed, one added
    assert d["models"]["delta"] == 0
    f = c["findings"]["d365"]
    assert [x["rule_id"] for x in f["new"]] == ["MD-TBL-001"] and f["new"][0]["artifact"] == "CIAXAuditTrail"
    assert "RPT-001" in {x["rule_id"] for x in f["resolved"]}
    assert f["unchanged_count"] == f["count_a"] - f["resolved_count"] and f["count_b"] == f["unchanged_count"] + f["new_count"]
    by_rule = {r["rule_id"]: r for r in d["by_rule"]}
    assert by_rule["MD-TBL-001"] == {"rule_id": "MD-TBL-001", "a": 0, "b": 1, "delta": 1}
    assert by_rule["RPT-001"]["delta"] == -1
    assert all(r["delta"] == 0 for k, r in by_rule.items() if k not in ("MD-TBL-001", "RPT-001", "RPT-003", "RPT-004"))

    paths = compare_runs_to_files(cia_home, run_a, run_b)
    data = json.loads(paths[0].read_text(encoding="utf-8"))
    assert data["d365"]["elements"]["b"] == d["elements"]["b"] and data["findings"]["d365"]["new_count"] == 1
    html = paths[1].read_text(encoding="utf-8")
    assert "Dynamics 365 F&amp;O" in html and "D365 findings" in html and "MD-TBL-001" in html
