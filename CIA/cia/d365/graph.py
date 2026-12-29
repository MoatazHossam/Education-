"""Dependency / impact / risk graph for the D365 F&O module (interactive dashboard map).

Static and metadata-only, like the rest of CIA. Nodes are deployment **packages**; edges are
the package references declared in the model descriptors (``module_references`` — the same
source the ``mermaid_dependencies`` diagram already uses). Each node carries:

* ``kind`` — custom vs Microsoft/standard, reused verbatim from ``D365Model.is_customization``
  (no new classification logic); packages referenced but not present in the archive are marked
  ``external`` (assumed standard, not analysed).
* an aggregate of the D365 static findings for that package (counts by severity + a risk band).

The graph is deliberately coarse (package level, like an application-dependency map) so it stays
readable; element-level drill-down is left to a later slice. Honesty, carried through to the UI:

* dependencies are *declared* package references observed in metadata, not a runtime call graph;
* an impact set computed from these edges means "may be affected", never a proof of propagation;
* the per-package risk is an aggregate of CIA static indicators, not a verified vulnerability count.

``build_d365_graph`` returns a plain dict (Cytoscape-style ``nodes``/``edges`` plus ``legend`` and
``limitations``); it computes no reachability itself — the interactive impact traversal runs in the
browser so selecting a node is instant and the backend stays a pure, testable projection.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from cia.d365.report import collect


def _risk_band(sev_counts: dict[str, int]) -> str:
    if sev_counts.get("critical") or sev_counts.get("high"):
        return "high"
    if sev_counts.get("medium"):
        return "medium"
    if sum(sev_counts.values()):
        return "low"
    return "none"


def build_d365_graph(session: Session, run_id: str, custom_label: str | None = None) -> dict[str, Any] | None:
    """Build a package dependency/impact/risk graph for ``run_id``.

    Returns ``None`` when the run holds no D365 content (same contract as ``collect``).
    ``custom_label`` is an optional display name for the customer/custom side (e.g. the org name);
    it only travels through to the UI legend and changes no classification.
    """
    c = collect(session, run_id)
    if c is None:
        return None
    models = c["models"]
    in_archive_pkgs = {m.package_name for m in models}

    nodes: dict[str, dict[str, Any]] = {}

    def ensure(pkg: str, in_archive: bool) -> dict[str, Any]:
        node = nodes.get(pkg)
        if node is None:
            node = {"package": pkg, "in_archive": in_archive, "models": set(), "publishers": set(),
                    "layers": set(), "custom_flags": set(), "sev": defaultdict(int), "findings": 0}
            nodes[pkg] = node
        elif in_archive:
            node["in_archive"] = True
        return node

    for m in models:
        node = ensure(m.package_name, True)
        node["models"].add(m.model_name)
        if m.publisher:
            node["publishers"].add(m.publisher)
        if m.layer:
            node["layers"].add(m.layer)
        node["custom_flags"].add(m.is_customization)

    for d in c["diags"]:
        node = ensure(d.package_name or "(unknown package)", True)
        node["sev"][d.severity] += 1
        node["findings"] += 1

    edge_set: set[tuple[str, str]] = set()
    for m in models:
        try:
            refs = json.loads(m.module_references_json or "[]")
        except (TypeError, ValueError):
            refs = []
        for ref in refs:
            if not ref or ref == m.package_name:
                continue
            ensure(ref, ref in in_archive_pkgs)
            edge_set.add((m.package_name, ref))

    def classify(node: dict[str, Any]) -> str:
        flags = node["custom_flags"] - {None}
        if True in flags:
            return "custom"
        if node["models"] and flags == {False}:
            return "standard"
        if not node["in_archive"]:
            return "external"
        return "unknown"

    out_nodes = []
    by_kind: dict[str, int] = defaultdict(int)
    for pkg, node in sorted(nodes.items()):
        kind = classify(node)
        by_kind[kind] += 1
        sev = dict(node["sev"])
        out_nodes.append({"data": {
            "id": pkg,
            "label": pkg,
            "kind": kind,
            "in_archive": node["in_archive"],
            "models": sorted(node["models"]),
            "model_count": len(node["models"]),
            "publisher": sorted(node["publishers"])[0] if node["publishers"] else None,
            "layers": sorted(node["layers"]),
            "findings": node["findings"],
            "severity": sev,
            "risk_band": _risk_band(node["sev"]),
        }})

    out_edges = [{"data": {"id": f"{s}\u2192{t}", "source": s, "target": t, "external": t not in in_archive_pkgs}}
                 for (s, t) in sorted(edge_set)]

    return {
        "nodes": out_nodes,
        "edges": out_edges,
        "stats": {"packages": len(out_nodes), "edges": len(out_edges), "by_kind": dict(by_kind),
                  "custom_label": custom_label},
        "legend": {
            "custom": (custom_label or "Custom") + " — package with a customer model (customization)",
            "standard": "Microsoft / standard — package in the archive with no customization",
            "external": "Referenced package not in the archive (assumed standard, not analysed)",
            "unknown": "Customization status could not be determined from the metadata",
        },
        "limitations": [
            "Dependencies are the package references declared in model descriptors (observed in metadata), "
            "not a full runtime call graph.",
            "An impact set computed from these edges means 'may be affected', not a proof that a change propagates.",
            "Per-package risk aggregates CIA static D365 findings; it is a static risk indicator, "
            "not a verified vulnerability count.",
        ],
    }


_EL_MAX_NODES = 400
_EL_MAX_EDGES = 1500


def build_element_graph(session: Session, run_id: str, package: str) -> dict[str, Any] | None:
    """Element-level drill-down for a single package: the metadata elements in ``package`` and the
    cross-references declared between them (``D365Reference``), with CIA's static findings attached
    per element. Deliberately scoped to one package so the element graph stays readable (the whole
    run would be thousands of elements — the reason the main map is package-level).

    Returns ``None`` when the run holds no D365 content; a dict with an empty ``nodes`` list when the
    named package has no elements (the route turns that into a graceful 'not available').

    Honesty mirrors the package map: edges are *declared* references observed in metadata (not a
    runtime call graph), impact computed from them means 'may be affected', and per-element risk is
    an aggregate of static indicators matched by artifact name, not a verified vulnerability count.
    """
    c = collect(session, run_id)
    if c is None:
        return None

    el_in_pkg = [e for e in c["elements"] if (e.package_name or "") == package]
    total_in_pkg = len(el_in_pkg)
    names_in_pkg = {e.name for e in el_in_pkg}

    # findings per element name, scoped to this package (or diagnostics with no package recorded)
    diag_by_name: dict[str, list] = defaultdict(list)
    for d in c["diags"]:
        if d.artifact_name and (d.package_name == package or not d.package_name):
            diag_by_name[d.artifact_name].append(d)

    # When the package has more elements than the node cap, keep the most-connected and the ones that
    # carry findings, rather than an arbitrary slice, so the drilled graph stays useful for a big
    # package (e.g. Ledger). Degree is over the declared references within the package.
    if total_in_pkg > _EL_MAX_NODES:
        deg: dict[str, int] = defaultdict(int)
        for r in c["refs"]:
            s = (r.source_name or "").split(".")[0]
            t = (r.target_name or "").split(".")[0]
            if s in names_in_pkg:
                deg[s] += 1
            if t in names_in_pkg and t != s:
                deg[t] += 1
        el_in_pkg = sorted(el_in_pkg, key=lambda e: (bool(diag_by_name.get(e.name)), deg.get(e.name, 0)), reverse=True)

    nodes: dict[str, dict[str, Any]] = {}

    def ensure_el(name: str, in_package: bool, etype: str | None = None, element=None) -> dict[str, Any]:
        node = nodes.get(name)
        if node is None:
            node = {"name": name, "in_package": in_package, "types": set(), "is_extension": False,
                    "extends": None, "path": None, "line": None}
            nodes[name] = node
        if in_package:
            node["in_package"] = True
        if etype:
            node["types"].add(etype)
        if element is not None:
            node["is_extension"] = node["is_extension"] or bool(element.is_extension)
            node["extends"] = node["extends"] or element.extends_target
            node["path"] = node["path"] or element.path
            node["line"] = node["line"] or element.line
        return node

    for e in el_in_pkg:
        ensure_el(e.name, True, e.element_type, e)
        if len(nodes) >= _EL_MAX_NODES:
            break

    edge_set: dict[tuple[str, str], dict[str, Any]] = {}
    truncated_edges = False
    for r in c["refs"]:
        src = (r.source_name or "").split(".")[0]
        if src not in names_in_pkg:
            continue
        tgt = (r.target_name or "").split(".")[0]
        if not tgt or tgt == src:
            continue
        if len(edge_set) >= _EL_MAX_EDGES:
            truncated_edges = True
            break
        in_pkg_tgt = tgt in names_in_pkg
        if tgt not in nodes and len(nodes) < _EL_MAX_NODES:
            ensure_el(tgt, in_pkg_tgt, r.target_type)
        # Only connect two nodes that actually exist. A package larger than the node cap keeps every
        # name in ``names_in_pkg`` but not every one as a node, so guarding the source on ``names_in_pkg``
        # alone could emit an edge from a capped-out element and make the browser graph fail to render.
        if src in nodes and tgt in nodes:
            edge_set.setdefault((src, tgt), {"kind": r.kind, "basis": r.basis, "confidence": r.confidence,
                                             "external": not in_pkg_tgt})

    out_nodes = []
    with_findings = 0
    for name, node in sorted(nodes.items()):
        ds = diag_by_name.get(name, [])
        csev: dict[str, int] = defaultdict(int)
        for d in ds:
            csev[d.severity] += 1
        findings = sum(csev.values())
        if findings:
            with_findings += 1
        out_nodes.append({"data": {
            "id": name, "label": name,
            "etype": sorted(node["types"])[0] if node["types"] else "Unknown",
            "types": sorted(node["types"]),
            "in_package": node["in_package"],
            "is_extension": node["is_extension"],
            "extends": node["extends"],
            "path": node["path"], "line": node["line"],
            "findings": findings, "severity": dict(csev), "risk_band": _risk_band(csev),
            "top_rules": sorted({d.rule_id for d in ds})[:5],
        }})

    out_edges = [{"data": {"id": f"{s}\u2192{t}", "source": s, "target": t, **meta}}
                 for (s, t), meta in sorted(edge_set.items())]

    return {
        "package": package,
        "nodes": out_nodes,
        "edges": out_edges,
        "stats": {"elements": len(out_nodes), "edges": len(out_edges), "with_findings": with_findings,
                  "total_in_package": total_in_pkg,
                  "truncated": truncated_edges or total_in_pkg > _EL_MAX_NODES},
        "limitations": [
            "This is the elements of one package and the references declared between them (observed in metadata), "
            "not a runtime call graph; an element outside the package is shown only when a reference points to it.",
            "A package with more elements than the view can show keeps the most-connected elements and the ones that "
            "carry findings; the rest, and references to them, are left out (the count then reads 'shown of total').",
            "An impact set computed from these edges means 'may be affected', not a proof a change propagates.",
            "Per-element risk aggregates CIA static findings matched by artifact name; it is a static indicator, "
            "not a verified vulnerability count, and an element with no finding is not necessarily safe.",
        ],
    }


_BAND_ORDER = {"high": 3, "medium": 2, "low": 1, "none": 0}


def build_process_risk(session: Session, run_id: str) -> dict[str, Any] | None:
    """Project CIA's static D365 findings onto the ERP business processes for ``run_id``.

    Reuses the existing business-process mapping (``D365BusinessProcess`` — components tied to a
    process with static evidence or from the organisation's process catalog) and attaches, to each
    mapped component, the static diagnostics that CIA already recorded for that artifact, then rolls
    the risk up per process. No new mapping and no new finding is produced here; this is a join of
    two things the run already holds, so a non-technical reader can see *which business processes*
    carry the most static risk (e.g. a finding on a posting class of Procure-to-Pay).

    Honesty: the process→component mapping is an inference to confirm with functional experts, the
    finding→component match is by artifact name (it can miss renamed artifacts or over-match on a
    name collision), and a component with no finding means "no static indicator found", not "safe".

    Returns ``None`` when the run holds no D365 content (same contract as ``collect``); an empty
    ``processes`` list means D365 content exists but nothing was mapped to a business process.
    """
    c = collect(session, run_id)
    if c is None:
        return None

    diag_by_name: dict[str, list] = defaultdict(list)
    for d in c["diags"]:
        if d.artifact_name:
            diag_by_name[d.artifact_name.strip().lower()].append(d)

    by_process: dict[str, list] = defaultdict(list)
    for p in c["processes"]:
        by_process[p.process].append(p)

    out_processes: list[dict[str, Any]] = []
    total_components = 0
    total_with_findings = 0
    for pname, comps in sorted(by_process.items()):
        sev_total: dict[str, int] = defaultdict(int)
        role_risk: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        comp_rows: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for p in comps:
            key = (p.component_type or "", p.component_name or "")
            if key in seen:
                continue
            seen.add(key)
            ds = diag_by_name.get((p.component_name or "").strip().lower(), [])
            csev: dict[str, int] = defaultdict(int)
            for d in ds:
                csev[d.severity] += 1
            findings = sum(csev.values())
            band = _risk_band(csev)
            role = p.role or "(unspecified)"
            role_risk[role]["components"] += 1
            if findings:
                role_risk[role]["at_risk"] += 1
                role_risk[role]["findings"] += findings
                for k, v in csev.items():
                    sev_total[k] += v
            comp_rows.append({
                "name": p.component_name, "type": p.component_type, "role": p.role or "",
                "confidence": p.confidence, "basis": p.basis,
                "findings": findings, "severity": dict(csev), "risk_band": band,
                "top_rules": sorted({d.rule_id for d in ds})[:5],
            })
        comp_rows.sort(key=lambda r: (-_BAND_ORDER[r["risk_band"]], -r["findings"], r["name"] or ""))
        with_findings = sum(1 for r in comp_rows if r["findings"])
        total_components += len(comp_rows)
        total_with_findings += with_findings
        out_processes.append({
            "process": pname,
            "component_count": len(comp_rows),
            "components_with_findings": with_findings,
            "severity": dict(sev_total),
            "findings": sum(sev_total.values()),
            "risk_band": _risk_band(sev_total),
            "roles": {k: dict(v) for k, v in sorted(role_risk.items())},
            "components": comp_rows[:50],
            "components_truncated": max(0, len(comp_rows) - 50),
        })

    out_processes.sort(key=lambda pr: (-_BAND_ORDER[pr["risk_band"]], -pr["findings"], pr["process"]))
    return {
        "processes": out_processes,
        "stats": {
            "processes": len(out_processes),
            "processes_with_risk": sum(1 for p in out_processes if p["findings"]),
            "components": total_components,
            "components_with_findings": total_with_findings,
        },
        "limitations": [
            "Business processes are mapped to components by static evidence (extension, event handler, relation or "
            "data access) or by the organisation's process catalog; the mapping is an inference to confirm with "
            "functional experts, not a definitive process model.",
            "Risk is attached by matching a component's name to CIA's static D365 findings on that artifact; name "
            "matching can miss a renamed artifact or over-match when two artifacts share a name.",
            "A component shown with no finding means 'no static indicator found', not a guarantee it is safe; and "
            "each finding is a static indicator, not a verified or exploitable vulnerability.",
        ],
    }


_BLAST_MAX_NODES = 500
_BLAST_MAX_ELEMENTS = 200


def _name_index(c: dict[str, Any]):
    """Shared indices over a ``collect`` result, in element-**name** space.

    D365 references are recorded by name (``source_name`` / ``target_name``, with a ``Component.member``
    form reduced by ``split('.')[0]``), so the whole-run impact graph is built over names, exactly like
    the per-package element graph. Returns, in order:

    * ``pkgs_by_name`` — name -> set of packages that hold an element of that name (a name can live in
      several packages, e.g. an extension of the same base in two models);
    * ``el_by_name`` — name -> a representative ``D365Element`` (for type / extension / path);
    * ``diag_by_name`` — name -> its static diagnostics;
    * ``dependents_of`` — name -> the artifacts that *declare a reference to* it (its predecessors, i.e.
      what may be affected if it changes);
    * ``deps_of`` — name -> what it references (its successors).
    """
    pkgs_by_name: dict[str, set] = defaultdict(set)
    el_by_name: dict[str, Any] = {}
    for e in c["elements"]:
        if not e.name:
            continue
        if e.package_name:
            pkgs_by_name[e.name].add(e.package_name)
        el_by_name.setdefault(e.name, e)

    diag_by_name: dict[str, list] = defaultdict(list)
    for d in c["diags"]:
        if d.artifact_name:
            diag_by_name[d.artifact_name].append(d)

    dependents_of: dict[str, set] = defaultdict(set)
    deps_of: dict[str, set] = defaultdict(set)
    for r in c["refs"]:
        src = (r.source_name or "").split(".")[0]
        tgt = (r.target_name or "").split(".")[0]
        if not src or not tgt or src == tgt:
            continue
        dependents_of[tgt].add(src)
        deps_of[src].add(tgt)
    return pkgs_by_name, el_by_name, diag_by_name, dependents_of, deps_of


def _name_risk(diags: list):
    csev: dict[str, int] = defaultdict(int)
    for d in diags:
        csev[d.severity] += 1
    return csev, sum(csev.values()), _risk_band(csev)


def build_dependency_hotspots(session: Session, run_id: str, limit: int = 25) -> dict[str, Any] | None:
    """Rank the archive's elements by *fan-in* — how many distinct artifacts declare a reference to
    them — to surface the dependency hubs whose change reaches the widest (the "blast-radius" entry
    points). Whole-run and cross-package, reusing the name-space reference graph.

    Returns ``None`` when the run holds no D365 content (same contract as ``collect``); an empty
    ``hotspots`` list means D365 content exists but no references were recorded between elements.

    Honesty: fan-in counts *declared* references observed in metadata, not runtime callers, so it ranks
    how widely a change could reach, not how likely it is to break anything; only elements present in
    the archive are ranked; and per-element risk is a static indicator, not a verified count.
    """
    c = collect(session, run_id)
    if c is None:
        return None
    pkgs_by_name, el_by_name, diag_by_name, dependents_of, deps_of = _name_index(c)

    rows: list[dict[str, Any]] = []
    for name, el in el_by_name.items():
        fan_in = len(dependents_of.get(name, ()))
        if not fan_in:
            continue
        _csev, findings, band = _name_risk(diag_by_name.get(name, []))
        rows.append({
            "name": name,
            "packages": sorted(pkgs_by_name.get(name, set())),
            "etype": el.element_type or "Unknown",
            "is_extension": bool(el.is_extension),
            "fan_in": fan_in,
            "fan_out": len(deps_of.get(name, ())),
            "findings": findings,
            "risk_band": band,
        })
    rows.sort(key=lambda r: (-r["fan_in"], -_BAND_ORDER[r["risk_band"]], -r["findings"], r["name"]))

    return {
        "hotspots": rows[: max(1, limit)],
        "stats": {
            "ranked": len(rows),
            "shown": min(max(1, limit), len(rows)),
            "elements": len(el_by_name),
            "max_fan_in": rows[0]["fan_in"] if rows else 0,
        },
        "limitations": [
            "Fan-in counts the distinct artifacts that *declare* a reference to this element (observed in "
            "metadata), not runtime callers; it ranks how widely a change could reach, not how likely a "
            "dependent is to break.",
            "Only elements present in this archive are ranked; a standard Microsoft object that custom code "
            "references is not listed here even when many artifacts depend on it.",
            "References are matched by element name, so where the same name exists in several packages the "
            "fan-in can be over-counted; per-element risk is a static indicator, not a verified vulnerability count.",
        ],
    }


def build_blast_radius(session: Session, run_id: str, element: str, package: str | None = None) -> dict[str, Any] | None:
    """Whole-run, cross-package impact ("blast radius") for one element: every artifact that depends on
    it directly or transitively (reverse reachability over declared references), grouped by package,
    with the business processes and integrations it touches and a static-risk rollup. Answers "if I
    change this element, what might I need to retest?".

    Returns ``None`` when the run holds no D365 content. ``target.total_dependents`` is 0 and ``known``
    is false when the name is absent from the run's metadata (the route turns that into a graceful 'not
    available'); ``known`` true with 0 dependents is a real answer: nothing declared depends on it.

    Honesty mirrors the rest of the map: references are *declared* in metadata (not a runtime call
    graph), so a dependent 'may be affected', never provably; the set is matched by element name
    (over-approximates on name collisions); risk is a static indicator, not a verified count.
    """
    c = collect(session, run_id)
    if c is None:
        return None
    pkgs_by_name, el_by_name, diag_by_name, dependents_of, deps_of = _name_index(c)

    target = (element or "").split(".")[0]
    known = target in el_by_name or target in dependents_of or target in deps_of

    # reverse BFS over dependents (predecessors): all artifacts that may be affected if target changes
    visited: dict[str, int] = {}
    seen = {target}
    frontier = [target]
    depth = 0
    truncated = False
    while frontier and not truncated:
        depth += 1
        nxt: list[str] = []
        for node in frontier:
            for dep in sorted(dependents_of.get(node, ())):
                if dep in seen:
                    continue
                if len(visited) >= _BLAST_MAX_NODES:
                    truncated = True
                    break
                seen.add(dep)
                visited[dep] = depth
                nxt.append(dep)
            if truncated:
                break
        frontier = nxt
    affected = set(visited)
    direct = sum(1 for d in visited.values() if d == 1)

    pkg_roll: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "with_findings": 0})
    el_rows: list[dict[str, Any]] = []
    sev_total: dict[str, int] = defaultdict(int)
    affected_with_findings = 0
    for name in affected:
        _csev, findings, band = _name_risk(diag_by_name.get(name, []))
        pkgs = pkgs_by_name.get(name) or {"(outside archive)"}
        for pk in pkgs:
            pkg_roll[pk]["count"] += 1
            if findings:
                pkg_roll[pk]["with_findings"] += 1
        if findings:
            affected_with_findings += 1
            for k, v in _csev.items():
                sev_total[k] += v
        el = el_by_name.get(name)
        el_rows.append({
            "name": name,
            "package": ", ".join(sorted(pkgs_by_name.get(name, set()))) or "(outside archive)",
            "etype": (el.element_type if el else None) or "Unknown",
            "in_archive": name in el_by_name,
            "depth": visited[name],
            "findings": findings,
            "risk_band": band,
        })
    el_rows.sort(key=lambda r: (r["depth"], -_BAND_ORDER[r["risk_band"]], -r["findings"], r["name"]))
    by_package = sorted(
        ({"package": pk, "count": v["count"], "with_findings": v["with_findings"]} for pk, v in pkg_roll.items()),
        key=lambda r: (-r["count"], r["package"]),
    )

    t_csev, t_findings, t_band = _name_risk(diag_by_name.get(target, []))
    for k, v in t_csev.items():
        sev_total[k] += v
    tel = el_by_name.get(target)

    affected_lower = {n.lower() for n in affected} | {target.lower()}
    proc_hit: dict[str, set] = defaultdict(set)
    for p in c["processes"]:
        cn = (p.component_name or "").strip()
        if cn and cn.lower() in affected_lower:
            proc_hit[p.process].add(cn)
    processes = [{"process": pr, "components": sorted(v)} for pr, v in sorted(proc_hit.items())]

    integ_rows: list[dict[str, Any]] = []
    for i in c["integrations"]:
        names: set[str] = set()
        if i.source_component:
            names.add(i.source_component.split(".")[0])
        try:
            names |= {str(x).split(".")[0] for x in json.loads(i.dependencies_json or "[]")}
        except (ValueError, TypeError):
            pass
        if names & (affected | {target}):
            integ_rows.append({"name": i.name, "kind": i.kind, "direction": i.direction,
                               "protocol": i.protocol, "authentication": i.authentication})

    return {
        "target": {
            "name": target,
            "package": ", ".join(sorted(pkgs_by_name.get(target, set()))) or (package or "(outside archive)"),
            "etype": (tel.element_type if tel else None) or "Unknown",
            "is_extension": bool(tel.is_extension) if tel else False,
            "in_archive": target in el_by_name,
            "findings": t_findings,
            "risk_band": t_band,
            "direct_dependents": direct,
            "total_dependents": len(affected),
        },
        "known": known,
        "by_package": by_package,
        "elements": el_rows[:_BLAST_MAX_ELEMENTS],
        "elements_truncated": max(0, len(el_rows) - _BLAST_MAX_ELEMENTS),
        "processes": processes,
        "integrations": integ_rows,
        "risk": {"severity": dict(sev_total), "findings": sum(sev_total.values()),
                 "risk_band": _risk_band(sev_total), "affected_with_findings": affected_with_findings},
        "truncated": truncated,
        "limitations": [
            "The impact set is reverse reachability over *declared* references (what points at the element, "
            "transitively), observed in metadata — not a runtime call graph; a dependent 'may be affected' by a "
            "change, it is not proof the change propagates.",
            "Elements are matched by name across the whole run, so where the same name exists in several packages the "
            "set over-approximates; a referenced name with no element in the archive is shown as '(outside archive)'.",
            "Touched business processes and integrations are listed by name intersection with the impact set, and risk "
            "is an aggregate of CIA static indicators (not a verified vulnerability count); an element with no finding "
            "is not necessarily safe.",
        ]
        + (["The traversal stopped at %d elements; the impact set is larger than shown." % _BLAST_MAX_NODES] if truncated else []),
    }
