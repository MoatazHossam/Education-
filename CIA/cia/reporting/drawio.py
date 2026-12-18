"""draw.io (.drawio / mxGraph) output for a run's architecture.

draw.io files open for free in diagrams.net (web / desktop / the VS Code extension) and export to Visio
`.vsdx` in one click (File -> Export as -> VSDX), which is the reliable way to get a Visio file. This
module is a small, dependency-free emitter plus ``build_architecture_drawio`` that turns a run's projects,
their cross-project similarity and their architecture components into a multi-page .drawio produced
alongside the other reports (``CIA_Architecture_<RUN>.drawio``).
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

NAVY = "#1F3A5F"
S = 64.0  # inches -> drawio units

TITLE_H = 0.34
LINE_H = 0.205
PAD = 0.16


def box_h(rows: list[str]) -> float:
    lines = sum(r.count("\n") + 1 for r in rows) if rows else 0
    return round(TITLE_H + LINE_H * lines + PAD, 3)


@dataclass
class Node:
    nid: str
    title: str
    rows: list[str]
    x: float
    y: float
    w: float
    h: float
    fill: str = "#DCE6F1"
    line: str = "#4472A8"
    align: str = "left"


@dataclass
class Edge:
    a: str
    b: str
    label: str = ""
    color: str = "#8A8A8A"
    dashed: bool = False


@dataclass
class Page:
    name: str
    w: float
    h: float
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    note: str = ""


def _h(s: str) -> str:
    """Escape text for an HTML fragment (&, <, >)."""
    return html.escape(s, quote=False)


def _attr(s: str) -> str:
    """Escape a string for placement inside an XML attribute value."""
    return html.escape(s, quote=True)


def _node_value(n: Node) -> str:
    """Build the node's HTML label fragment (the caller XML-attribute-escapes it)."""
    title = f"<b>{_h(n.title)}</b>"
    if not n.rows:
        return title
    body = "<br>".join(_h(r).replace("\n", "<br>") for r in n.rows)
    if n.align == "left":
        sep = '<hr size="1" style="border:none;border-top:1px solid #9db3cc;margin:3px 0"/>'
        return title + sep + body
    return title + "<br>" + body


def _node_style(n: Node) -> str:
    base = f"rounded=1;whiteSpace=wrap;html=1;fillColor={n.fill};strokeColor={n.line};fontSize=11;"
    if n.align == "left":
        return base + "align=left;verticalAlign=top;spacingLeft=8;spacingTop=4;spacingRight=6;"
    return base + "align=center;verticalAlign=middle;"


def _page_xml(page: Page, pi: int) -> str:
    pfx = f"p{pi}_"
    out = [
        f'<diagram id="{pfx}d" name="{_attr(page.name)}">',
        f'<mxGraphModel dx="1200" dy="800" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" '
        f'arrows="1" fold="1" page="1" pageScale="1" pageWidth="{int(page.w * S)}" pageHeight="{int(page.h * S)}" '
        f'math="0" shadow="0" background="#ffffff"><root>'
        f'<mxCell id="{pfx}0"/><mxCell id="{pfx}1" parent="{pfx}0"/>',
    ]
    ids = {n.nid for n in page.nodes}
    nodes = list(page.nodes)
    if page.note:
        nodes = nodes + [Node("_note", "Note", [page.note], 0.6, page.h - 1.2, min(page.w - 1.2, 30.0), 0.9,
                              fill="#FFFDE7", line="#BFAE00")]
    for n in nodes:
        out.append(
            f'<mxCell id="{_attr(pfx + n.nid)}" value="{_attr(_node_value(n))}" style="{_node_style(n)}" vertex="1" parent="{pfx}1">'
            f'<mxGeometry x="{int(n.x * S)}" y="{int(n.y * S)}" width="{int(n.w * S)}" height="{int(n.h * S)}" as="geometry"/></mxCell>'
        )
    for i, e in enumerate(page.edges):
        if e.a not in ids or e.b not in ids or e.a == e.b:
            continue
        style = f"edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;strokeColor={e.color};fontSize=10;"
        if e.dashed:
            style += "dashed=1;"
        out.append(
            f'<mxCell id="{_attr(pfx + "e" + str(i))}" value="{_attr(e.label)}" style="{style}" edge="1" parent="{pfx}1" '
            f'source="{_attr(pfx + e.a)}" target="{_attr(pfx + e.b)}"><mxGeometry relative="1" as="geometry"/></mxCell>'
        )
    out.append("</root></mxGraphModel></diagram>")
    return "".join(out)


