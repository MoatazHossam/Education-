"""Architecture synthesis, cross-project intelligence and the AI layer (no network is ever used)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from cia.architecture import diagrams as D
from cia.architecture.catalog import lookup
from cia.core.errors import CIAError
from cia.database.models import (
    AIAnalysis,
    Component,
    Dependency,
    DuplicateCandidate,
    FileRecord,
    ImportRecord,
    Insight,
    Project,
    ProjectSimilarity,
    Recommendation,
    SecurityFinding,
)
from cia.database.session import session_scope
from cia.services.context import PipelineContext
from cia.similarity.signature import compute_signature, estimate_jaccard

BASE = ["validation", "extraction", "inventory", "discovery"]


def _ctx(settings, run_id):
    return PipelineContext(settings, run_id)


def _project(settings, run_id, root):
    with session_scope(settings.database_path) as s:
        return s.execute(select(Project).where(Project.run_id == run_id, Project.root_path == root)).scalar_one()


def _file_id(settings, run_id, rel):
    with session_scope(settings.database_path) as s:
        return s.execute(select(FileRecord.id).where(FileRecord.run_id == run_id, FileRecord.rel_path == rel)).scalar_one()


# ---------------------------------------------------------------- unit level
def test_signature_similarity():
    base = "\n".join(f"def f{i}(x):\n    return x * {i} + compute(x, {i})" for i in range(60))
    a, na = compute_signature(base)
    b, _ = compute_signature(base.replace("f59", "g59"))
    c, _ = compute_signature("\n".join(f"class K{i}: pass  # {i * 7}" for i in range(200)))
    assert a and b and c and na > 30
    assert estimate_jaccard(a, b) >= 0.8
    assert estimate_jaccard(a, c) < 0.3
    assert compute_signature("x = 1")[0] is None  # too small to compare


def test_catalog_lookup():
    assert lookup("Flask") == ("web_framework", "Flask")
    assert lookup("Microsoft.AspNetCore.Mvc")[1] == "ASP.NET Core"
    assert lookup("org.springframework.boot:spring-boot-starter-security")[0] == "auth"
    assert lookup("django.db.models")[1] == "Django ORM"
    assert lookup("left-pad") is None


def test_mermaid_sanitisation():
    txt = D.context_diagram('evil"]; click x', True, [("PostgreSQL", True)], [("api.example.com", False)], [], [])
    assert '"]; click' not in txt and "-.->" in txt and "-->" in txt
    er = D.er_diagram({"orders": [{"name": "id", "type": "BIGINT", "pk": True}]}, [("orders", "customers", "customer_id")])
    assert "erDiagram" in er and "customers ||--o{ orders" in er


# ---------------------------------------------------------------- architecture phase on seeded data
def _seed_python_project(cia_home, run_pipeline_for, make_zip):
    files = {
        "svc/pyproject.toml": '[project]\nname = "svc"\n',
        "svc/svc/controllers/api.py": "from svc.services import orders\n",
        "svc/svc/services/orders.py": "from svc.models import order\n",
        "svc/svc/models/order.py": "from svc.controllers import api\n",
        "svc/svc/main.py": "import flask\n",
        "svc/db/schema.sql": "CREATE TABLE a(id int);",
    }
    rid = run_pipeline_for(make_zip(files), phases=BASE)
    p = _project(cia_home, rid, "svc")
    ids = {k: _file_id(cia_home, rid, k) for k in files}
    with session_scope(cia_home.database_path) as s:
        def imp(path, module, line=1):
            s.add(ImportRecord(run_id=rid, project_id=p.id, file_id=ids[path], module=module, line=line))
        imp("svc/svc/controllers/api.py", "svc.services.orders")
        imp("svc/svc/services/orders.py", "svc.models.order")
        imp("svc/svc/models/order.py", "svc.controllers.api", 3)
        imp("svc/svc/main.py", "flask")
        s.add(Dependency(run_id=rid, project_id=p.id, ecosystem="pypi", name="flask", version_spec="==2.0.1", manifest_path="svc/pyproject.toml", line=3))
        s.add(Dependency(run_id=rid, project_id=p.id, ecosystem="pypi", name="psycopg2", version_spec=None, manifest_path="svc/pyproject.toml", line=4))
        s.add(Component(run_id=rid, project_id=p.id, file_id=ids["svc/svc/controllers/api.py"], kind="endpoint", name="GET /api/orders", line=5,
                        metadata_json=json.dumps({"method": "GET", "path": "/api/orders"})))
        s.add(Component(run_id=rid, project_id=p.id, file_id=ids["svc/svc/main.py"], kind="entry_point", name="__main__", line=9))
        s.add(Component(run_id=rid, project_id=p.id, file_id=ids["svc/svc/services/orders.py"], kind="integration", name="payments.example.com", line=7,
                        metadata_json=json.dumps({"host": "payments.example.com"})))
        s.add(Component(run_id=rid, project_id=p.id, file_id=ids["svc/db/schema.sql"], kind="db_table", name="orders", line=1,
                        metadata_json=json.dumps({"columns": [{"name": "id", "type": "BIGINT", "pk": True}, {"name": "customer_id", "type": "BIGINT"}]})))
        s.add(Component(run_id=rid, project_id=p.id, file_id=ids["svc/db/schema.sql"], kind="db_table", name="customers", line=5,
                        metadata_json=json.dumps({"columns": ["id", "name"]})))
        s.add(Component(run_id=rid, project_id=p.id, file_id=ids["svc/db/schema.sql"], kind="db_relation", name="orders->customers", line=3,
                        metadata_json=json.dumps({"from_table": "orders", "to_table": "customers", "columns": ["customer_id"]})))
    return rid, p


def test_architecture_phase(cia_home, run_pipeline_for, make_zip):
    from cia.architecture.phase import run_architecture

    rid, p = _seed_python_project(cia_home, run_pipeline_for, make_zip)
    run_architecture(_ctx(cia_home, rid))
    with session_scope(cia_home.database_path) as s:
        proj = s.get(Project, p.id)
        arch = json.loads(proj.architecture_json)
        insights = s.execute(select(Insight).where(Insight.run_id == rid, Insight.project_id == p.id)).scalars().all()
        imps = {i.module: i for i in s.execute(select(ImportRecord).where(ImportRecord.run_id == rid)).scalars()}
    # import resolution: internal vs external
    assert imps["flask"].is_external is True
    assert imps["svc.models.order"].is_external is False and imps["svc.models.order"].resolved_file_id
    # module graph + layer violation (models -> controllers)
    edges = {(e["from"], e["to"]) for e in arch["module_edges"]}
    assert any("models" in a and "controllers" in b for a, b in edges)
    assert arch["layer_violations"], arch
    assert "Flask" in arch["frameworks"]["web_framework"] and "PostgreSQL" in arch["databases"]
    assert arch["endpoint_count"] == 1
    for name in ("system_context", "component", "module_dependency", "api_integration", "database"):
        assert name in arch["diagrams"], name
    assert "erDiagram" in arch["diagrams"]["database"]["mermaid"]
    cats = {i.category: i for i in insights}
    assert cats["architecture_style"].basis == "hypothesis"
    assert cats["technology:web_framework"].basis == "observed"
    assert json.loads(cats["technology:web_framework"].evidence_json)[0]["path"] == "svc/pyproject.toml"
    assert "dependency_direction" in cats


# ---------------------------------------------------------------- cross-project phase
def test_cross_project_similarity_and_shared_components(cia_home, run_pipeline_for, make_zip):
    from cia.similarity.phase import run_cross_project

    shared = {f"lib/util_{i}.py": f"def helper_{i}(value):\n    result = value * {i}\n    return result + {i}\n" * 3 for i in range(4)}
    core = {f"app/mod_{i}.py": "\n".join(f"def fn_{i}_{j}(x):\n    return x + {j}" for j in range(15)) for i in range(6)}
    files = {}
    for proj in ("alpha", "alpha-v2"):
        files[f"pf/{proj}/package.json"] = json.dumps({"name": proj})
        for k, v in {**shared, **core}.items():
            files[f"pf/{proj}/{k}"] = v
    files["pf/alpha-v2/app/mod_5.py"] = "def changed():\n    return 'v2'\n" * 5
    files["pf/other/package.json"] = json.dumps({"name": "other"})
    for k, v in shared.items():
        files[f"pf/other/{k}"] = v
    files["pf/other/main.py"] = "print('other project')\n" * 10
    rid = run_pipeline_for(make_zip(files), phases=BASE)
    run_cross_project(_ctx(cia_home, rid))
    with session_scope(cia_home.database_path) as s:
        projects = {p.id: p.name for p in s.execute(select(Project).where(Project.run_id == rid)).scalars()}
        sims = s.execute(select(ProjectSimilarity).where(ProjectSimilarity.run_id == rid)).scalars().all()
        dups = s.execute(select(DuplicateCandidate).where(DuplicateCandidate.run_id == rid)).scalars().all()
        recs = s.execute(select(Recommendation).where(Recommendation.run_id == rid)).scalars().all()
    pair = next(x for x in sims if {projects[x.project_a_id], projects[x.project_b_id]} == {"alpha", "alpha-v2"})
    assert pair.content_jaccard >= 0.8 and pair.classification in ("near-identical copies", "likely versions of the same product")
    other = [x for x in sims if "other" in {projects[x.project_a_id], projects[x.project_b_id]}]
    assert all(x.classification not in ("near-identical copies", "likely versions of the same product") for x in other)
    kinds = {d.kind for d in dups}
    assert {"exact_file_group", "shared_component", "similar_project"} <= kinds
    shared_c = [d for d in dups if d.kind == "shared_component"]
    assert any(d.left_ref.endswith("/lib") and d.member_count >= 3 for d in shared_c)
    assert any(r.category == "consolidation" for r in recs)
    assert any(r.category == "reuse" for r in recs)


def test_name_alone_never_makes_duplicates(cia_home, run_pipeline_for, make_zip):
    from cia.similarity.phase import run_cross_project

    files = {
        "pf/billing/package.json": '{"name": "billing"}',
        "pf/billing/a.js": "\n".join(f"function a{i}() {{ return {i}; }}" for i in range(40)),
        "pf/billing-v2/package.json": '{"name": "billing-v2"}',
        "pf/billing-v2/b.js": "\n".join(f"const totally_{i} = 'different {i * 13}';" for i in range(40)),
    }
    rid = run_pipeline_for(make_zip(files), phases=BASE)
    run_cross_project(_ctx(cia_home, rid))
    with session_scope(cia_home.database_path) as s:
        dups = s.execute(select(DuplicateCandidate).where(DuplicateCandidate.run_id == rid, DuplicateCandidate.kind == "similar_project")).scalars().all()
    assert dups == []


# ---------------------------------------------------------------- AI layer
def _ai_run(cia_home, run_pipeline_for, make_zip):
    pw = "Pa" + "ss" + "Word" + "-12345"
    files = {
        "svc/package.json": '{"name": "svc", "description": "Demo service"}',
        "svc/README.md": "# svc\n\nDemo service for tests.\n",
        "svc/server.js": "const express = require('express');\napp.listen(3000);\n",
        "svc/config/app_settings.js": f"module.exports = {{ password: '{pw}' }};\n",
        "svc/.env": f"DB_PASSWORD={pw}\n",
    }
    rid = run_pipeline_for(make_zip(files), phases=BASE)
    p = _project(cia_home, rid, "svc")
    with session_scope(cia_home.database_path) as s:
        s.add(Component(run_id=rid, project_id=p.id, file_id=_file_id(cia_home, rid, "svc/server.js"), kind="entry_point", name="server.listen", line=2))
        s.add(Component(run_id=rid, project_id=p.id, file_id=_file_id(cia_home, rid, "svc/config/app_settings.js"), kind="entry_point", name="x", line=1))
        s.add(SecurityFinding(run_id=rid, project_id=p.id, file_id=_file_id(cia_home, rid, "svc/config/app_settings.js"), path="svc/config/app_settings.js",
                              line=1, rule_id="T", category="secret", finding_class="secret", severity="high", confidence="high",
                              verification_status="potential_vulnerability", title="Hard-coded password", scanner="cia", evidence="password: [REDACTED]"))
    return rid, p, pw


def test_ai_packets_are_local_and_exclude_secrets(cia_home, run_pipeline_for, make_zip):
    from cia.ai.packets import build_all_packets
    from cia.ai.phase import run_ai_analysis

    rid, p, pw = _ai_run(cia_home, run_pipeline_for, make_zip)
    run_ai_analysis(_ctx(cia_home, rid))
    out = build_all_packets(cia_home, rid)
    guide = (out / "CLAUDE_ANALYSIS_GUIDE.md").read_text(encoding="utf-8")
    assert "Never invent files" in guide and rid in guide
    pk_files = list((out / "packets").glob("*.json"))
    assert pk_files
    blob = "".join(f.read_text(encoding="utf-8") for f in (out / "packets").iterdir())
    assert pw not in blob
    pk = json.loads(pk_files[0].read_text(encoding="utf-8"))
    sent = {e["path"] for e in pk["excerpts"]}
    excluded = {e["path"]: e["reason"] for e in pk["excluded_from_packet"]}
    assert "svc/server.js" in sent and "svc/README.md" in sent
    assert "svc/config/app_settings.js" not in sent and "secret finding" in excluded["svc/config/app_settings.js"]
    for e in pk["excerpts"]:
        assert e["start_line"] >= 1 and e["end_line"] >= e["start_line"]
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(select(AIAnalysis).where(AIAnalysis.run_id == rid)).scalars().all()
    assert rows and all(r.chars_sent == 0 and r.status == "packet_ready" for r in rows)


def test_ai_send_is_gated(cia_home, run_pipeline_for, make_zip, monkeypatch):
    from cia.ai import providers
    from cia.ai.service import disclose, send_project

    rid, p, pw = _ai_run(cia_home, run_pipeline_for, make_zip)
    # disabled by default -> refuses, nothing sent
    with pytest.raises(CIAError):
        send_project(cia_home, rid, p.uid, user_confirmed=True)
    cia_home.ai.enabled = True
    cia_home.ai.provider = "anthropic"
    with pytest.raises(CIAError):
        send_project(cia_home, rid, p.uid, user_confirmed=False)  # confirmation required
    info = disclose(cia_home, rid, p.uid)
    assert "svc/server.js" in info["text"] and "NOT SENT: svc/config/app_settings.js" in info["text"]

    captured = {}

    class FakeProvider(providers.AIProvider):
        name = "fake"

        def availability(self):
            return True, "fake"

        def destination(self):
            return "https://fake.invalid"

        def analyze(self, system, content):
            captured["content"] = content
            return providers.AIResult(ok=True, text="Observation: svc/server.js:2 starts a server.", model="fake-model", stop_reason="end_turn")

    monkeypatch.setattr("cia.ai.service.get_provider", lambda s: FakeProvider(s))
    res = send_project(cia_home, rid, p.uid, user_confirmed=True)
    assert res["ok"] and Path(res["response_path"]).exists()
    assert pw not in captured["content"]
    with session_scope(cia_home.database_path) as s:
        rec = s.execute(select(AIAnalysis).where(AIAnalysis.run_id == rid, AIAnalysis.status == "completed")).scalar_one()
        ins = s.execute(select(Insight).where(Insight.run_id == rid, Insight.category == "ai_review")).scalar_one()
    assert rec.user_confirmed and rec.chars_sent > 0 and rec.request_sha256
    assert ins.basis == "ai_interpretation"
    audit = (Path(cia_home.logs_dir) / "ai_audit.jsonl").read_text(encoding="utf-8")
    assert '"event": "sent"' in audit and '"event": "completed"' in audit and pw not in audit


def test_anthropic_provider_reports_missing_sdk_or_key(cia_home, monkeypatch):
    from cia.ai.providers import AnthropicProvider, get_provider

    assert get_provider(cia_home).name == "none"
    cia_home.ai.enabled = True
    cia_home.ai.provider = "anthropic"
    cia_home.ai.api_key_env = "CIA_TEST_UNSET_KEY_VAR"
    monkeypatch.delenv("CIA_TEST_UNSET_KEY_VAR", raising=False)
    ok, why = AnthropicProvider(cia_home).availability()
    assert not ok and ("not installed" in why or "not set" in why)


def test_resolve_import_when_root_dir_is_the_package():
    """Absolute imports resolve when the project root directory is itself the top-level package
    (the archive's top folder == the importable package, so the import repeats the root's leaf)."""
    from collections import defaultdict

    from cia.architecture.phase import ProjectArch

    arch = object.__new__(ProjectArch)
    arch.root = "pkg"
    paths = {"pkg/app.py": 3, "pkg/db.py": 4, "pkg/utils.py": 5, "pkg/__init__.py": 6}
    lower = {k.lower(): v for k, v in paths.items()}
    suffix: dict[str, list[int]] = defaultdict(list)
    for p, fid in paths.items():
        suffix[p.rsplit("/", 1)[-1].lower()].append(fid)

    assert arch.resolve_import("pkg/app.py", "Python", "pkg.db", False, paths, lower, suffix, set()) == 4
    assert arch.resolve_import("pkg/db.py", "Python", "pkg.utils", False, paths, lower, suffix, set()) == 5
    # a genuinely third-party import still stays external (None)
    assert arch.resolve_import("pkg/db.py", "Python", "os", False, paths, lower, suffix, set()) is None
