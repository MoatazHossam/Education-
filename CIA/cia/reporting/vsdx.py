"""Native Microsoft Visio (.vsdx) output for a run's architecture.

A ``.vsdx`` is an OPC package (a ZIP of XML parts, like .docx/.xlsx) using the Visio 2012 "main" schema.
Unlike an SVG — which Visio imports as a single flat picture — this emits real Visio **shapes** (rectangles
with text, glued 1-D connectors), so the diagram opens in Visio as editable geometry you can move, restyle
and connect. The pages are exactly the ones ``cia.reporting.drawio`` builds (``build_pages``): a portfolio
map and, per top project, a component map, an ERD and a level-1 DFD; only the renderer differs.

Dependency-free: the package is assembled with the standard-library ``zipfile`` and hand-written XML. We keep
the shape vocabulary deliberately small and well-formed (plain rounded rectangles + straight glued
connectors) so the file opens reliably across Visio versions; colour and the title text carry the meaning
that draw.io expresses with cylinders and crow's-foot ends.
"""

from __future__ import annotations

import html
import math
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from cia.reporting.drawio import (
    BANNER_FILL,
    BANNER_TEXT,
    NOTE_FILL,
    NOTE_LINE,
    Edge,
    Node,
    Page,
    _finalize,
    build_pages,
)

# OPC content types and relationship types for a Visio drawing package.
_CT_DOC = "application/vnd.ms-visio.drawing.main+xml"
_CT_PAGES = "application/vnd.ms-visio.pages+xml"
_CT_PAGE = "application/vnd.ms-visio.page+xml"
_CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
_CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
_REL_DOC = "http://schemas.microsoft.com/visio/2010/relationships/document"
_REL_PAGES = "http://schemas.microsoft.com/visio/2010/relationships/pages"
_REL_PAGE = "http://schemas.microsoft.com/visio/2010/relationships/page"
_REL_CORE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
_REL_APP = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties"
_NS_MAIN = "http://schemas.microsoft.com/office/visio/2012/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

_PT = 1.0 / 72.0  # points -> inches (Visio stores font size in inches)


def _x(s: Any) -> str:
    """Escape text content for XML."""
    return html.escape(str(s), quote=False)


def _a(s: Any) -> str:
    """Escape an attribute value for XML."""
    return html.escape(str(s), quote=True)


def _f(v: float) -> str:
    """Compact fixed-point number for a Visio cell value."""
    return f"{v:.5f}".rstrip("0").rstrip(".") or "0"


def _border_point(cx: float, cy: float, w: float, h: float, tx: float, ty: float) -> tuple[float, float]:
    """Point on the border of the box centred at (cx,cy) in the direction of (tx,ty)."""
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    sx = (w / 2) / abs(dx) if dx else math.inf
    sy = (h / 2) / abs(dy) if dy else math.inf
    t = min(sx, sy)
    return cx + dx * t, cy + dy * t


# ------------------------------------------------------------------ shape XML
def _char_para_text(title: str, rows: list[str], *, title_pt: float, body_pt: float,
                    title_color: str, body_color: str, bold_title: bool, align: int,
                    bold_rows: set[int] | None = None) -> tuple[str, str]:
    """Build the Character/Paragraph sections and the <Text> run for a shape."""
    bold_rows = bold_rows or set()
    char_rows = [
        f'<Row IX="0"><Cell N="Size" V="{_f(title_pt * _PT)}"/><Cell N="Style" V="{1 if bold_title else 0}"/>'
        f'<Cell N="Color" V="{_a(title_color)}"/></Row>',
        f'<Row IX="1"><Cell N="Size" V="{_f(body_pt * _PT)}"/><Cell N="Style" V="0"/>'
        f'<Cell N="Color" V="{_a(body_color)}"/></Row>',
        f'<Row IX="2"><Cell N="Size" V="{_f(body_pt * _PT)}"/><Cell N="Style" V="1"/>'
        f'<Cell N="Color" V="{_a(body_color)}"/></Row>',
    ]
    char = '<Section N="Character">' + "".join(char_rows) + "</Section>"
    para = f'<Section N="Paragraph"><Row IX="0"><Cell N="HorzAlign" V="{align}"/></Row></Section>'
    parts = [f'<pp IX="0"/><cp IX="0"/>{_x(title)}']
    for j, r in enumerate(rows):
        parts.append("\n" + f'<cp IX="{2 if j in bold_rows else 1}"/>' + _x(r))
    text = "<Text>" + "".join(parts) + "</Text>"
    return char + para, text


