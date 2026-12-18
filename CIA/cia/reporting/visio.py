"""Native Visio (.vsdx) output for a run's architecture.

A small, dependency-free emitter (standard library only) that writes a valid Visio 2013+ Open Packaging
Convention workbook, plus ``build_architecture_vsdx`` which turns a run's discovered projects, their
cross-project similarity and their architecture components into an editable, multi-page Visio drawing
(``CIA_Architecture_<RUN>.vsdx``) generated alongside the other reports.

The file is emitted as a well-formed Visio package; it is not opened in Visio here, so a shape may need a
small nudge on first open. Shapes are plain rectangles and straight connector lines (no external masters).
"""

from __future__ import annotations

import html
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

NS = "http://schemas.microsoft.com/office/visio/2012/main"
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NAVY = "#1F3A5F"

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


def _esc(s: str) -> str:
    return html.escape(s, quote=True)


def _geom_rect() -> str:
    return (
        '<Section N="Geometry" IX="0"><Cell N="NoFill" V="0"/><Cell N="NoLine" V="0"/>'
        '<Row T="RelMoveTo" IX="1"><Cell N="X" V="0"/><Cell N="Y" V="0"/></Row>'
        '<Row T="RelLineTo" IX="2"><Cell N="X" V="1"/><Cell N="Y" V="0"/></Row>'
        '<Row T="RelLineTo" IX="3"><Cell N="X" V="1"/><Cell N="Y" V="1"/></Row>'
        '<Row T="RelLineTo" IX="4"><Cell N="X" V="0"/><Cell N="Y" V="1"/></Row>'
        '<Row T="RelLineTo" IX="5"><Cell N="X" V="0"/><Cell N="Y" V="0"/></Row></Section>'
    )


def _node_shape(sid: int, n: Node, page_h: float) -> str:
    cx = n.x + n.w / 2
    cy = page_h - (n.y + n.h / 2)
    body = n.title if not n.rows else n.title + "\n" + "\n".join(n.rows)
    halign = "0" if n.align == "left" else "1"
    valign = "1" if n.align == "center" else "0"
    return (
        f'<Shape ID="{sid}" NameU="{_esc(n.nid)}" Name="{_esc(n.nid)}" Type="Shape">'
        f'<Cell N="PinX" V="{cx:.3f}"/><Cell N="PinY" V="{cy:.3f}"/>'
        f'<Cell N="Width" V="{n.w:.3f}"/><Cell N="Height" V="{n.h:.3f}"/>'
        f'<Cell N="LocPinX" V="{n.w/2:.3f}" F="Width*0.5"/><Cell N="LocPinY" V="{n.h/2:.3f}" F="Height*0.5"/>'
        f'<Cell N="FillForegnd" V="{n.fill}"/><Cell N="LineColor" V="{n.line}"/>'
        '<Cell N="LineWeight" V="0.013"/><Cell N="Rounding" V="0.06"/><Cell N="Char.Size" V="0.13"/>'
        f'<Cell N="VerticalAlign" V="{valign}"/>'
        f'<Section N="Paragraph"><Row IX="0"><Cell N="HorzAlign" V="{halign}"/></Row></Section>'
        + _geom_rect()
        + f"<Text>{_esc(body)}</Text></Shape>"
    )


def _anchor(n: Node, tx: float, ty: float) -> tuple[float, float]:
    cx, cy = n.x + n.w / 2, n.y + n.h / 2
    dx, dy = tx - cx, ty - cy
    if abs(dx) * n.h >= abs(dy) * n.w:
        return (n.x + n.w if dx >= 0 else n.x, cy)
    return (cx, n.y + n.h if dy >= 0 else n.y)


