"""Dependency hygiene analysis: unpinned dependencies, version conflicts, version drift across the
portfolio and end-of-life frameworks (small dated list).

Recorded as QualityFinding rows (category ``dependencies``, tool ``cia-deps``):
* unpinned / conflicting versions are deterministic observations -> basis ``measured``;
* "outdated" candidates (drift, end-of-life) are inferences -> basis ``heuristic``.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Any

from sqlalchemy import select

from cia.core.constants import Basis, Confidence, Severity
from cia.database.models import Dependency, Insight, Project, QualityFinding
from cia.security.advisories import exact_version_from_spec, normalize_name, parse_version
from cia.services.context import PipelineContext

TOOL = "cia-deps"
EOL_CURATED_ON = "2026-12-02"

# (ecosystem, normalised name or framework family, predicate on Version, label, end-of-support note)
EOL_RULES: list[dict[str, Any]] = [
    {"ecosystem": "framework", "name": ".NET Core", "below": None, "label": ".NET Core 1.x-3.1", "note": "end of support between 2019 and December 2022"},
    {"ecosystem": "framework", "name": ".NET", "below": "10.0", "label": ".NET 5-9", "note": "end of support on or before 2026-11-10 (.NET 8 LTS ended 2026-11-10)"},
    {"ecosystem": "framework", "name": ".NET Framework", "below": "4.6.2", "label": ".NET Framework below 4.6.2", "note": "4.5.2, 4.6 and 4.6.1 ended 2022-04-26; earlier versions in 2016"},
    {"ecosystem": "pypi", "name": "django", "below": "5.2", "label": "Django below 5.2", "note": "4.2 LTS ended April 2026, 5.0/5.1 ended in 2025"},
    {"ecosystem": "npm", "name": "angular", "below": "2.0.0", "label": "AngularJS 1.x", "note": "long-term support ended 2021-12-31"},
    {"ecosystem": "npm", "name": "vue", "below": "3.0.0", "label": "Vue 2", "note": "end of life 2023-12-31"},
    {"ecosystem": "maven", "name": "log4j:log4j", "below": None, "label": "Log4j 1.x", "note": "end of life since August 2015 (known unpatched vulnerabilities)"},
    {"ecosystem": "maven", "name": "org.springframework.boot:spring-boot-starter-parent", "below": "3.0.0", "label": "Spring Boot 2.x", "note": "open-source support for 2.7 ended November 2023"},
    {"ecosystem": "maven", "name": "org.springframework.boot:spring-boot-starter-web", "below": "3.0.0", "label": "Spring Boot 2.x", "note": "open-source support for 2.7 ended November 2023"},
]


def _fp(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


def _framework_version(spec: str) -> str | None:
    """'net8.0' -> '8.0', 'netcoreapp3.1' -> '3.1', 'v4.5.2' -> '4.5.2', 'net472' -> '4.7.2'."""
    s = spec.lower().strip()
    if s.startswith("v"):
        return s[1:]
    for prefix in ("netcoreapp", "netstandard", "net"):
        if s.startswith(prefix):
            rest = s[len(prefix) :].split("-", 1)[0]
            if "." not in rest and rest.isdigit() and prefix == "net" and len(rest) >= 2:
                return ".".join(rest)  # net472 -> 4.7.2
            return rest or None
    return None


def _effective_version(d: Any) -> str | None:
    return d.resolved_version or exact_version_from_spec(d.ecosystem, d.version_spec)


def analyze_dependencies(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        deps = s.execute(select(Dependency).where(Dependency.run_id == ctx.run_id)).scalars().all()
        projects = {p.id: p for p in s.execute(select(Project).where(Project.run_id == ctx.run_id)).scalars()}
        s.expunge_all()
    findings: list[dict] = []

    def add(pid, path, line, rule_id, severity, message, metric=None, value=None, basis="measured", symbol=None):
        findings.append({
            "run_id": ctx.run_id, "project_id": pid, "file_id": None, "path": path, "line": line, "rule_id": rule_id,
            "category": "dependencies", "severity": severity, "message": message[:2000], "symbol": symbol,
            "metric_name": metric, "metric_value": value, "threshold": None, "basis": basis, "tool": TOOL,
            "fingerprint": _fp(rule_id, pid, path, symbol or message[:80]),
        })

    # 1. Unpinned direct dependencies, aggregated per manifest
    per_manifest: dict[tuple, list] = defaultdict(list)
    for d in deps:
        if d.is_direct and d.source == "manifest" and d.ecosystem not in ("project", "framework") and not d.is_pinned and not d.resolved_version:
            per_manifest[(d.project_id, d.manifest_path)].append(d)
    for (pid, path), items in per_manifest.items():
        names = ", ".join(sorted({f"{d.name} {d.version_spec or '(any)'}" for d in items})[:20])
        sev = Severity.LOW if all(d.is_dev for d in items) else Severity.MEDIUM if len(items) >= 10 else Severity.LOW
        add(pid, path, None, "CIA-DEP-UNPINNED", sev,
            f"{len(items)} direct dependencies have no exact version and no lockfile resolution (builds are not reproducible): {names}",
            "unpinned_direct_dependencies", float(len(items)))

    # 2. Conflicting exact versions of the same package within one project (different manifests)
    by_proj_pkg: dict[tuple, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for d in deps:
        if d.is_direct and d.ecosystem not in ("project", "framework"):
            v = _effective_version(d)
            if v:
                by_proj_pkg[(d.project_id, d.ecosystem, normalize_name(d.ecosystem, d.name))][v].append(d)
    for (pid, eco, name), versions in by_proj_pkg.items():
        if len(versions) > 1:
            detail = "; ".join(f"{v} in {', '.join(sorted({x.manifest_path for x in ds}))}" for v, ds in sorted(versions.items()))
            add(pid, next(iter(versions.values()))[0].manifest_path, None, "CIA-DEP-CONFLICT", Severity.MEDIUM,
                f"{eco} package '{name}' is declared with different versions in the same project: {detail}", symbol=name)

    # 3. Portfolio drift: a project uses an older MAJOR version than another project
    portfolio: dict[tuple, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    for d in deps:
        if not d.is_direct or d.ecosystem in ("project", "framework"):
            continue
        v = parse_version(_effective_version(d))
        if v is not None:
            portfolio[(d.ecosystem, normalize_name(d.ecosystem, d.name))][v.release[0]].append(d)
    conflicts_summary = []
    for (eco, name), majors in portfolio.items():
        if len(majors) < 2:
            continue
        newest = max(majors)
        users_new = sorted({projects[x.project_id].uid for x in majors[newest] if x.project_id in projects})
        conflicts_summary.append((eco, name, sorted(majors)))
        for major, ds in majors.items():
            if major == newest:
                continue
            for pid in {x.project_id for x in ds}:
                example = next(x for x in ds if x.project_id == pid)
                add(pid, example.manifest_path, example.line, "CIA-DEP-OUTDATED-DRIFT", Severity.LOW,
                    f"Outdated candidate: {eco} '{name}' major version {major} while {', '.join(users_new[:8]) or 'other projects'} use {newest}.x "
                    "(internal version drift; latest public releases were not checked - offline analysis)",
                    "major_version", float(major), basis="heuristic", symbol=name)

    # 4. End-of-life frameworks (dated list)
    for d in deps:
        for rule in EOL_RULES:
            if d.ecosystem != rule["ecosystem"]:
                continue
            if d.ecosystem == "framework":
                if d.name != rule["name"]:
                    continue
                fv = _framework_version(d.version_spec or "")
                v = parse_version(fv)
                if v is None:
                    continue
                if rule["below"] is not None and not v < parse_version(rule["below"]):
                    continue
                if rule["name"] == ".NET" and v.release[0] < 5:
                    continue
            else:
                if normalize_name(d.ecosystem, d.name) != normalize_name(d.ecosystem, rule["name"]):
                    continue
                ev = _effective_version(d)
                v = parse_version(ev) if ev else None
                if rule["below"] is not None:
                    if v is None or not v < parse_version(rule["below"]):
                        continue
            add(d.project_id, d.manifest_path, d.line, "CIA-DEP-EOL", Severity.MEDIUM,
                f"End-of-life technology: {rule['label']} ({d.name} {d.version_spec or d.resolved_version or ''}); {rule['note']}. "
                f"Source: CIA embedded end-of-life list curated on {EOL_CURATED_ON}.",
                basis="heuristic", symbol=d.name)
            break

    # Insights (portfolio level)
    insights = []
    real = [d for d in deps if d.ecosystem not in ("project", "framework")]
    if real:
        ecos = sorted({d.ecosystem for d in real})
        direct = sum(1 for d in real if d.is_direct)
        shared: dict[tuple, set] = defaultdict(set)
        for d in real:
            if d.is_direct and d.project_id is not None:
                shared[(d.ecosystem, normalize_name(d.ecosystem, d.name))].add(d.project_id)
        top = sorted(((len(v), k) for k, v in shared.items() if len(v) > 1), reverse=True)[:15]
        insights.append({
            "run_id": ctx.run_id, "project_id": None, "category": "dependencies",
            "statement": f"{len(real)} dependency records ({direct} direct) across ecosystems: {', '.join(ecos)}.",
            "basis": Basis.OBSERVED, "confidence": Confidence.HIGH,
            "evidence_json": json.dumps({"manifests": sorted({d.manifest_path for d in real})[:50]}), "source": TOOL,
        })
        if top:
            insights.append({
                "run_id": ctx.run_id, "project_id": None, "category": "dependencies",
                "statement": "Most widely shared direct dependencies: " + ", ".join(f"{k[1]} ({k[0]}, {n} projects)" for n, k in top),
                "basis": Basis.STATIC, "confidence": Confidence.HIGH, "evidence_json": None, "source": TOOL,
            })
        if conflicts_summary:
            insights.append({
                "run_id": ctx.run_id, "project_id": None, "category": "dependencies",
                "statement": f"{len(conflicts_summary)} packages are used with different major versions across projects (version drift), e.g. "
                + ", ".join(f"{n} {m}" for _e, n, m in conflicts_summary[:10]),
                "basis": Basis.STATIC, "confidence": Confidence.HIGH, "evidence_json": None, "source": TOOL,
            })
    with ctx.session() as s:
        if findings:
            ctx.bulk_insert(s, QualityFinding, findings)
        if insights:
            ctx.bulk_insert(s, Insight, insights)
