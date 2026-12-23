"""Comparison between two analysis runs (e.g. two versions of the same portfolio archive)."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from jinja2 import Environment, select_autoescape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cia.core.config import CIASettings
from cia.core.coverage import compute_coverage
from cia.database.models import AnalysisRun, Dependency, Project, ProjectLanguage, QualityFinding, Report, SecurityFinding
from cia.database.models_d365 import D365Diagnostic, D365Element, D365Model
from cia.database.session import init_db, session_scope
from cia.reporting.common import fmt_dt, safe_filename
from cia.security.phase import portfolio_risk

COV_KEYS = [
    "files_discovered", "files_inventoried", "inventory_coverage_pct", "eligible_files", "fully_analyzed", "partially_analyzed",
    "metadata_only", "excluded", "failed", "pending", "content_analysis_coverage_pct", "content_analysis_coverage_incl_partial_pct",
]


def _fp(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:32]


def _identity(session: Session, run_id: str) -> dict[str, Any]:
    r = session.get(AnalysisRun, run_id)
    if r is None:
        raise ValueError(f"unknown run {run_id}")
    return {"analysis_id": r.id, "archive_filename": r.source_filename, "archive_sha256": r.source_sha256, "status": r.status,
            "started_at": fmt_dt(r.started_at), "finished_at": fmt_dt(r.finished_at), "label": r.label}


def _projects(session: Session, run_id: str) -> list[dict[str, Any]]:
    rows = session.execute(select(Project).where(Project.run_id == run_id)).scalars().all()
    sec = defaultdict(int)
    for pid, n in session.execute(select(SecurityFinding.project_id, func.count(SecurityFinding.id)).where(SecurityFinding.run_id == run_id).group_by(SecurityFinding.project_id)):
        sec[pid] = n
    return [{"id": p.id, "uid": p.uid, "name": p.name, "root_path": p.root_path, "kind": p.kind, "file_count": p.file_count,
             "code_lines": p.code_lines, "total_lines": p.total_lines, "security_findings": sec.get(p.id, 0)} for p in rows]


def _match_projects(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> tuple[list[tuple[dict, dict]], list[dict], list[dict]]:
    matched: list[tuple[dict, dict]] = []
    b_by_root = {p["root_path"]: p for p in b}
    used_b: set[int] = set()
    rest_a = []
    for p in a:
        q = b_by_root.get(p["root_path"])
        if q is not None and q["id"] not in used_b:
            matched.append((p, q))
            used_b.add(q["id"])
        else:
            rest_a.append(p)
    b_by_name: dict[str, list[dict]] = defaultdict(list)
    for q in b:
        if q["id"] not in used_b:
            b_by_name[q["name"].lower()].append(q)
    removed = []
    for p in rest_a:
        cands = b_by_name.get(p["name"].lower()) or []
        if cands:
            q = cands.pop(0)
            matched.append((p, q))
            used_b.add(q["id"])
        else:
            removed.append(p)
    added = [q for q in b if q["id"] not in used_b]
    return matched, added, removed


def _finding_sets(session: Session, model: Any, run_id: str, puid: dict[int, str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    is_sec = model is SecurityFinding
    for f in session.execute(select(model).where(model.run_id == run_id)).scalars():
        key = f.fingerprint or _fp(f.rule_id, f.path, f.line)
        out[key] = {
            "uid": f.uid, "rule_id": f.rule_id, "path": f.path, "line": f.line, "severity": f.severity,
            "title": f.title if is_sec else f.message, "project_uid": puid.get(f.project_id, ""),
        }
    return out


def _d365_sets(session: Session, run_id: str, puid: dict[int, str]) -> dict[str, dict[str, Any]]:
    """D365 diagnostics keyed by their fingerprint (rule, element, path, line, message: stable across runs of the same code)."""
    out: dict[str, dict[str, Any]] = {}
    for d in session.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars():
        key = d.fingerprint or _fp(d.rule_id, d.artifact_name, d.path, d.line, d.message)
        out[key] = {"uid": d.uid, "rule_id": d.rule_id, "path": d.path, "line": d.line, "severity": d.severity, "title": d.message,
                    "project_uid": puid.get(d.project_id, "") if d.project_id else "", "source": d.source, "artifact": d.artifact_name}
    return out


def _count(session: Session, model: Any, run_id: str) -> int:
    return int(session.execute(select(func.count(model.id)).where(model.run_id == run_id)).scalar_one())


def _diff_findings(fa: dict[str, dict[str, Any]], fb: dict[str, dict[str, Any]], list_cap: int) -> dict[str, Any]:
    new = [fb[k] for k in fb.keys() - fa.keys()]
    resolved = [fa[k] for k in fa.keys() - fb.keys()]
    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    new.sort(key=lambda x: (sev_rank.get(x["severity"], 5), x["path"] or ""))
    resolved.sort(key=lambda x: (sev_rank.get(x["severity"], 5), x["path"] or ""))
    return {"count_a": len(fa), "count_b": len(fb), "new_count": len(new), "resolved_count": len(resolved),
            "unchanged_count": len(fa.keys() & fb.keys()), "new": new[:list_cap], "resolved": resolved[:list_cap]}


def _deps(session: Session, run_id: str) -> dict[tuple[str, str], set[str]]:
    out: dict[tuple[str, str], set[str]] = defaultdict(set)
    for eco, name, spec, res in session.execute(
        select(Dependency.ecosystem, Dependency.name, Dependency.version_spec, Dependency.resolved_version).where(Dependency.run_id == run_id, Dependency.is_direct.is_(True))
    ):
        out[(eco, name)].add(res or spec or "*")
    return out


def _langs(session: Session, run_id: str) -> dict[str, dict[str, int]]:
    return {
        lang: {"files": int(f or 0), "code_lines": int(c or 0), "lines": int(lines or 0)}
        for lang, f, c, lines in session.execute(
            select(ProjectLanguage.language, func.sum(ProjectLanguage.file_count), func.sum(ProjectLanguage.code_lines), func.sum(ProjectLanguage.line_count))
            .where(ProjectLanguage.run_id == run_id).group_by(ProjectLanguage.language)
        )
    }


def _risk(session: Session, run_id: str) -> dict[str, Any]:
    rows = session.execute(select(SecurityFinding.severity, SecurityFinding.confidence, SecurityFinding.verification_status,
                                  SecurityFinding.finding_class, SecurityFinding.rule_id).where(SecurityFinding.run_id == run_id)).all()
    par = session.execute(select(func.count(func.distinct(SecurityFinding.project_id)))
                          .where(SecurityFinding.run_id == run_id, SecurityFinding.severity.in_(("critical", "high")))).scalar_one()
    return portfolio_risk(list(rows), int(par or 0))


def compare_runs(session: Session, run_a: str, run_b: str, list_cap: int = 2000) -> dict[str, Any]:
    ida, idb = _identity(session, run_a), _identity(session, run_b)
    cov_a, cov_b = compute_coverage(session, run_a), compute_coverage(session, run_b)
    coverage = {k: {"a": cov_a.get(k), "b": cov_b.get(k),
                    "delta": (cov_b.get(k) - cov_a.get(k)) if isinstance(cov_a.get(k), (int, float)) and isinstance(cov_b.get(k), (int, float)) else None}
                for k in COV_KEYS}
    coverage["complete"] = {"a": cov_a["complete"], "b": cov_b["complete"], "delta": None}
    pa, pb = _projects(session, run_a), _projects(session, run_b)
    matched, added, removed = _match_projects(pa, pb)
    changed = []
    for p, q in matched:
        diff = {k: {"a": p[k], "b": q[k]} for k in ("file_count", "code_lines", "total_lines", "security_findings", "kind") if p[k] != q[k]}
        if diff or p["name"] != q["name"]:
            changed.append({"a_uid": p["uid"], "b_uid": q["uid"], "name_a": p["name"], "name_b": q["name"], "root_path": q["root_path"], "changes": diff})
    puid_a = {p["id"]: p["uid"] for p in pa}
    puid_b = {p["id"]: p["uid"] for p in pb}
    findings: dict[str, Any] = {}
    for label, model in (("security", SecurityFinding), ("quality", QualityFinding)):
        findings[label] = _diff_findings(_finding_sets(session, model, run_a, puid_a), _finding_sets(session, model, run_b, puid_b), list_cap)
    # D365 F&O: only when at least one run has D365 metadata (portfolios without D365 keep the earlier output)
    el_a, el_b = _count(session, D365Element, run_a), _count(session, D365Element, run_b)
    d365: dict[str, Any] | None = None
    if el_a or el_b:
        da365, db365 = _d365_sets(session, run_a, puid_a), _d365_sets(session, run_b, puid_b)
        findings["d365"] = _diff_findings(da365, db365, list_cap)
        rules_a = Counter(x["rule_id"] for x in da365.values())
        rules_b = Counter(x["rule_id"] for x in db365.values())
        by_rule = [{"rule_id": r, "a": rules_a[r], "b": rules_b[r], "delta": rules_b[r] - rules_a[r]} for r in set(rules_a) | set(rules_b)]
        by_rule.sort(key=lambda x: (-abs(x["delta"]), x["rule_id"]))
        mo_a, mo_b = _count(session, D365Model, run_a), _count(session, D365Model, run_b)
        d365 = {"available": {"a": el_a > 0, "b": el_b > 0},
                "elements": {"a": el_a, "b": el_b, "delta": el_b - el_a},
                "models": {"a": mo_a, "b": mo_b, "delta": mo_b - mo_a},
                "by_rule": by_rule}
    da, db = _deps(session, run_a), _deps(session, run_b)
    dep_changes = {
        "added": [{"ecosystem": e, "name": n, "versions": sorted(db[(e, n)])} for e, n in sorted(db.keys() - da.keys())][:list_cap],
        "removed": [{"ecosystem": e, "name": n, "versions": sorted(da[(e, n)])} for e, n in sorted(da.keys() - db.keys())][:list_cap],
        "version_changed": [
            {"ecosystem": e, "name": n, "a": sorted(da[(e, n)]), "b": sorted(db[(e, n)])}
            for e, n in sorted(da.keys() & db.keys()) if da[(e, n)] != db[(e, n)]
        ][:list_cap],
    }
    la, lb = _langs(session, run_a), _langs(session, run_b)
    lang_delta = [
        {"language": lang, "code_lines_a": la.get(lang, {}).get("code_lines", 0), "code_lines_b": lb.get(lang, {}).get("code_lines", 0),
         "files_a": la.get(lang, {}).get("files", 0), "files_b": lb.get(lang, {}).get("files", 0),
         "code_lines_delta": lb.get(lang, {}).get("code_lines", 0) - la.get(lang, {}).get("code_lines", 0)}
        for lang in sorted(set(la) | set(lb))
    ]
    ra, rb = _risk(session, run_a), _risk(session, run_b)
    risk_delta = round(rb["portfolio_risk_index"] - ra["portfolio_risk_index"], 1)
    risk = {"a": ra, "b": rb, "index_delta": risk_delta,
            "direction": "worsened" if risk_delta > 0 else "improved" if risk_delta < 0 else "unchanged"}
    return {
        "schema": "cia-compare/1",
        "run_a": ida,
        "run_b": idb,
        "same_archive": bool(ida["archive_sha256"] and ida["archive_sha256"] == idb["archive_sha256"]),
        "risk": risk,
        "coverage": coverage,
        "projects": {
            "count_a": len(pa), "count_b": len(pb),
            "added": [{"uid": q["uid"], "name": q["name"], "root_path": q["root_path"], "kind": q["kind"]} for q in added],
            "removed": [{"uid": p["uid"], "name": p["name"], "root_path": p["root_path"], "kind": p["kind"]} for p in removed],
            "changed": changed,
            "unchanged": len(matched) - len(changed),
        },
        "findings": findings,
        "d365": d365,
        "dependencies": dep_changes,
        "languages": lang_delta,
        "method": "Projects matched by root path, then by name; findings matched by fingerprint (rule + path + line/secret fingerprint; "
                  "D365 findings: rule + element + path + line + message).",
    }


_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CIA run comparison</title><style>
body{font:14px/1.45 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;margin:0;background:#f5f7fa;color:#1d2430}
header{background:#1f3a5f;color:#fff;padding:14px 20px}main{padding:16px 20px;max-width:1300px;margin:auto}
.panel{background:#fff;border:1px solid #d9dee7;border-radius:8px;padding:12px;margin-bottom:14px;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{border-bottom:1px solid #d9dee7;padding:4px 6px;text-align:left;vertical-align:top}
.pos{color:#1e7b34}.neg{color:#b42318}</style></head><body>
<header><h1 style="margin:0;font-size:19px">CIA run comparison</h1>
<div style="font-size:12px">A: {{ c.run_a.analysis_id }} ({{ c.run_a.archive_filename }}) &rarr; B: {{ c.run_b.analysis_id }} ({{ c.run_b.archive_filename }})</div></header><main>
<div class="panel"><h2>Portfolio security risk (heuristic, 0-100)</h2>
<p>A: {{ c.risk.a.portfolio_risk_index }} ({{ c.risk.a.band }}) &rarr; B: {{ c.risk.b.portfolio_risk_index }} ({{ c.risk.b.band }}) &middot;
delta {{ '%+g'|format(c.risk.index_delta) }} &middot; <b>{{ c.risk.direction }}</b></p>
<p style="font-size:12px;color:#555">{{ c.risk.b.total_findings }} security finding(s), {{ c.risk.b.projects_at_risk }} project(s) with high+ findings. Not evidence of security; absence of findings does not mean secure.</p></div>
<div class="panel"><h2>Coverage</h2><table><tr><th>Metric</th><th>A</th><th>B</th><th>Delta</th></tr>
{% for k, v in c.coverage.items() %}<tr><td>{{ k }}</td><td>{{ v.a }}</td><td>{{ v.b }}</td><td>{{ v.delta if v.delta is not none else '' }}</td></tr>{% endfor %}</table></div>
<div class="panel"><h2>Projects</h2><p>A: {{ c.projects.count_a }} &middot; B: {{ c.projects.count_b }} &middot; added {{ c.projects.added|length }} &middot; removed {{ c.projects.removed|length }} &middot; changed {{ c.projects.changed|length }} &middot; unchanged {{ c.projects.unchanged }}</p>
<table><tr><th>Change</th><th>Project</th><th>Root</th><th>Details</th></tr>
{% for p in c.projects.added %}<tr><td class="pos">added</td><td>{{ p.uid }} {{ p.name }}</td><td>{{ p.root_path }}</td><td>{{ p.kind }}</td></tr>{% endfor %}
{% for p in c.projects.removed %}<tr><td class="neg">removed</td><td>{{ p.uid }} {{ p.name }}</td><td>{{ p.root_path }}</td><td>{{ p.kind }}</td></tr>{% endfor %}
{% for p in c.projects.changed %}<tr><td>changed</td><td>{{ p.a_uid }} &rarr; {{ p.b_uid }} {{ p.name_b }}</td><td>{{ p.root_path }}</td><td>{% for k, v in p.changes.items() %}{{ k }}: {{ v.a }} &rarr; {{ v.b }}; {% endfor %}</td></tr>{% endfor %}
</table></div>
{% if c.d365 %}<div class="panel"><h2>Dynamics 365 F&amp;O</h2>
<p>Elements: {{ c.d365.elements.a }} &rarr; {{ c.d365.elements.b }} ({{ '%+d'|format(c.d365.elements.delta) }}) &middot;
Models: {{ c.d365.models.a }} &rarr; {{ c.d365.models.b }} ({{ '%+d'|format(c.d365.models.delta) }})</p>
<table><tr><th>Rule</th><th>A</th><th>B</th><th>Delta</th></tr>
{% for r in c.d365.by_rule %}<tr><td>{{ r.rule_id }}</td><td>{{ r.a }}</td><td>{{ r.b }}</td>
<td class="{{ 'pos' if r.delta < 0 else ('neg' if r.delta > 0 else '') }}">{{ '%+d'|format(r.delta) if r.delta else '0' }}</td></tr>{% endfor %}</table></div>{% endif %}
{% for label, f in c.findings.items() %}<div class="panel"><h2>{{ 'D365' if label == 'd365' else label|capitalize }} findings</h2>
<p>A: {{ f.count_a }} &middot; B: {{ f.count_b }} &middot; <span class="neg">new {{ f.new_count }}</span> &middot; <span class="pos">resolved {{ f.resolved_count }}</span> &middot; unchanged {{ f.unchanged_count }}</p>
<table><tr><th>Status</th><th>Severity</th><th>Rule</th><th>Title</th><th>Evidence</th><th>Project</th></tr>
{% for x in f.new[:500] %}<tr><td class="neg">new</td><td>{{ x.severity }}</td><td>{{ x.rule_id }}</td><td>{{ x.title }}</td><td>{{ x.path }}{% if x.line %}:{{ x.line }}{% endif %}</td><td>{{ x.project_uid }}</td></tr>{% endfor %}
{% for x in f.resolved[:500] %}<tr><td class="pos">resolved</td><td>{{ x.severity }}</td><td>{{ x.rule_id }}</td><td>{{ x.title }}</td><td>{{ x.path }}{% if x.line %}:{{ x.line }}{% endif %}</td><td>{{ x.project_uid }}</td></tr>{% endfor %}
</table></div>{% endfor %}
<div class="panel"><h2>Dependencies (direct)</h2><table><tr><th>Change</th><th>Ecosystem</th><th>Name</th><th>Versions</th></tr>
{% for d in c.dependencies.added %}<tr><td class="pos">added</td><td>{{ d.ecosystem }}</td><td>{{ d.name }}</td><td>{{ d.versions|join(', ') }}</td></tr>{% endfor %}
{% for d in c.dependencies.removed %}<tr><td class="neg">removed</td><td>{{ d.ecosystem }}</td><td>{{ d.name }}</td><td>{{ d.versions|join(', ') }}</td></tr>{% endfor %}
{% for d in c.dependencies.version_changed %}<tr><td>version</td><td>{{ d.ecosystem }}</td><td>{{ d.name }}</td><td>{{ d.a|join(', ') }} &rarr; {{ d.b|join(', ') }}</td></tr>{% endfor %}
</table></div>
<div class="panel"><h2>Languages</h2><table><tr><th>Language</th><th>Files A</th><th>Files B</th><th>Code lines A</th><th>Code lines B</th><th>Delta</th></tr>
{% for l in c.languages %}<tr><td>{{ l.language }}</td><td>{{ l.files_a }}</td><td>{{ l.files_b }}</td><td>{{ l.code_lines_a }}</td><td>{{ l.code_lines_b }}</td><td>{{ l.code_lines_delta }}</td></tr>{% endfor %}
</table></div><p style="font-size:12px;color:#5b6575">{{ c.method }}</p></main></body></html>"""


def compare_runs_to_files(settings: CIASettings, run_a: str, run_b: str) -> list[Path]:
    init_db(settings.database_path)
    out_dir = settings.reports_dir / "compare"
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"compare_{safe_filename(run_a)}_vs_{safe_filename(run_b)}"
    with session_scope(settings.database_path) as session:
        data = compare_runs(session, run_a, run_b)
        jpath = out_dir / f"{base}.json"
        jpath.write_text(json.dumps(data, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
        env = Environment(autoescape=select_autoescape(default_for_string=True, default=True))
        hpath = out_dir / f"{base}.html"
        hpath.write_text(env.from_string(_HTML).render(c=data), encoding="utf-8")
        from cia.reporting.common import file_sha256

        from sqlalchemy import delete

        for kind, p in (("compare", jpath), ("compare", hpath)):
            session.execute(delete(Report).where(Report.run_id == run_b, Report.path == str(p)))
            session.add(Report(run_id=run_b, kind=kind, path=str(p), size_bytes=p.stat().st_size, sha256=file_sha256(p), status="ok",
                               coverage_complete=bool(data["coverage"]["complete"]["b"])))
    return [jpath, hpath]