def _edge_shape(sid: int, a: Node, b: Node, e: Edge, page_h: float) -> str:
    x1, y1 = _anchor(a, b.x + b.w / 2, b.y + b.h / 2)
    x2, y2 = _anchor(b, a.x + a.w / 2, a.y + a.h / 2)
    bX, bY, eX, eY = x1, page_h - y1, x2, page_h - y2
    dash = '<Cell N="LinePattern" V="2"/>' if e.dashed else '<Cell N="LinePattern" V="1"/>'
    txt = f"<Text>{_esc(e.label)}</Text>" if e.label else ""
    return (
        f'<Shape ID="{sid}" NameU="edge{sid}" Name="edge{sid}" Type="Shape">'
        f'<Cell N="BeginX" V="{bX:.3f}"/><Cell N="BeginY" V="{bY:.3f}"/>'
        f'<Cell N="EndX" V="{eX:.3f}"/><Cell N="EndY" V="{eY:.3f}"/>'
        f'<Cell N="PinX" V="{(bX+eX)/2:.3f}"/><Cell N="PinY" V="{(bY+eY)/2:.3f}"/>'
        f'<Cell N="Width" V="{abs(eX-bX):.3f}"/><Cell N="Height" V="{abs(eY-bY):.3f}"/>'
        f'<Cell N="LineColor" V="{e.color}"/><Cell N="LineWeight" V="0.013"/>{dash}'
        '<Cell N="EndArrow" V="4"/><Cell N="Char.Size" V="0.1"/>'
        '<Section N="Geometry" IX="0"><Cell N="NoFill" V="1"/>'
        f'<Row T="MoveTo" IX="1"><Cell N="X" V="{bX:.3f}"/><Cell N="Y" V="{bY:.3f}"/></Row>'
        f'<Row T="LineTo" IX="2"><Cell N="X" V="{eX:.3f}"/><Cell N="Y" V="{eY:.3f}"/></Row></Section>'
        f"{txt}</Shape>"
    )


def _page_xml(page: Page) -> str:
    byid = {n.nid: n for n in page.nodes}
    shapes: list[str] = []
    sid = 1
    for n in page.nodes:
        shapes.append(_node_shape(sid, n, page.h))
        sid += 1
    if page.note:
        note = Node("_note", "Note", [page.note], 0.6, page.h - 1.3, min(page.w - 1.2, 30.0), 1.0, fill="#FFFDE7", line="#BFAE00")
        shapes.append(_node_shape(sid, note, page.h))
        sid += 1
    for e in page.edges:
        if e.a in byid and e.b in byid and e.a != e.b:
            shapes.append(_edge_shape(sid, byid[e.a], byid[e.b], e, page.h))
            sid += 1
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        f'<PageContents xmlns="{NS}" xmlns:r="{RNS}" xml:space="preserve"><Shapes>'
        + "".join(shapes)
        + "</Shapes></PageContents>"
    )


def write_vsdx(pages: list[Page], out: Path) -> Path:
    """Write ``pages`` to a Visio .vsdx package at ``out``. Returns ``out``."""
    ct = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
          '<Default Extension="xml" ContentType="application/xml"/>',
          '<Override PartName="/visio/document.xml" ContentType="application/vnd.ms-visio.drawing.main+xml"/>',
          '<Override PartName="/visio/pages/pages.xml" ContentType="application/vnd.ms-visio.pages+xml"/>']
    for i in range(len(pages)):
        ct.append(f'<Override PartName="/visio/pages/page{i+1}.xml" ContentType="application/vnd.ms-visio.page+xml"/>')
    ct += ['<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
           '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>', "</Types>"]
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.microsoft.com/visio/2010/relationships/document" Target="visio/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        "</Relationships>"
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>CIA architecture</dc:title><dc:creator>CIA</dc:creator></cp:coreProperties>'
    )
    app_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>CIA</Application></Properties>'
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        f'<VisioDocument xmlns="{NS}" xmlns:r="{RNS}" xml:space="preserve">'
        '<DocumentSettings DefaultTextStyle="0" DefaultLineStyle="0" DefaultFillStyle="0" DefaultGuideStyle="0"/></VisioDocument>'
    )
    document_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.microsoft.com/visio/2010/relationships/pages" Target="pages/pages.xml"/></Relationships>'
    )
    pg = [f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n<Pages xmlns="{NS}" xmlns:r="{RNS}" xml:space="preserve">']
    for i, page in enumerate(pages):
        pg.append(
            f'<Page ID="{i}" NameU="{_esc(page.name)}" Name="{_esc(page.name)}" ViewScale="-1" '
            f'ViewCenterX="{page.w/2:.3f}" ViewCenterY="{page.h/2:.3f}"><PageSheet>'
            f'<Cell N="PageWidth" V="{page.w:.3f}"/><Cell N="PageHeight" V="{page.h:.3f}"/><Cell N="DrawingScaleType" V="0"/>'
            f'</PageSheet><Rel r:id="rId{i+1}"/></Page>'
        )
    pg.append("</Pages>")
    pr = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i in range(len(pages)):
        pr.append(f'<Relationship Id="rId{i+1}" Type="http://schemas.microsoft.com/visio/2010/relationships/page" Target="page{i+1}.xml"/>')
    pr.append("</Relationships>")

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "".join(ct))
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", core_xml)
        z.writestr("docProps/app.xml", app_xml)
        z.writestr("visio/document.xml", document_xml)
        z.writestr("visio/_rels/document.xml.rels", document_rels)
        z.writestr("visio/pages/pages.xml", "".join(pg))
        z.writestr("visio/pages/_rels/pages.xml.rels", "".join(pr))
        for i, page in enumerate(pages):
            z.writestr(f"visio/pages/page{i+1}.xml", _page_xml(page))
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
    out = []
    for i in range(n):
        r, c = divmod(i, cols)
        out.append((x0 + c * dx, y0 + r * dy))
    return out