def write_drawio(pages: list[Page], out: Path) -> Path:
    """Write ``pages`` to a .drawio (mxGraph) file at ``out``. Returns ``out``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(_page_xml(p, i) for i, p in enumerate(pages))
    out.write_text(f'<mxfile host="CIA" type="device">{body}</mxfile>', encoding="utf-8")
    return out


# ----------------------------------------------------------------- run-specific builder
_TBL = "#DCE6F1"
_HUB = "#C9D8EC"
_CLUSTER = "#E2EFDA"
_COMPONENT_KINDS = [
    "entry_point", "endpoint", "integration", "db_access", "db_table", "db_relation",
    "queue", "cache", "auth", "background_job", "ui_view", "ci_pipeline", "iac_resource",
    "container_image", "docker_service",
]
_KIND_LABEL = {
    "entry_point": "Entry points", "endpoint": "APIs / endpoints", "integration": "Integrations",
    "db_access": "DB access", "db_table": "DB tables", "db_relation": "DB relations", "queue": "Queues",
    "cache": "Caches", "auth": "Auth", "background_job": "Background jobs", "ui_view": "UI views",
    "ci_pipeline": "CI pipelines", "iac_resource": "IaC resources", "container_image": "Container images",
    "docker_service": "Docker services",
}


def _grid(n: int, cols: int, x0: float, y0: float, dx: float, dy: float) -> list[tuple[float, float]]:
    return [(x0 + (i % cols) * dx, y0 + (i // cols) * dy) for i in range(n)]


def _portfolio_page(ctx: Any, session: Session) -> Page:
    from cia.database.models import ProjectSimilarity

    projects = list(ctx.projects)[:40]
    page = Page("Portfolio", 46.0, max(8.0, 1.2 + 2.3 * ((len(projects) + 4) // 5)),
                note="Discovered projects (top 40 by discovery). Dashed edges link similar / reused projects "
                     "(cross-project intelligence). Full detail is in the other reports.")
    pos = _grid(len(projects), 5, x0=0.8, y0=0.9, dx=9.0, dy=2.3)
    for p, (x, y) in zip(projects, pos):
        rows = [f"uid {p['uid']}", f"{p.get('primary_language') or '-'} · {p.get('kind') or '-'}",
                f"{p.get('file_count', 0)} files · {p.get('code_lines', 0)} LOC"]
        page.nodes.append(Node(f"P{p['id']}", p["name"][:48], rows, x, y, 8.4, box_h(rows), fill=_TBL))
    ids = {p["id"] for p in projects}
    present = {f"P{p['id']}" for p in projects}
    seen = set()
    for s in session.execute(
        select(ProjectSimilarity).where(ProjectSimilarity.run_id == ctx.run_id, ProjectSimilarity.combined >= 0.3)
        .order_by(ProjectSimilarity.combined.desc()).limit(80)
    ).scalars():
        a, b = f"P{s.project_a_id}", f"P{s.project_b_id}"
        if s.project_a_id in ids and s.project_b_id in ids and a in present and b in present:
            key = tuple(sorted((a, b)))
            if key in seen:
                continue
            seen.add(key)
            page.edges.append(Edge(a, b, color="#8E5FB0", dashed=True))
    return page


def _project_page(p: dict, comps: list[dict]) -> Page | None:
    by_kind: dict[str, list[str]] = {}
    for c in comps:
        by_kind.setdefault(c["kind"], []).append(c["name"])
    kinds = [k for k in _COMPONENT_KINDS if k in by_kind]
    if not kinds:
        return None
    page = Page(f"Arch: {p['name']}"[:40], 40.0, max(11.0, 4.2 + 3.6 * ((len(kinds) + 2) // 3)),
                note=f"Architecture components of project '{p['name']}' (uid {p['uid']}), grouped by kind; up to 8 items each. "
                     "Static analysis evidence; see the technical report for full detail.")
    proot = [f"uid {p['uid']}", f"{p.get('primary_language') or '-'} · {p.get('kind') or '-'}"]
    page.nodes.append(Node("__proj", p["name"][:48], proot, 16.0, 0.8, 8.0, box_h(proot), fill=_HUB))
    pos = _grid(len(kinds), 3, x0=1.0, y0=4.0, dx=13.0, dy=3.3)
    for k, (x, y) in zip(kinds, pos):
        names = list(dict.fromkeys(by_kind[k]))
        items = names[:8]
        extra = len(names) - len(items)
        rows = items + ([f"(+{extra} more)"] if extra > 0 else [])
        page.nodes.append(Node(f"k_{k}", _KIND_LABEL.get(k, k), rows, x, y, 12.0, box_h(rows), fill=_CLUSTER, line="#4E8A4E"))
        page.edges.append(Edge("__proj", f"k_{k}", color="#4E8A4E"))
    return page


def build_architecture_drawio(session: Session, ctx: Any, path: Path, max_project_pages: int = 8) -> Path | None:
    """Build CIA_Architecture_<RUN>.drawio from the run's projects, similarity and components.

    Returns the path, or None when there are no projects to draw.
    """
    from cia.reporting.context import project_components

    projects = list(ctx.projects)
    if not projects:
        return None
    pages = [_portfolio_page(ctx, session)]
    top = sorted(projects, key=lambda p: p.get("code_lines", 0) or 0, reverse=True)[:max_project_pages]
    for p in top:
        comps = project_components(session, ctx.run_id, p["id"], _COMPONENT_KINDS, 120)
        pg = _project_page(p, comps)
        if pg is not None:
            pages.append(pg)
    return write_drawio(pages, path)
