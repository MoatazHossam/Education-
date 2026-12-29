"""Language-agnostic file-level dependency / impact graph for the interactive Code Map.

This is the general-code counterpart of the D365 dependency map (``cia.d365.graph``). Where the D365
map reads *declared* package references from model metadata, this map reuses what CIA's analyzers and
the architecture phase already extracted for ordinary source code:

* nodes are source files (``FileRecord``);
* edges are **resolved import dependencies** — an ``ImportRecord`` whose ``resolved_file_id`` the
  architecture phase matched to another file in the same run (``file A imports module -> file B``);
* per-file risk is an aggregate of CIA's static ``SecurityFinding`` rows for that file.

It therefore works for every language whose analyzer emits imports and whose imports the architecture
phase resolves (Python, Java, JavaScript/TypeScript, C#, C/C++, PHP, ...), with no new parsing here.

Honesty (identical in spirit to the D365 map): edges are *static* import relationships observed in
the code, not a runtime call graph; dynamic imports, dependency injection, reflection and
plugin-style wiring are not captured; an import CIA could not resolve to a file in the run is counted
as external, not drawn; and an impact set computed from these edges means 'may be affected', not a
proof that a change propagates. Per-file risk is a static indicator, not a verified vulnerability
count, and a file with no finding is not necessarily safe.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cia.database.models import FileRecord, ImportRecord, SecurityFinding, Symbol

# A file is drawn only when it takes part in at least one resolved intra-run import edge, so the map
# stays about dependencies rather than a dump of every file. These caps keep a large codebase's graph
# renderable in the browser; over the cap, the most-connected files and the ones carrying findings are
# kept (see below), and the view reports 'shown of total'.
_CODE_MAX_NODES = 600
_CODE_MAX_EDGES = 2500

# Severities CIA records, folded into a coarse band for the node's risk ring.
_HIGH = {"critical", "high"}
_MED = {"medium"}


def _risk_band(sev_counts: dict[str, int]) -> str:
    """Coarse risk band for a file from its static finding severities (mirrors the D365 map)."""
    if any(sev_counts.get(s) for s in _HIGH):
        return "high"
    if any(sev_counts.get(s) for s in _MED):
        return "medium"
    if sum(sev_counts.values()):
        return "low"
    return "none"


def _short_module(path: str) -> str:
    """A compact label for a file node: the file name, with its immediate parent for disambiguation."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if not parts:
        return path
    if len(parts) == 1:
        return parts[0]
    return parts[-2] + "/" + parts[-1]