def _portfolio_page(ctx: Any, session: Session) -> Page:
    from cia.database.models import ProjectSimilarity

    projects = list(ctx.projects)[:40]
    page = Page("Portfolio", 46.0, max(8.0, 1.2 + 2.3 * ((len(projects) + 4) // 5)),
                note="Discovered projects (top 40 by discovery). Dashed edges link similar / reused projects "
                     "(cross-project intelligence). Full detail is in the other reports.")
    pos = _grid(len(projects), 5, x0=0.8, y0=0.9, dx=9.0, dy=2.3)
    uid_to_nid: dict[str, str] = {}
    for p, (x, y) in zip(projects, pos):
        rows = [f"uid {p['uid']}", f"{p.get('primary_language') or '-'} · {p.get('kind') or '-'}",
                f"{p.get('file_count', 0)} files · {p.get('code_lines', 0)} LOC"]
        nid = f"P{p['id']}"
        uid_to_nid[p["uid"]] = nid
        page.nodes.append(Node(nid, p["name"][:48], rows, x, y, 8.4, box_h(rows), fill=_TBL))
    ids = {p["id"] for p in projects}
    nid_by_pid = {f"P{p['id']}": None for p in projects}
    seen = set()
    for s in session.execute(
        select(ProjectSimilarity).where(ProjectSimilarity.run_id == ctx.run_id, ProjectSimilarity.combined >= 0.3)
        .order_by(ProjectSimilarity.combined.desc()).limit(80)
    ).scalars():
        a, b = f"P{s.project_a_id}", f"P{s.project_b_id}"
        if s.project_a_id in ids and s.project_b_id in ids and a in nid_by_pid and b in nid_by_pid:
            key = tuple(sorted((a, b)))
            if key in seen:
                continue
            seen.add(key)
            page.edges.append(Edge(a, b, color="#8E5FB0", dashed=True))  # dashed = similar/reused (see note)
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
        names = list(dict.fromkeys(by_kind[k]))  # de-duplicate, keep order
        items = names[:8]
        extra = len(names) - len(items)
        rows = items + ([f"(+{extra} more)"] if extra > 0 else [])
        page.nodes.append(Node(f"k_{k}", _KIND_LABEL.get(k, k), rows, x, y, 12.0, box_h(rows), fill=_CLUSTER, line="#4E8A4E"))
        page.edges.append(Edge("__proj", f"k_{k}", color="#4E8A4E"))
    return page


def build_architecture_vsdx(session: Session, ctx: Any, path: Path, max_project_pages: int = 8) -> Path | None:
    """Build CIA_Architecture_<RUN>.vsdx from the run's projects, similarity and components.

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
    return write_vsdx(pages, path)