_RECT_GEOM = (
    '<Section N="Geometry" IX="0"><Cell N="NoFill" V="0"/><Cell N="NoLine" V="0"/>'
    '<Row T="RelMoveTo" IX="1"><Cell N="X" V="0"/><Cell N="Y" V="0"/></Row>'
    '<Row T="RelLineTo" IX="2"><Cell N="X" V="1"/><Cell N="Y" V="0"/></Row>'
    '<Row T="RelLineTo" IX="3"><Cell N="X" V="1"/><Cell N="Y" V="1"/></Row>'
    '<Row T="RelLineTo" IX="4"><Cell N="X" V="0"/><Cell N="Y" V="1"/></Row>'
    '<Row T="RelLineTo" IX="5"><Cell N="X" V="0"/><Cell N="Y" V="0"/></Row></Section>'
)


def _shape_xml(sid: int, n: Node, page_h: float) -> str:
    """A 2-D rectangle shape (Visio coords: origin bottom-left, inches)."""
    cx = n.x + n.w / 2
    cy = page_h - (n.y + n.h / 2)
    # Visual style by kind.
    if n.shape == "banner":
        title_pt, body_pt, title_color, body_color = 15.0, 10.0, BANNER_TEXT, BANNER_TEXT
        align, valign = 0, 1
        fill, line, line_w, rounding = n.fill, n.fill, 0.0, 0.0
    elif n.shape == "note":
        title_pt, body_pt, title_color, body_color = 10.0, 10.0, "#5B4E00", "#5B4E00"
        align, valign = 0, 0
        fill, line, line_w, rounding = n.fill, n.line, 0.01, 0.06
    else:
        title_pt, body_pt, title_color, body_color = 12.0, 10.0, "#1F2A3A", "#333333"
        centered = n.align != "left"
        align, valign = (1, 1) if centered else (0, 0)
        fill, line, line_w, rounding = n.fill, n.line, 0.01, 0.06
    # ER tables and left boxes mark primary-key rows bold ("(PK)" suffix).
    bold_rows = {j for j, r in enumerate(n.rows) if str(r).strip().endswith("(PK)")}
    sections, text = _char_para_text(
        n.title, n.rows, title_pt=title_pt, body_pt=body_pt, title_color=title_color,
        body_color=body_color, bold_title=True, align=align, bold_rows=bold_rows,
    )
    cells = [
        f'<Cell N="PinX" V="{_f(cx)}"/><Cell N="PinY" V="{_f(cy)}"/>',
        f'<Cell N="Width" V="{_f(n.w)}"/><Cell N="Height" V="{_f(n.h)}"/>',
        '<Cell N="LocPinX" V="0" F="Width*0.5"/><Cell N="LocPinY" V="0" F="Height*0.5"/>',
        '<Cell N="Angle" V="0"/>',
        f'<Cell N="FillForegnd" V="{_a(fill)}"/><Cell N="FillPattern" V="1"/>',
        f'<Cell N="LineColor" V="{_a(line)}"/><Cell N="LineWeight" V="{_f(line_w)}"/>'
        f'<Cell N="LinePattern" V="{0 if line_w == 0 else 1}"/><Cell N="Rounding" V="{_f(rounding)}"/>',
        f'<Cell N="VerticalAlign" V="{valign}"/>',
        '<Cell N="LeftMargin" V="0.05"/><Cell N="RightMargin" V="0.05"/>'
        '<Cell N="TopMargin" V="0.03"/><Cell N="BottomMargin" V="0.03"/>',
    ]
    return (f'<Shape ID="{sid}" Type="Shape">' + "".join(cells) + sections + _RECT_GEOM + text + "</Shape>")


