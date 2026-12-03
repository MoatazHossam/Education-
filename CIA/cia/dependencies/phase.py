"""Pipeline phase: dependency inventory from manifests and lockfiles.

* Manifests and lockfiles are parsed even when the inventory policy excluded them from content
  analysis (lockfiles are "generated" files).
* Files inside vendor directories (node_modules, vendor, ...) are NOT dependencies of the portfolio;
  ``node_modules/<pkg>/package.json`` is read only to fill in the licence of an already-declared npm
  dependency (the licence source is recorded).
* Lockfile entries are merged into the matching direct dependency of the same project (resolved
  version, licence); the remaining lockfile entries are recorded as transitive dependencies.
"""

from __future__ import annotations

import json
import posixpath
from collections import defaultdict
from typing import Any

from sqlalchemy import delete, select

from cia.core.constants import ExtractionStatus
from cia.database.models import Dependency, FileRecord, Insight, QualityFinding
from cia.dependencies.analysis import analyze_dependencies
from cia.dependencies.parsers import (
    DepRec,
    ParseResult,
    is_requirements_dir_file,
    make_purl,
    parse_requirements,
    parser_for,
)
from cia.security.advisories import exact_version_from_spec, normalize_name
from cia.services.context import PipelineContext

MAX_MANIFEST_BYTES = 50 * 1024 * 1024
DEPS_TOOL = "cia-deps"
_USABLE = (ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE)


def _read(ctx: PipelineContext, rel: str) -> str:
    with open(ctx.abs_path(rel), "rb") as fh:
        data = fh.read(MAX_MANIFEST_BYTES + 1)
    return data.decode("utf-8-sig", errors="replace")


def _node_modules_pkg(rel: str) -> str | None:
    """'a/node_modules/@s/b/package.json' -> '@s/b' (only package roots, not nested files)."""
    if not rel.endswith("/package.json") or "node_modules/" not in rel:
        return None
    tail = rel.rsplit("node_modules/", 1)[1][: -len("/package.json")]
    parts = tail.split("/")
    if parts[0].startswith("@") and len(parts) == 2:
        return tail
    if len(parts) == 1 and not parts[0].startswith("@"):
        return tail
    return None


def run_dependencies(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        s.execute(delete(Dependency).where(Dependency.run_id == ctx.run_id))
        s.execute(delete(QualityFinding).where(QualityFinding.run_id == ctx.run_id, QualityFinding.tool == DEPS_TOOL))
        s.execute(delete(Insight).where(Insight.run_id == ctx.run_id, Insight.source == DEPS_TOOL))
        rows = s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.filename, FileRecord.project_id, FileRecord.size_bytes, FileRecord.is_vendor)
            .where(FileRecord.run_id == ctx.run_id, FileRecord.extraction_status.in_(_USABLE))
        ).all()
    by_path = {r.rel_path: r for r in rows}
    manifests: list[tuple[Any, str, Any]] = []
    node_modules: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if r.is_vendor:
            pkg = _node_modules_pkg(r.rel_path)
            if pkg:
                node_modules[pkg.lower()].append(r.rel_path)
            continue
        spec = parser_for(r.filename)
        if spec is None and is_requirements_dir_file(r.rel_path):
            spec = ("manifest", parse_requirements)
        if spec is not None:
            manifests.append((r, spec[0], spec[1]))
    ctx.progress(total=len(manifests), done=0, message=f"{len(manifests)} manifests/lockfiles", force=True)

    central_versions: dict[str, dict[str, str]] = {}  # dir -> {package: version}
    parsed: list[tuple[Any, str, ParseResult]] = []
    events: list[dict] = []
    seen_includes: set[str] = set()
    for i, (r, kind, fn) in enumerate(sorted(manifests, key=lambda m: (m[1] != "central", m[0].rel_path))):
        ctx.cancel.check()
        if (r.size_bytes or 0) > MAX_MANIFEST_BYTES:
            events.append({"level": "warning", "code": "manifest_too_large",
                           "message": f"{r.filename} larger than {MAX_MANIFEST_BYTES} bytes not parsed", "path": r.rel_path})
            continue
        try:
            text = _read(ctx, r.rel_path)
            res = fn(text, r.rel_path)
        except Exception as exc:  # noqa: BLE001 - one malformed manifest must not stop the phase
            events.append({"level": "warning", "code": "manifest_parse_failed", "message": f"{type(exc).__name__}: {str(exc)[:300]}", "path": r.rel_path})
            continue
        if kind == "central":
            central_versions[posixpath.dirname(r.rel_path)] = res.meta.get("central_versions", {})
            continue
        parsed.append((r, kind, res))
        # requirements includes (-r / -c) that are not themselves recognised manifests
        for inc in res.includes:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(r.rel_path), inc.replace("\\", "/")))
            if target.startswith("..") or target in seen_includes:
                continue
            seen_includes.add(target)
            ir = by_path.get(target)
            if ir is None or parser_for(ir.filename) is not None or is_requirements_dir_file(ir.rel_path):
                continue
            try:
                parsed.append((ir, "manifest", parse_requirements(_read(ctx, ir.rel_path), ir.rel_path)))
            except Exception as exc:  # noqa: BLE001
                events.append({"level": "warning", "code": "manifest_parse_failed", "message": str(exc)[:300], "path": target})
        ctx.progress(done=i + 1)

    dep_rows = _merge(ctx, parsed, central_versions)
    _fill_npm_licenses(ctx, dep_rows, node_modules)
    with ctx.session() as s:
        for j in range(0, len(dep_rows), 2000):
            ctx.bulk_insert(s, Dependency, dep_rows[j : j + 2000])
        ctx.events_bulk(s, events)
    analyze_dependencies(ctx)
    ctx.progress(message=f"{len(dep_rows)} dependency records from {len(parsed)} manifests/lockfiles", force=True)


