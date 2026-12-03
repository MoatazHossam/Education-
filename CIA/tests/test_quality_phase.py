"""Quality phase end-to-end on a synthetic archive (pipeline phases up to quality)."""

from __future__ import annotations

import json
import shutil

import pytest
from sqlalchemy import select

from cia.database.models import Dependency, FileRecord, Project, QualityFinding, ToolRun
from cia.database.session import session_scope
from cia.services.pipeline import run_pipeline
from cia.services.runs import create_run

UP_TO_ANALYSIS = ["validation", "extraction", "inventory", "discovery", "static_analysis"]

FILES = {
    "svc/pyproject.toml": '[project]\nname = "svc"\nversion = "0.1"\n',
    "svc/README.md": "# svc\n\nA synthetic service used only by the CIA test-suite to exercise quality analysis.\n" * 4,
    "svc/svc/app.py": (
        "import requests\nimport yaml\n\n\ndef used():\n    return 1\n\n\ndef orphan_helper():\n    return used()\n\n\n"
        "def big(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(20)) + "    return -1\n"
    ),
    "svc/svc/copy1.py": "def same_content_function_a():\n    return 'identical file content for duplication tests'\n",
    "svc/svc/copy2.py": "def same_content_function_a():\n    return 'identical file content for duplication tests'\n",
    "svc/svc/copy3.py": "def same_content_function_a():\n    return 'identical file content for duplication tests'\n",
    "web/package.json": '{"name": "web", "dependencies": {"express": "4.18.0", "left-pad": "1.3.0"}}',
    "web/src/server.js": "const express = require('express');\nconst app = express();\napp.get('/x', (q, r) => r.send('ok'));\napp.listen(3000);\n",
    "web/src/a.js": "export function a() { return 1 }\n",
    "web/src/b.js": "export function b() { return 2 }\n",
    "web/src/c.js": "export function c() { return 3 }\n",
    "web/src/d.js": "export function d() { return 4 }\n",
}


def _run(cia_home, make_zip, phases):
    run_id = create_run(cia_home, make_zip(FILES))
    run_pipeline(cia_home, run_id, only_phases=phases)
    return run_id


def _add_deps(cia_home, run_id):
    with session_scope(cia_home.database_path) as s:
        projects = {p.name: p.id for p in s.execute(select(Project).where(Project.run_id == run_id)).scalars()}
        rows = [("svc", "pypi", "requests"), ("svc", "pypi", "PyYAML"), ("svc", "pypi", "unused-lib"),
                ("web", "npm", "express"), ("web", "npm", "left-pad"), ("web", "npm", "@types/node")]
        for proj, eco, name in rows:
            s.add(Dependency(run_id=run_id, project_id=projects[proj], ecosystem=eco, name=name, is_direct=True, is_dev=False,
                             manifest_path=f"{proj}/{'pyproject.toml' if eco == 'pypi' else 'package.json'}", line=1))