def _connector_xml(sid: int, bx: float, by: float, ex: float, ey: float, e: Edge) -> str:
    """A 1-D straight connector from (bx,by) to (ex,ey) in Visio coords."""
    dx, dy = ex - bx, ey - by
    length = math.hypot(dx, dy) or 0.001
    angle = math.atan2(dy, dx)
    cx, cy = (bx + ex) / 2, (by + ey) / 2
    end_arrow = 0 if e.end == "none" else 4
    begin_arrow = 0 if e.start in ("none", "") else 4
    line_pat = 2 if e.dashed else 1
    cells = [
        f'<Cell N="PinX" V="{_f(cx)}"/><Cell N="PinY" V="{_f(cy)}"/>',
        f'<Cell N="Width" V="{_f(length)}"/><Cell N="Height" V="0"/>',
        '<Cell N="LocPinX" V="0" F="Width*0.5"/><Cell N="LocPinY" V="0" F="Height*0.5"/>',
        f'<Cell N="Angle" V="{_f(angle)}"/>',
        f'<Cell N="BeginX" V="{_f(bx)}"/><Cell N="BeginY" V="{_f(by)}"/>',
        f'<Cell N="EndX" V="{_f(ex)}"/><Cell N="EndY" V="{_f(ey)}"/>',
        f'<Cell N="LineColor" V="{_a(e.color)}"/><Cell N="LineWeight" V="0.01"/>'
        f'<Cell N="LinePattern" V="{line_pat}"/>',
        f'<Cell N="BeginArrow" V="{begin_arrow}"/><Cell N="EndArrow" V="{end_arrow}"/>',
        '<Cell N="ShapeRouteStyle" V="16"/>',
    ]
    geom = ('<Section N="Geometry" IX="0"><Cell N="NoFill" V="1"/><Cell N="NoLine" V="0"/>'
            '<Row T="MoveTo" IX="1"><Cell N="X" V="0"/><Cell N="Y" V="0"/></Row>'
            '<Row T="LineTo" IX="2"><Cell N="X" V="0" F="Width*1"/><Cell N="Y" V="0"/></Row></Section>')
    text = ""
    if e.label:
        sections, t = _char_para_text(e.label, [], title_pt=9.0, body_pt=9.0, title_color="#555555",
                                      body_color="#555555", bold_title=False, align=1)
        text = sections + t
    return f'<Shape ID="{sid}" Type="Shape">' + "".join(cells) + geom + text + "</Shape>"


def _page_contents(page: Page) -> str:
    """Render one page's shapes + connectors to a <PageContents> part."""
    _finalize(page)
    cap = page.title or page.name
    banner = Node("_banner", cap, [page.subtitle] if page.subtitle else [], 0.3, 0.12,
                  min(page.w - 0.6, 30.0), 0.7, fill=BANNER_FILL, shape="banner")
    extra = []
    if page.note:
        extra.append(Node("_note", "Legend", [page.note], 0.3, page.h - 1.25, min(page.w - 0.6, 34.0), 1.0,
                          fill=NOTE_FILL, line=NOTE_LINE, shape="note"))

    sid = 1
    shapes: list[str] = []
    geom: dict[str, tuple[float, float, float, float, int]] = {}  # nid -> (cx, cy, w, h, shape_id)
    # Banner first, then content nodes, then the legend note.
    for n in [banner, *page.nodes, *extra]:
        shapes.append(_shape_xml(sid, n, page.h))
        if n.nid in {x.nid for x in page.nodes}:
            geom[n.nid] = (n.x + n.w / 2, page.h - (n.y + n.h / 2), n.w, n.h, sid)
        sid += 1

    connects: list[str] = []
    for e in page.edges:
        if e.a not in geom or e.b not in geom or e.a == e.b:
            continue
        ax, ay, aw, ah, aid = geom[e.a]
        bxc, byc, bw, bh, bid = geom[e.b]
        bx, by = _border_point(ax, ay, aw, ah, bxc, byc)
        ex, ey = _border_point(bxc, byc, bw, bh, ax, ay)
        shapes.append(_connector_xml(sid, bx, by, ex, ey, e))
        connects.append(
            f'<Connect FromSheet="{sid}" FromCell="BeginX" FromPart="9" ToSheet="{aid}" ToCell="PinX" ToPart="3"/>'
            f'<Connect FromSheet="{sid}" FromCell="EndX" FromPart="12" ToSheet="{bid}" ToCell="PinX" ToPart="3"/>'
        )
        sid += 1

    body = "<Shapes>" + "".join(shapes) + "</Shapes>"
    if connects:
        body += "<Connects>" + "".join(connects) + "</Connects>"
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<PageContents xmlns="{_NS_MAIN}" xmlns:r="{_NS_R}" xml:space="preserve">{body}</PageContents>')


# ------------------------------------------------------------------ package parts
def _content_types(n_pages: int) -> str:
    overrides = [
        f'<Override PartName="/visio/document.xml" ContentType="{_CT_DOC}"/>',
        f'<Override PartName="/visio/pages/pages.xml" ContentType="{_CT_PAGES}"/>',
        f'<Override PartName="/docProps/core.xml" ContentType="{_CT_CORE}"/>',
        f'<Override PartName="/docProps/app.xml" ContentType="{_CT_APP}"/>',
    ]
    for i in range(1, n_pages + 1):
        overrides.append(f'<Override PartName="/visio/pages/page{i}.xml" ContentType="{_CT_PAGE}"/>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(overrides) + "</Types>")


def _root_rels() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL_DOC}" Target="visio/document.xml"/>'
            f'<Relationship Id="rId2" Type="{_REL_CORE}" Target="docProps/core.xml"/>'
            f'<Relationship Id="rId3" Type="{_REL_APP}" Target="docProps/app.xml"/>'
            '</Relationships>')


