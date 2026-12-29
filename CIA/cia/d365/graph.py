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