def _top_dir(path: str) -> str:
    """The top-level directory of a file (its 'package-like' group); '(root)' for a file at the root."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    return parts[0] if len(parts) > 1 else "(root)"


def _load_files_and_edges(session: Session, run_id: str, project_id: int | None):
    """Shared loader for the file-level dependency graph used by every builder here.

    Returns ``(files, file_by_id, edge_meta, external_count, unresolved_count)`` where ``edge_meta``
    maps a resolved ``(src_file_id, tgt_file_id)`` import to one representative ``{module, line}``.
    ``files`` is ``None`` when the run holds no analysable source files.
    """
    fstmt = select(
        FileRecord.id, FileRecord.rel_path, FileRecord.filename, FileRecord.language,
        FileRecord.code_lines, FileRecord.is_test, FileRecord.is_vendor, FileRecord.is_generated,
    ).where(FileRecord.run_id == run_id)
    if project_id is not None:
        fstmt = fstmt.where(FileRecord.project_id == project_id)
    files = session.execute(fstmt).all()
    if not files:
        return None, {}, {}, {}, {}
    file_by_id = {f.id: f for f in files}

    istmt = select(
        ImportRecord.file_id, ImportRecord.resolved_file_id, ImportRecord.is_external,
        ImportRecord.module, ImportRecord.line,
    ).where(ImportRecord.run_id == run_id)
    if project_id is not None:
        istmt = istmt.where(ImportRecord.project_id == project_id)

    edge_meta: dict[tuple[int, int], dict[str, Any]] = {}
    external_count: dict[int, int] = defaultdict(int)
    unresolved_count: dict[int, int] = defaultdict(int)
    for src, tgt, is_external, module, line in session.execute(istmt).all():
        if src not in file_by_id:
            continue
        if is_external:
            external_count[src] += 1
            continue
        if tgt is None:
            unresolved_count[src] += 1
            continue
        if tgt == src or tgt not in file_by_id:
            continue
        edge_meta.setdefault((src, tgt), {"module": module or "", "line": line})
    return files, file_by_id, edge_meta, external_count, unresolved_count


def _findings_by_file(session: Session, run_id: str, project_id: int | None,
                      file_by_id: dict[int, Any]) -> dict[int, dict[str, int]]:
    """Static ``SecurityFinding`` severities grouped per file id (for the risk ring / rollups)."""
    sev_by_file: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    stmt = select(SecurityFinding.file_id, SecurityFinding.severity).where(SecurityFinding.run_id == run_id)
    if project_id is not None:
        stmt = stmt.where(SecurityFinding.project_id == project_id)
    for fid, sev in session.execute(stmt).all():
        if fid in file_by_id:
            sev_by_file[fid][(sev or "info").lower()] += 1
    return sev_by_file


def build_code_graph(session: Session, run_id: str, project_id: int | None = None) -> dict[str, Any] | None:
    """File-level import dependency/impact/risk graph for ``run_id`` (optionally one project).

    Returns ``None`` when the run holds no analysable source files at all (the route turns that into a
    graceful 'not available'); a dict with an empty ``nodes`` list when there are files but CIA
    resolved no import edges between them in the run.
    """
    files, file_by_id, edge_meta, external_count, unresolved_count = _load_files_and_edges(session, run_id, project_id)
    if not files:
        return None

    # Findings per file -> severity counts (for the risk ring).
    sev_by_file = _findings_by_file(session, run_id, project_id, file_by_id)

    # Degree over resolved edges (drives node selection under the cap, and node size in the UI).
    fan_out: dict[int, int] = defaultdict(int)
    fan_in: dict[int, int] = defaultdict(int)
    for (src, tgt) in edge_meta:
        fan_out[src] += 1
        fan_in[tgt] += 1

    connected = {fid for edge in edge_meta for fid in edge}
    total_connected = len(connected)
    source_files = len(files)
    isolated = source_files - total_connected

    # Node set: files that take part in an edge. Over the cap, keep the most-connected files and the
    # ones carrying findings (so a big repo's map stays useful), mirroring the D365 element drill-down.
    def _has_find(fid: int) -> bool:
        return bool(sev_by_file.get(fid))

    ordered = sorted(
        connected,
        key=lambda fid: (_has_find(fid), fan_in.get(fid, 0) + fan_out.get(fid, 0)),
        reverse=True,
    )
    truncated = total_connected > _CODE_MAX_NODES
    kept = set(ordered[:_CODE_MAX_NODES])

    lang_counts: dict[str, int] = defaultdict(int)
    out_nodes = []
    with_findings = 0
    for fid in sorted(kept, key=lambda i: file_by_id[i].rel_path):
        f = file_by_id[fid]
        sev = dict(sev_by_file.get(fid, {}))
        findings = sum(sev.values())
        if findings:
            with_findings += 1
        lang = (f.language or "other").lower()
        lang_counts[lang] += 1
        out_nodes.append({"data": {
            "id": str(fid),
            "label": _short_module(f.rel_path),
            "path": f.rel_path,
            "language": lang,
            "loc": f.code_lines or 0,
            "is_test": bool(f.is_test),
            "is_vendor": bool(f.is_vendor or f.is_generated),
            "fan_in": fan_in.get(fid, 0),
            "fan_out": fan_out.get(fid, 0),
            "degree": fan_in.get(fid, 0) + fan_out.get(fid, 0),
            "external_imports": external_count.get(fid, 0),
            "unresolved_imports": unresolved_count.get(fid, 0),
            "findings": findings,
            "severity": sev,
            "risk_band": _risk_band(sev),
        }})

    out_edges = []
    edges_truncated = False
    for (src, tgt), meta in edge_meta.items():
        if src not in kept or tgt not in kept:
            continue  # drop edges to a file the cap left out, so the browser graph never dangles
        if len(out_edges) >= _CODE_MAX_EDGES:
            edges_truncated = True
            break
        out_edges.append({"data": {
            "id": "%d\u2192%d" % (src, tgt), "source": str(src), "target": str(tgt),
            "kind": "import", "module": meta["module"], "line": meta["line"],
        }})
    out_edges.sort(key=lambda e: e["data"]["id"])

    return {
        "nodes": out_nodes,
        "edges": out_edges,
        "legend": dict(sorted(lang_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "stats": {
            "nodes_shown": len(out_nodes),
            "total_nodes": total_connected,
            "edges": len(out_edges),
            "source_files": source_files,
            "isolated": isolated,
            "with_findings": with_findings,
            "languages": dict(sorted(lang_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
            "truncated": truncated or edges_truncated,
        },
        "limitations": [
            "Edges are static import relationships observed in the code (file A imports a module that "
            "CIA resolved to file B), not a runtime call graph.",
            "Dynamic imports, dependency injection, reflection and plugin-style wiring are not captured; "
            "an import CIA could not resolve to a file in this run is counted as external and not drawn.",
            "An impact set computed from these edges means 'may be affected', not a proof that a change "
            "propagates.",
            "A codebase with more connected files than the view can show keeps the most-connected files "
            "and the ones that carry findings; the rest, and edges to them, are left out (the count then "
            "reads 'shown of total').",
            "Per-file risk aggregates CIA static findings on that file; it is a static indicator, not a "
            "verified vulnerability count, and a file with no finding is not necessarily safe.",
            "Files with no resolved intra-run import (leaf scripts, config, assets) are not drawn; the "
            "stats report how many were left out as isolated.",
        ],
    }


_BAND_ORDER = {"high": 3, "medium": 2, "low": 1, "none": 0}
_BLAST_MAX_FILES = 400


def build_code_hotspots(session: Session, run_id: str, project_id: int | None = None,
                        limit: int = 25) -> dict[str, Any] | None:
    """Dependency hubs: source files ranked by **fan-in** — how many other files import them — so the
    files whose change reaches the widest surface to the top.

    Returns ``None`` when the run holds no analysable source files; a dict with an empty ``hotspots``
    list when CIA resolved no import edges between files. Static and metadata-only, same honesty as the
    Code Map: edges are resolved imports, not a runtime call graph.
    """
    files, file_by_id, edge_meta, _external, _unresolved = _load_files_and_edges(session, run_id, project_id)
    if files is None:
        return None

    dependents_of: dict[int, set[int]] = defaultdict(set)
    deps_of: dict[int, set[int]] = defaultdict(set)
    for (src, tgt) in edge_meta:
        dependents_of[tgt].add(src)
        deps_of[src].add(tgt)
    sev_by_file = _findings_by_file(session, run_id, project_id, file_by_id)

    ranked = [fid for fid in file_by_id if dependents_of.get(fid)]
    ranked.sort(key=lambda fid: (len(dependents_of[fid]), sum(sev_by_file.get(fid, {}).values())), reverse=True)

    hotspots = []
    for fid in ranked[:limit]:
        f = file_by_id[fid]
        sev = dict(sev_by_file.get(fid, {}))
        hotspots.append({
            "file": f.rel_path,
            "label": _short_module(f.rel_path),
            "language": (f.language or "other").lower(),
            "fan_in": len(dependents_of[fid]),
            "fan_out": len(deps_of.get(fid, ())),
            "findings": sum(sev.values()),
            "risk_band": _risk_band(sev),
        })

    return {
        "hotspots": hotspots,
        "stats": {
            "ranked": len(ranked),
            "shown": len(hotspots),
            "files": len(files),
            "max_fan_in": max((len(v) for v in dependents_of.values()), default=0),
        },
        "limitations": [
            "Fan-in counts the files that statically import a file (resolved imports), not runtime calls; "
            "a high fan-in means a change there reaches many files, so it is a change-risk signal.",
            "Imports CIA could not resolve to a file in this run, and dynamic/reflection wiring, are not "
            "counted, so fan-in is a lower bound.",
            "Per-file risk aggregates CIA static findings; it is a static indicator, not a verified count.",
        ],
    }


def build_code_blast_radius(session: Session, run_id: str, file: str,
                            project_id: int | None = None) -> dict[str, Any] | None:
    """Whole-run impact set for one file: every file that imports it directly or transitively (reverse
    reachability over resolved imports) — the "if I change this file, what may need retesting?" view.

    ``file`` is a repo-relative path (exact, or a unique suffix match for convenience). Returns ``None``
    when the run holds no source files; a dict with ``known: False`` when the path matches no file.
    Static and metadata-only: a dependent "may be affected", it is not proof a change propagates.
    """
    files, file_by_id, edge_meta, _external, _unresolved = _load_files_and_edges(session, run_id, project_id)
    if files is None:
        return None

    by_path = {f.rel_path: f.id for f in files}
    target_id = by_path.get(file)
    if target_id is None:
        matches = [f.id for f in files if f.rel_path.endswith("/" + file) or f.rel_path == file]
        if len(matches) == 1:
            target_id = matches[0]
    if target_id is None:
        return {"known": False, "target": {"file": file, "total_dependents": 0, "direct_dependents": 0}}

    dependents_of: dict[int, set[int]] = defaultdict(set)
    for (src, tgt) in edge_meta:
        dependents_of[tgt].add(src)
    sev_by_file = _findings_by_file(session, run_id, project_id, file_by_id)

    # reverse BFS: who depends on the target, directly and transitively
    depth = {target_id: 0}
    queue: deque[int] = deque([target_id])
    while queue:
        cur = queue.popleft()
        for dep in dependents_of.get(cur, ()):
            if dep not in depth:
                depth[dep] = depth[cur] + 1
                queue.append(dep)
    affected = [fid for fid in depth if fid != target_id]

    band_of = {fid: _risk_band(sev_by_file.get(fid, {})) for fid in affected}
    by_dir: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "with_findings": 0})
    affected_with_findings = 0
    for fid in affected:
        d = _top_dir(file_by_id[fid].rel_path)
        by_dir[d]["count"] += 1
        if sev_by_file.get(fid):
            by_dir[d]["with_findings"] += 1
            affected_with_findings += 1

    affected.sort(key=lambda fid: (depth[fid], -_BAND_ORDER[band_of[fid]], file_by_id[fid].rel_path))
    rows = []
    for fid in affected[:_BLAST_MAX_FILES]:
        f = file_by_id[fid]
        sev = dict(sev_by_file.get(fid, {}))
        rows.append({
            "file": f.rel_path, "label": _short_module(f.rel_path), "dir": _top_dir(f.rel_path),
            "language": (f.language or "other").lower(), "depth": depth[fid],
            "findings": sum(sev.values()), "risk_band": band_of[fid],
        })

    tf = file_by_id[target_id]
    tsev = dict(sev_by_file.get(target_id, {}))
    return {
        "known": True,
        "target": {
            "file": tf.rel_path, "label": _short_module(tf.rel_path), "language": (tf.language or "other").lower(),
            "findings": sum(tsev.values()), "risk_band": _risk_band(tsev),
            "direct_dependents": len(dependents_of.get(target_id, ())), "total_dependents": len(affected),
        },
        "by_dir": sorted(({"dir": k, **v} for k, v in by_dir.items()), key=lambda x: -x["count"]),
        "files": rows,
        "files_truncated": max(0, len(affected) - len(rows)),
        "risk": {"affected_with_findings": affected_with_findings},
        "truncated": len(affected) > len(rows),
        "limitations": [
            "The impact set is every file that imports the target directly or transitively (reverse "
            "reachability over resolved imports); a file in it 'may be affected', it is not proof a change "
            "propagates to it.",
            "Static imports only — dynamic imports, dependency injection and reflection are not followed, "
            "and an import CIA could not resolve is not counted, so the set can be incomplete.",
            "'Hops' is the number of import steps from the target. Per-file risk is a static indicator, "
            "not a verified vulnerability count.",
        ],
    }


# Containment kinds: a symbol of one of these kinds can hold methods/functions (drives nesting depth).
_CONTAINER_KINDS = {"class", "interface", "struct", "trait", "enum", "namespace", "module"}
_SEV_RANK = {"critical": 5, "high": 4, "medium": 3, "low": 2, "info": 1}


def _worst_sev(sev_counts: dict[str, int]) -> str | None:
    """The highest-ranked severity present, or None when there are no findings."""
    present = [s for s in sev_counts if sev_counts[s]]
    return max(present, key=lambda s: _SEV_RANK.get(s, 0)) if present else None


def build_file_symbols(session: Session, run_id: str, file_id: int) -> dict[str, Any] | None:
    """Symbol-level drill-down for one source file: its classes and functions/methods, each with its
    size/complexity metrics and the static findings that fall inside its line range.

    This is an honest *structure + risk* view, not a call graph: CIA stores no resolved call edges
    between functions, so the drill-down shows containment (a method nested under its class) and
    per-symbol metrics, never fabricated "A calls B" edges. Returns ``None`` when the file id is not in
    the run; a dict with an empty ``symbols`` list when the file has no extracted symbols (e.g. config
    or a language with no symbol extraction).
    """
    frow = session.execute(
        select(FileRecord.id, FileRecord.rel_path, FileRecord.language, FileRecord.code_lines,
               FileRecord.is_test, FileRecord.is_vendor)
        .where(FileRecord.run_id == run_id, FileRecord.id == file_id)
    ).first()
    if frow is None:
        return None

    srows = session.execute(
        select(Symbol.id, Symbol.kind, Symbol.name, Symbol.qualified_name, Symbol.parent_name,
               Symbol.line_start, Symbol.line_end, Symbol.complexity, Symbol.length, Symbol.nesting,
               Symbol.params)
        .where(Symbol.run_id == run_id, Symbol.file_id == file_id)
    ).all()
    findrows = session.execute(
        select(SecurityFinding.line, SecurityFinding.severity)
        .where(SecurityFinding.run_id == run_id, SecurityFinding.file_id == file_id)
    ).all()

    # Source order; symbols with no known start sort last so they do not break the containment layout.
    syms = sorted(srows, key=lambda s: (s.line_start if s.line_start is not None else 10 ** 9, s.line_end or 0))
    container_names = {(s.name or "").lower() for s in syms if s.kind in _CONTAINER_KINDS}
    container_names |= {(s.qualified_name or "").lower() for s in syms if s.kind in _CONTAINER_KINDS}

    # Attribute each finding to the innermost (smallest-span) symbol whose line range contains it;
    # a finding outside every symbol's range is counted as file/module-level.
    spans = [(s.id, s.line_start, s.line_end) for s in syms
             if s.line_start is not None and s.line_end is not None and s.line_end >= s.line_start]
    sev_by_sym: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    module_sev: dict[str, int] = defaultdict(int)
    for line, severity in findrows:
        sev = (severity or "info").lower()
        if line is None:
            module_sev[sev] += 1
            continue
        best, best_span = None, None
        for sid, a, b in spans:
            if a <= line <= b and (best_span is None or (b - a) < best_span):
                best, best_span = sid, b - a
        if best is None:
            module_sev[sev] += 1
        else:
            sev_by_sym[best][sev] += 1

    out = []
    for s in syms:
        parent = (s.parent_name or "").lower()
        depth = 1 if parent and parent in container_names else 0
        sev = dict(sev_by_sym.get(s.id, {}))
        out.append({
            "id": s.id, "kind": s.kind, "name": s.name, "qualified_name": s.qualified_name,
            "parent": s.parent_name, "line_start": s.line_start, "line_end": s.line_end,
            "complexity": s.complexity, "length": s.length, "nesting": s.nesting, "params": s.params,
            "depth": depth, "is_container": s.kind in _CONTAINER_KINDS,
            "findings": sum(sev.values()), "severity": _worst_sev(sev), "risk_band": _risk_band(sev),
        })

    kinds = Counter(s.kind for s in syms)
    return {
        "file": {
            "id": frow.id, "path": frow.rel_path, "label": _short_module(frow.rel_path),
            "language": (frow.language or "other").lower(), "loc": frow.code_lines or 0,
            "is_test": bool(frow.is_test), "is_vendor": bool(frow.is_vendor),
            "symbols": len(syms),
            "containers": sum(1 for s in syms if s.kind in _CONTAINER_KINDS),
            "functions": kinds.get("function", 0), "methods": kinds.get("method", 0),
            "max_complexity": max((s.complexity or 0 for s in syms), default=0),
            "findings_total": len(findrows),
        },
        "symbols": out,
        "module_findings": sum(module_sev.values()),
        "module_risk_band": _risk_band(dict(module_sev)),
        "limitations": [
            "This is a structure view, not a call graph: CIA stores no resolved call edges between "
            "functions, so it shows containment (a method under its class) and per-symbol metrics, not "
            "which function calls which.",
            "Complexity, length, nesting and parameter counts come from the analyzer (a parser or a "
            "keyword-count estimate per language); treat them as indicators, not exact measures.",
            "A finding is attributed to the innermost symbol whose line range contains it; findings "
            "outside every symbol (module-level code, imports) are reported separately. Per-symbol risk "
            "is a static indicator, not a verified vulnerability count.",
        ],
    }
