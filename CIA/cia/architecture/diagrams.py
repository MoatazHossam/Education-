"""Mermaid diagram generation. Solid arrows = observed (static evidence); dashed = inferred."""

from __future__ import annotations

import re
from typing import Iterable

LEGEND = "Solid arrows (-->) are relationships observed in code/configuration; dashed arrows (-.->) are inferred and need confirmation."


def node_id(prefix: str, name: str) -> str:
    return prefix + "_" + re.sub(r"[^A-Za-z0-9_]", "_", name)[:60]


def label(text: str) -> str:
    t = str(text).replace('"', "'").replace("\n", " ")
    t = re.sub(r"[<>{}\[\]|]", "", t)
    return t[:80]


def edge(a: str, b: str, observed: bool, text: str | None = None) -> str:
    arrow = "-->" if observed else "-.->"
    if text:
        return f"    {a} {arrow}|{label(text)}| {b}"
    return f"    {a} {arrow} {b}"


def context_diagram(project_name: str, has_endpoints: bool, databases: Iterable[tuple[str, bool]],
                    externals: Iterable[tuple[str, bool]], messaging: Iterable[tuple[str, bool]],
                    caches: Iterable[tuple[str, bool]]) -> str:
    lines = ["flowchart LR"]
    pid = node_id("sys", project_name)
    lines.append(f'    {pid}["{label(project_name)}"]')
    if has_endpoints:
        lines.append('    client(["API / web clients"])')
        lines.append(edge("client", pid, False, "calls (inferred from endpoints)"))
    for kind, items, shape in (("db", databases, ("[(", ")]")), ("ext", externals, ("[/", "/]")),
                               ("mq", messaging, ("[[", "]]")), ("cache", caches, ("[(", ")]"))):
        for name, observed in list(items)[:10]:
            nid = node_id(kind, name)
            lines.append(f'    {nid}{shape[0]}"{label(name)}"{shape[1]}')
            lines.append(edge(pid, nid, observed))
    return "\n".join(lines)


def module_diagram(modules: dict[str, str], edges: list[tuple[str, str, int]], max_edges: int = 40) -> str:
    lines = ["flowchart TB"]
    used = set()
    for a, b, _w in edges[:max_edges]:
        used.update((a, b))
    for m in sorted(used or list(modules)[:25]):
        layer = modules.get(m, "")
        lines.append(f'    {node_id("m", m)}["{label(m)}{(" (" + layer + ")") if layer else ""}"]')
    for a, b, w in edges[:max_edges]:
        lines.append(edge(node_id("m", a), node_id("m", b), True, f"{w} imports"))
    return "\n".join(lines)


def component_diagram(layers: dict[str, list[str]], layer_edges: list[tuple[str, str, int]], externals: list[str]) -> str:
    lines = ["flowchart TB"]
    for layer, mods in layers.items():
        lid = node_id("layer", layer)
        lines.append(f'    subgraph {lid}["{label(layer)} layer"]')
        for m in mods[:12]:
            lines.append(f'        {node_id("c", m)}["{label(m)}"]')
        lines.append("    end")
    for a, b, w in layer_edges[:40]:
        lines.append(edge(node_id("c", a), node_id("c", b), True, f"{w}"))
    for e in externals[:8]:
        lines.append(f'    {node_id("x", e)}[/"{label(e)}"/]')
    return "\n".join(lines)


def api_diagram(groups: dict[str, list[str]], outbound: list[tuple[str, str]]) -> str:
    lines = ["flowchart LR"]
    for grp, eps in list(groups.items())[:15]:
        gid = node_id("g", grp)
        lines.append(f'    {gid}["{label(grp)}"]')
        for ep in eps[:8]:
            eid = node_id("e", grp + ep)
            lines.append(f'    {eid}(["{label(ep)}"])')
            lines.append(edge(eid, gid, True, "handled in"))
    for src, host in outbound[:15]:
        hid = node_id("h", host)
        lines.append(f'    {hid}[/"{label(host)}"/]')
        lines.append(edge(node_id("g", src), hid, True, "calls"))
    return "\n".join(lines)


def er_diagram(tables: dict[str, list[dict]], relations: list[tuple[str, str, str]]) -> str:
    lines = ["erDiagram"]
    for t, cols in list(tables.items())[:40]:
        tid = re.sub(r"[^A-Za-z0-9_]", "_", t)[:60]
        lines.append(f"    {tid} {{")
        for c in cols[:15]:
            ctype = re.sub(r"[^A-Za-z0-9_]", "_", str(c.get("type") or "col"))[:20] or "col"
            cname = re.sub(r"[^A-Za-z0-9_]", "_", str(c.get("name") or "x"))[:40] or "x"
            pk = " PK" if c.get("pk") else ""
            lines.append(f"        {ctype} {cname}{pk}")
        lines.append("    }")
    for a, b, note in relations[:60]:
        ta = re.sub(r"[^A-Za-z0-9_]", "_", a)[:60]
        tb = re.sub(r"[^A-Za-z0-9_]", "_", b)[:60]
        lines.append(f'    {tb} ||--o{{ {ta} : "{label(note) or "FK"}"')
    return "\n".join(lines)
