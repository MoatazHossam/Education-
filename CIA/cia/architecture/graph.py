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

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cia.database.models import FileRecord, ImportRecord, SecurityFinding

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


def build_code_graph(session: Session, run_id: str, project_id: int | None = None) -> dict[str, Any] | None:
    """File-level import dependency/impact/risk graph for ``run_id`` (optionally one project).

    Returns ``None`` when the run holds no analysable source files at all (the route turns that into a
    graceful 'not available'); a dict with an empty ``nodes`` list when there are files but CIA
    resolved no import edges between them in the run.
    """
    fstmt = select(
        FileRecord.id, FileRecord.rel_path, FileRecord.filename, FileRecord.language,
        FileRecord.code_lines, FileRecord.is_test, FileRecord.is_vendor, FileRecord.is_generated,
    ).where(FileRecord.run_id == run_id)
    if project_id is not None:
        fstmt = fstmt.where(FileRecord.project_id == project_id)
    files = session.execute(fstmt).all()
    if not files:
        return None

    file_by_id = {f.id: f for f in files}

    # Findings per file -> severity counts (for the risk ring).
    sev_by_file: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    fstmt_sec = select(SecurityFinding.file_id, SecurityFinding.severity).where(SecurityFinding.run_id == run_id)
    if project_id is not None:
        fstmt_sec = fstmt_sec.where(SecurityFinding.project_id == project_id)
    for fid, sev in session.execute(fstmt_sec).all():
        if fid in file_by_id:
            sev_by_file[fid][(sev or "info").lower()] += 1

    # Imports -> resolved intra-run edges, plus external / unresolved counts per file.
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
            # Looks internal to the analyzer but CIA could not pin it to a file in this run.
            unresolved_count[src] += 1
            continue
        if tgt == src or tgt not in file_by_id:
            continue
        edge_meta.setdefault((src, tgt), {"module": module or "", "line": line})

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