def test_quality_phase_project_level(cia_home, make_zip):
    run_id = _run(cia_home, make_zip, UP_TO_ANALYSIS)
    _add_deps(cia_home, run_id)
    run_pipeline(cia_home, run_id, only_phases=["quality"])
    with session_scope(cia_home.database_path) as s:
        q = s.execute(select(QualityFinding).where(QualityFinding.run_id == run_id)).scalars().all()
        rules = {(f.rule_id, f.symbol or f.path) for f in q}
        projects = {p.name: p for p in s.execute(select(Project).where(Project.run_id == run_id)).scalars()}
        tools = {t.tool: t.status for t in s.execute(select(ToolRun).where(ToolRun.run_id == run_id)).scalars()}
        statuses = {f.rel_path: f.analysis_status for f in s.execute(select(FileRecord).where(FileRecord.run_id == run_id)).scalars()}
    assert all(v in ("analyzed", "metadata_only", "excluded") for v in statuses.values()), statuses
    assert ("QLT-HIGH-COMPLEXITY", "big") in rules
    assert ("PRJ-DEAD-CODE-CANDIDATE", "orphan_helper") in rules and ("PRJ-DEAD-CODE-CANDIDATE", "used") not in rules
    assert ("PRJ-UNUSED-DEPENDENCY-CANDIDATE", "unused-lib") in rules
    assert ("PRJ-UNUSED-DEPENDENCY-CANDIDATE", "PyYAML") not in rules and ("PRJ-UNUSED-DEPENDENCY-CANDIDATE", "requests") not in rules
    assert ("PRJ-UNUSED-DEPENDENCY-CANDIDATE", "left-pad") in rules and ("PRJ-UNUSED-DEPENDENCY-CANDIDATE", "@types/node") not in rules
    assert any(r[0] == "PRJ-EXACT-DUPLICATION" for r in rules)
    assert any(r[0] == "PRJ-NO-TESTS" for r in rules) and any(r[0] == "PRJ-NO-README" and r[1] == "web" for r in rules)
    svc = json.loads(projects["svc"].quality_json)
    assert 0 <= svc["quality_index"] <= 100 and "formula" in svc and svc["basis"].startswith("heuristic")
    assert svc["inputs"]["duplicate_files"] == 3 and svc["inputs"]["functions_over_high_complexity"] == 1
    assert tools == {"ruff": "disabled", "eslint": "disabled", "pylint": "disabled", "radon": "disabled"}
    heuristic = {f.rule_id for f in q if f.basis == "heuristic"}
    assert {"PRJ-DEAD-CODE-CANDIDATE", "PRJ-UNUSED-DEPENDENCY-CANDIDATE"} <= heuristic


def test_quality_phase_is_idempotent(cia_home, make_zip):
    run_id = _run(cia_home, make_zip, UP_TO_ANALYSIS + ["quality"])
    with session_scope(cia_home.database_path) as s:
        first = len(s.execute(select(QualityFinding.id).where(QualityFinding.run_id == run_id)).all())
    run_pipeline(cia_home, run_id, only_phases=["quality"])
    with session_scope(cia_home.database_path) as s:
        second = len(s.execute(select(QualityFinding.id).where(QualityFinding.run_id == run_id)).all())
    assert first == second > 0


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_ruff_integration_when_installed(cia_home, make_zip):
    cia_home.tools.enabled = True
    cia_home.tools.semgrep = cia_home.tools.gitleaks = cia_home.tools.trivy = cia_home.tools.syft = False
    run_id = _run(cia_home, make_zip, UP_TO_ANALYSIS + ["quality"])
    with session_scope(cia_home.database_path) as s:
        tool = {t.tool: t for t in s.execute(select(ToolRun).where(ToolRun.run_id == run_id)).scalars()}
        ruff = s.execute(select(QualityFinding).where(QualityFinding.run_id == run_id, QualityFinding.tool == "ruff")).scalars().all()
    assert tool["ruff"].status == "ok" and tool["ruff"].version
    assert any(f.rule_id == "ruff:F401" and f.path == "svc/svc/app.py" and f.file_id for f in ruff)
    assert tool["ruff"].findings_count == len(ruff)


@pytest.mark.skipif(shutil.which("eslint") is None, reason="eslint not installed")
def test_eslint_uses_cia_config_not_project_config(cia_home, make_zip):
    files = dict(FILES)
    files["web/src/e.js"] = "export function e(x) { return eval(x) }\n"
    files["web/eslint.config.js"] = "export default [{ rules: { 'no-eval': 'off' } }];\n"  # must be ignored
    cia_home.tools.enabled = True
    cia_home.tools.ruff = False
    run_id = create_run(cia_home, make_zip(files, name="eslint.zip"))
    run_pipeline(cia_home, run_id, only_phases=UP_TO_ANALYSIS + ["quality"])
    with session_scope(cia_home.database_path) as s:
        es = s.execute(select(QualityFinding).where(QualityFinding.run_id == run_id, QualityFinding.tool == "eslint")).scalars().all()
        tool = s.execute(select(ToolRun).where(ToolRun.run_id == run_id, ToolRun.tool == "eslint")).scalars().first()
    assert tool.status == "ok"
    assert any(f.rule_id == "eslint:no-eval" and f.path == "web/src/e.js" for f in es)