def _norm(eco: str, name: str) -> str:
    return normalize_name(eco, name)


def _merge(ctx: PipelineContext, parsed: list[tuple[Any, str, ParseResult]], central: dict[str, dict[str, str]]) -> list[dict]:
    """Combine manifest (direct) and lockfile records per project and ecosystem."""
    rows: list[dict] = []
    direct_index: dict[tuple[Any, str, str], list[dict]] = defaultdict(list)
    lock_entries: list[tuple[Any, DepRec]] = []

    def to_row(r: Any, d: DepRec) -> dict:
        pinned = d.is_pinned if d.is_pinned is not None else exact_version_from_spec(d.ecosystem, d.version_spec) is not None
        ver_for_purl = d.resolved_version or exact_version_from_spec(d.ecosystem, d.version_spec)
        return {
            "run_id": ctx.run_id,
            "project_id": r.project_id,
            "manifest_file_id": r.id,
            "manifest_path": r.rel_path,
            "ecosystem": d.ecosystem,
            "name": d.name[:500],
            "version_spec": (d.version_spec or None) and str(d.version_spec)[:500],
            "resolved_version": d.resolved_version,
            "is_direct": bool(d.is_direct),
            "is_dev": bool(d.is_dev),
            "scope": d.scope,
            "is_pinned": bool(pinned),
            "license": d.license,
            "license_source": f"{r.rel_path} (lockfile)" if d.license else None,
            "purl": make_purl(d.ecosystem, d.name, ver_for_purl),
            "line": d.line,
            "source": d.source,
            "parent": d.parent,
            "metadata_json": json.dumps(d.metadata) if d.metadata else None,
        }

    for r, kind, res in parsed:
        for d in res.deps:
            if kind == "lockfile":
                lock_entries.append((r, d))
                continue
            if d.ecosystem == "nuget" and not d.version_spec:
                ver = _central_version(r.rel_path, d.name, central)
                if ver:
                    d.version_spec = ver
                    d.is_pinned = exact_version_from_spec("nuget", ver) is not None
                    d.metadata["version_source"] = "Directory.Packages.props"
            row = to_row(r, d)
            rows.append(row)
            if d.ecosystem not in ("project", "framework"):
                direct_index[(r.project_id, d.ecosystem, _norm(d.ecosystem, d.name))].append(row)
    lock_seen: set[tuple] = set()
    for r, d in lock_entries:
        key = (r.project_id, d.ecosystem, _norm(d.ecosystem, d.name))
        targets = direct_index.get(key)
        if targets and d.parent is None:
            for row in targets:
                if row["resolved_version"] is None and d.resolved_version:
                    row["resolved_version"] = d.resolved_version
                    row["purl"] = make_purl(d.ecosystem, d.name, d.resolved_version)
                    meta = json.loads(row["metadata_json"]) if row["metadata_json"] else {}
                    meta["resolved_from"] = r.rel_path
                    row["metadata_json"] = json.dumps(meta)
                if d.license and not row["license"]:
                    row["license"] = d.license
                    row["license_source"] = f"{r.rel_path} (lockfile)"
            continue
        dedup = (r.project_id, d.ecosystem, _norm(d.ecosystem, d.name), d.resolved_version, d.parent)
        if dedup in lock_seen:
            continue
        lock_seen.add(dedup)
        rows.append(to_row(r, d))
    return rows


def _central_version(rel_path: str, name: str, central: dict[str, dict[str, str]]) -> str | None:
    d = posixpath.dirname(rel_path)
    while True:
        vers = central.get(d)
        if vers and name.lower() in vers:
            return vers[name.lower()]
        if not d:
            return None
        d = posixpath.dirname(d)


def _fill_npm_licenses(ctx: PipelineContext, rows: list[dict], node_modules: dict[str, list[str]]) -> None:
    need = [r for r in rows if r["ecosystem"] == "npm" and not r["license"] and r["name"].lower() in node_modules]
    cache: dict[str, tuple[str | None, str]] = {}
    for row in need:
        key = row["name"].lower()
        if key not in cache:
            # Prefer the package copy closest to the manifest (same project tree).
            base = posixpath.dirname(row["manifest_path"])
            paths = sorted(node_modules[key], key=lambda p: (not p.startswith(base + "/") if base else False, p.count("/")))
            lic, src = None, paths[0]
            try:
                data = json.loads(_read(ctx, paths[0]))
                v = data.get("license") or data.get("licenses")
                if isinstance(v, dict):
                    v = v.get("type")
                elif isinstance(v, list):
                    v = " OR ".join(str(x.get("type") if isinstance(x, dict) else x) for x in v)
                lic = str(v) if v else None
            except Exception:  # noqa: BLE001
                lic = None
            cache[key] = (lic, src)
        lic, src = cache[key]
        if lic:
            row["license"] = lic[:200]
            row["license_source"] = f"{src} (installed package manifest)"
