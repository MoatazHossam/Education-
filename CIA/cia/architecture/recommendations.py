"""Deterministic, evidence-linked recommendations (basis = recommendation).

Priorities: 1 = act now (exposed credentials, critical vulnerabilities), 2 = plan soon, 3 = improve,
4 = housekeeping. Effort is a rough heuristic (S/M/L) and labelled as such in reports.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select

from cia.core.coverage import compute_coverage
from cia.database.models import DuplicateCandidate, Project, QualityFinding, Recommendation, SecurityFinding
from cia.services.context import PipelineContext


def generate_recommendations(ctx: PipelineContext) -> int:
    recs: list[dict[str, Any]] = []

    def add(priority: int, category: str, title: str, rationale: str, evidence: list[Any], project_id: int | None = None, effort: str | None = None) -> None:
        recs.append({"run_id": ctx.run_id, "project_id": project_id, "priority": priority, "category": category, "title": title[:500],
                     "rationale": rationale[:3000], "evidence_json": json.dumps(evidence[:25], default=str), "effort": effort, "source": "cia-rules"})

    with ctx.session() as s:
        projects = {p.id: p for p in s.execute(select(Project).where(Project.run_id == ctx.run_id)).scalars()}
        sec = s.execute(
            select(SecurityFinding.project_id, SecurityFinding.finding_class, SecurityFinding.severity, SecurityFinding.uid, SecurityFinding.path,
                   SecurityFinding.line, SecurityFinding.rule_id, SecurityFinding.title, SecurityFinding.verification_status)
            .where(SecurityFinding.run_id == ctx.run_id, SecurityFinding.severity.in_(["critical", "high"]))
        ).all()
        qual = s.execute(
            select(QualityFinding.project_id, QualityFinding.category, func.count(QualityFinding.id))
            .where(QualityFinding.run_id == ctx.run_id)
            .group_by(QualityFinding.project_id, QualityFinding.category)
        ).all()
        top_complex = s.execute(
            select(QualityFinding.project_id, QualityFinding.path, QualityFinding.line, QualityFinding.symbol, QualityFinding.metric_value)
            .where(QualityFinding.run_id == ctx.run_id, QualityFinding.category == "complexity")
            .order_by(QualityFinding.metric_value.desc())
            .limit(400)
        ).all()
        dups = s.execute(select(DuplicateCandidate).where(DuplicateCandidate.run_id == ctx.run_id, DuplicateCandidate.kind.in_(
            ["similar_project", "shared_component", "repeated_schema", "repeated_api"]))).scalars().all()
        cov = compute_coverage(s, ctx.run_id)

    by_proj: dict[tuple[int | None, str], list[Any]] = defaultdict(list)
    for f in sec:
        by_proj[(f.project_id, f.finding_class)].append(f)
    for (pid, fclass), items in by_proj.items():
        crit = [f for f in items if f.severity == "critical"]
        ev = [{"finding": f.uid, "path": f.path, "line": f.line, "rule": f.rule_id} for f in items[:20]]
        pname = projects[pid].uid if pid in projects else "files outside projects"
        if fclass == "secret":
            add(1, "security", f"{pname}: remove {len(items)} hard-coded credential(s) from source and rotate them",
                "Credentials committed to source are exposed to everyone with access to the archive and its history. "
                "Treat them as compromised: rotate, move to a secret store or environment configuration, and purge from history.",
                ev, pid, "S")
        elif fclass == "dependency":
            add(1 if crit else 2, "supply_chain", f"{pname}: upgrade {len(items)} dependency version(s) matching known advisories",
                "Declared versions fall inside advisory ranges of the embedded reference list (verify against a current vulnerability database).",
                ev, pid, "M")
        elif fclass == "vulnerability":
            add(1 if crit else 2, "security", f"{pname}: review {len(items)} high-risk code pattern(s) (injection / unsafe deserialization / path handling)",
                "Static patterns indicate potential vulnerabilities; confirm exploitability with code review or testing, then fix by parameterising queries, "
                "avoiding shell invocation and unsafe deserializers.", ev, pid, "M")
        elif fclass == "misconfiguration":
            add(2, "security", f"{pname}: fix {len(items)} security misconfiguration(s)",
                "Debug settings, disabled TLS verification or permissive container settings increase exposure.", ev, pid, "S")
        else:
            add(2, "security", f"{pname}: address {len(items)} high-severity security weakness(es)", "See the listed findings.", ev, pid, "M")

    qmap: dict[int | None, dict[str, int]] = defaultdict(dict)
    for pid, cat, n in qual:
        qmap[pid][cat] = n
    complex_by_proj: dict[int | None, list[Any]] = defaultdict(list)
    for row in top_complex:
        complex_by_proj[row.project_id].append(row)
    for pid, p in projects.items():
        if p.source_file_count >= 15 and p.test_file_count == 0 and p.kind not in ("d365fo_package", "infrastructure", "database"):
            add(2, "testing", f"{p.uid} {p.name}: introduce automated tests",
                f"{p.source_file_count} source files and no test files were found; changes cannot be verified automatically.",
                [{"project": p.uid, "root": p.root_path}], pid, "L")
        hot = complex_by_proj.get(pid, [])
        if len(hot) >= 3:
            add(3, "maintainability", f"{p.uid} {p.name}: refactor the most complex functions",
                f"{len(hot)} functions exceed the complexity threshold; the most complex are listed as evidence.",
                [{"path": h.path, "line": h.line, "symbol": h.symbol, "complexity": h.metric_value} for h in hot[:10]], pid, "M")
        deps_issues = qmap.get(pid, {}).get("dependencies", 0)
        if deps_issues >= 3:
            add(3, "supply_chain", f"{p.uid} {p.name}: pin dependency versions and resolve version conflicts",
                f"{deps_issues} dependency hygiene findings (unpinned versions, conflicts or outdated candidates).", [{"project": p.uid}], pid, "S")
        if not p.readme_path and p.source_file_count >= 10:
            add(4, "documentation", f"{p.uid} {p.name}: add a README describing purpose, setup and ownership",
                "No README was found, so the purpose of the project could not be established from evidence.", [{"project": p.uid, "root": p.root_path}], pid, "S")
    for d in dups:
        ev = json.loads(d.evidence_json) if d.evidence_json else {}
        if d.kind == "similar_project" and d.confidence in ("high", "medium"):
            add(2, "consolidation", f"Consolidate {d.left_ref} and {d.right_ref} ({d.classification})",
                f"Combined similarity {d.similarity:.2f}: {ev.get('shared_identical_files', 0)} identical files, "
                f"{ev.get('shared_relative_paths', 0)} shared paths, {ev.get('near_duplicate_files', 0)} near-duplicate files. "
                "Decide which copy is authoritative and archive or merge the other.", [ev], None, "M")
        elif d.kind == "shared_component":
            add(3, "reuse", f"Extract the duplicated component '{d.left_ref.rsplit('/', 1)[-1]}' into a shared library",
                f"An identical directory subtree ({ev.get('files_per_copy', '?')} files) exists in {d.member_count} places across projects.",
                [ev], None, "M")
        elif d.kind in ("repeated_schema", "repeated_api"):
            add(3, "reuse", f"Review repeated {'database schema' if d.kind == 'repeated_schema' else 'API surface'} between {d.left_ref} and {d.right_ref}",
                f"Jaccard similarity {d.similarity:.2f} of {'table' if d.kind == 'repeated_schema' else 'endpoint'} names; a shared service or data model may reduce duplication.",
                [ev], None, "L")
    # Phase completion is judged at the end of the run; here only file-level coverage conditions count.
    unmet = [c for c in cov["conditions"] if not c["satisfied"] and c["condition"] != "all required phases completed"]
    if unmet:
        add(1, "coverage", "Review files and phases that were not fully analysed before relying on this report",
            "Full coverage was not achieved: " + "; ".join(f"{c['condition']} ({c['detail']})" for c in unmet), unmet, None, "S")
    with ctx.session() as s:
        ctx.bulk_insert(s, Recommendation, recs)
    return len(recs)