def _document_xml() -> str:
    # A single "No Style" stylesheet (ID 0) so the document's default style references resolve.
    style0 = (
        '<StyleSheet ID="0" NameU="No Style" Name="No Style">'
        '<Cell N="EnableLineProps" V="1"/><Cell N="EnableFillProps" V="1"/><Cell N="EnableTextProps" V="1"/>'
        '<Cell N="LineWeight" V="0.01"/><Cell N="LineColor" V="#000000"/><Cell N="LinePattern" V="1"/>'
        '<Cell N="FillForegnd" V="#ffffff"/><Cell N="FillPattern" V="1"/>'
        '<Section N="Character"><Row IX="0"><Cell N="Size" V="0.1389"/><Cell N="Color" V="#000000"/>'
        '<Cell N="Style" V="0"/></Row></Section>'
        '</StyleSheet>'
    )
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<VisioDocument xmlns="{_NS_MAIN}" xmlns:r="{_NS_R}" xml:space="preserve">'
            '<DocumentSettings TopPage="0" DefaultTextStyle="0" DefaultLineStyle="0" DefaultFillStyle="0" '
            'DefaultGuideStyle="0"><GlueSettings>9</GlueSettings><SnapSettings>65847</SnapSettings>'
            '<DynamicGridEnabled>1</DynamicGridEnabled><ProtectStyles>0</ProtectStyles></DocumentSettings>'
            f'<StyleSheets>{style0}</StyleSheets></VisioDocument>')


def _document_rels() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL_PAGES}" Target="pages/pages.xml"/>'
            '</Relationships>')


def _pages_xml(pages: list[Page]) -> str:
    out = []
    names_seen: dict[str, int] = {}
    for i, p in enumerate(pages):
        name = p.name or f"Page-{i + 1}"
        names_seen[name] = names_seen.get(name, 0) + 1
        if names_seen[name] > 1:  # Visio needs unique page names
            name = f"{name} ({names_seen[name]})"
        sheet = (
            '<PageSheet>'
            f'<Cell N="PageWidth" V="{_f(p.w)}"/><Cell N="PageHeight" V="{_f(p.h)}"/>'
            '<Cell N="ShdwOffsetX" V="0.125"/><Cell N="ShdwOffsetY" V="-0.125"/>'
            '<Cell N="PageScale" V="1"/><Cell N="DrawingScale" V="1"/>'
            '<Cell N="DrawingSizeType" V="3"/><Cell N="DrawingScaleType" V="0"/>'
            '</PageSheet>'
        )
        out.append(
            f'<Page ID="{i}" NameU="{_a(name)}" Name="{_a(name)}" ViewScale="-1" '
            f'ViewCenterX="{_f(p.w / 2)}" ViewCenterY="{_f(p.h / 2)}">{sheet}'
            f'<Rel r:id="rId{i + 1}"/></Page>'
        )
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Pages xmlns="{_NS_MAIN}" xmlns:r="{_NS_R}" xml:space="preserve">{"".join(out)}</Pages>')


def _pages_rels(n_pages: int) -> str:
    rels = "".join(
        f'<Relationship Id="rId{i + 1}" Type="{_REL_PAGE}" Target="page{i + 1}.xml"/>' for i in range(n_pages)
    )
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')


def _core_props() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>CIA Architecture</dc:title><dc:creator>CIA</dc:creator></cp:coreProperties>')


def _app_props() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
            '<Application>CIA</Application></Properties>')


def write_vsdx(pages: list[Page], out: Path) -> Path:
    """Write ``pages`` to a Microsoft Visio ``.vsdx`` package at ``out``. Returns ``out``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    n = len(pages)
    parts: dict[str, str] = {
        "[Content_Types].xml": _content_types(n),
        "_rels/.rels": _root_rels(),
        "docProps/core.xml": _core_props(),
        "docProps/app.xml": _app_props(),
        "visio/document.xml": _document_xml(),
        "visio/_rels/document.xml.rels": _document_rels(),
        "visio/pages/pages.xml": _pages_xml(pages),
        "visio/pages/_rels/pages.xml.rels": _pages_rels(n),
    }
    for i, p in enumerate(pages):
        parts[f"visio/pages/page{i + 1}.xml"] = _page_contents(p)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return out


def build_architecture_vsdx(session: Session, ctx: Any, path: Path, max_project_pages: int = 8) -> Path | None:
    """Build CIA_Architecture_<RUN>.vsdx (native Visio) from the run's projects, components and schema.

    Same pages as the .drawio output (``build_pages``), rendered as native Visio shapes so the file opens
    directly in Visio as editable geometry. Returns the path, or None when there are no projects to draw.
    """
    pages = build_pages(session, ctx, max_project_pages)
    if not pages:
        return None
    return write_vsdx(pages, path)
