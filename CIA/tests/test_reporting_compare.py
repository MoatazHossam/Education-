"""Run comparison tests (synthetic data)."""

from __future__ import annotations

import json

from sqlalchemy import delete, select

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

    paths = compare_runs_to_files(cia_home, run_a, run_b)
    assert {p.suffix for p in paths} == {".json", ".html"}
    data = json.loads(paths[0].read_text(encoding="utf-8"))
    assert data["findings"]["security"]["new_count"] == 1
    html = paths[1].read_text(encoding="utf-8")
    assert run_a in html and run_b in html
    assert XSS_NAME not in html  # autoescaped
