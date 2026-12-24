"""Native Microsoft Visio (.vsdx) output for a run's architecture.

A ``.vsdx`` is an OPC package (a ZIP of XML parts, like .docx/.xlsx) using the Visio 2012 "main" schema.
Unlike an SVG — which Visio imports as a single flat picture — this emits real Visio **shapes** (rectangles
with text) joined by native **dynamic connectors**, so the diagram opens in Visio as editable geometry you can
move, restyle and re-route. The pages are exactly the ones ``cia.reporting.drawio`` builds (``build_pages``):
a portfolio map and, per top project, a component map, an ERD and a level-1 DFD; only the renderer differs.

Relationships use Visio's built-in **Dynamic connector** master (shipped as a template), glued to both entity
shapes with ``<Connect>`` + ``_WALKGLUE``/``_XFTRIGGER`` formulas. So each line stays attached when a table is
moved and Visio can auto-route it ("Re-Layout Page"); the stored route is a right-angle "Z" with a horizontal
label, so it already reads cleanly on open rather than as a diagonal crossing the boxes.

Visio validates the package strictly (it rejects a file with "some parts are missing or invalid" if the
document part lacks its stylesheets, ``windows.xml`` or the master is missing, or a shape omits the cells it
expects), so the fixed parts — ``document.xml`` (with the full default stylesheet set + document sheet),
``windows.xml`` and the connector ``masters`` — are shipped verbatim as templates under ``reporting/templates/``
and the shapes mirror the exact cell layout Visio writes: ``LineStyle/FillStyle/TextStyle`` references,
``ObjType`` and a ``Geometry`` section with the expected flag cells. Dependency-free: the package is assembled
with the standard-library ``zipfile`` and hand-written XML.
"""

from __future__ import annotations

import html
import zipfile
from functools import cache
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

_TEMPLATES = Path(__file__).resolve().parent / "templates"

# OPC content types and relationship types for a Visio drawing package.
_CT_DOC = "application/vnd.ms-visio.drawing.main+xml"
_CT_PAGES = "application/vnd.ms-visio.pages+xml"
_CT_PAGE = "application/vnd.ms-visio.page+xml"
_CT_WINDOWS = "application/vnd.ms-visio.windows+xml"
_CT_MASTERS = "application/vnd.ms-visio.masters+xml"
_CT_MASTER = "application/vnd.ms-visio.master+xml"
_CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
_CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
_CT_CUSTOM = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
_REL_DOC = "http://schemas.microsoft.com/visio/2010/relationships/document"
_REL_PAGES = "http://schemas.microsoft.com/visio/2010/relationships/pages"
_REL_PAGE = "http://schemas.microsoft.com/visio/2010/relationships/page"
_REL_WINDOWS = "http://schemas.microsoft.com/visio/2010/relationships/windows"
_REL_MASTERS = "http://schemas.microsoft.com/visio/2010/relationships/masters"
_REL_MASTER = "http://schemas.microsoft.com/visio/2010/relationships/master"
_REL_CORE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
_REL_APP = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties"
_REL_CUSTOM = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"
_NS_MAIN = "http://schemas.microsoft.com/office/visio/2012/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

_PT = 1.0 / 72.0  # points -> inches (Visio stores font size in inches)


@cache
def _template(name: str) -> str:
    return (_TEMPLATES / name).read_text(encoding="utf-8")


def _x(s: Any) -> str:
    return html.escape(str(s), quote=False)


def _a(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _f(v: float) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") or "0"


def _border_point(cx: float, cy: float, w: float, h: float, tx: float, ty: float) -> tuple[float, float]:
    """Point on the border of the box centred at (cx,cy) in the direction of (tx,ty)."""
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    sx = (w / 2) / abs(dx) if dx else float("inf")
    sy = (h / 2) / abs(dy) if dy else float("inf")
    t = min(sx, sy)
    return cx + dx * t, cy + dy * t


def _elbow(bx: float, by: float, ex: float, ey: float) -> list[tuple[float, float]]:
    """A right-angle "Z" route (page coords) from (bx,by) to (ex,ey): out one way, across, in the other."""
    dx, dy = ex - bx, ey - by
    if abs(dx) >= abs(dy):  # side-by-side: horizontal-first
        mx = bx + dx / 2
        pts = [(bx, by), (mx, by), (mx, ey), (ex, ey)]
    else:  # stacked: vertical-first
        my = by + dy / 2
        pts = [(bx, by), (bx, my), (ex, my), (ex, ey)]
    out: list[tuple[float, float]] = []
    for p in pts:  # drop consecutive duplicates (aligned boxes)
        if not out or abs(out[-1][0] - p[0]) > 1e-6 or abs(out[-1][1] - p[1]) > 1e-6:
            out.append(p)
    return out if len(out) >= 2 else [(bx, by), (ex, ey)]


# ------------------------------------------------------------------ text runs
def _text_sections(title: str, rows: list[str], *, title_pt: float, body_pt: float, title_color: str,
                   body_color: str, align: int, bold_rows: set[int]) -> tuple[str, str]:
    """Character + Paragraph sections and the <Text> run (bold title, optional bold rows)."""
    char = (
        '<Section N="Character">'
        f'<Row IX="0"><Cell N="Size" V="{_f(title_pt * _PT)}"/><Cell N="Style" V="1"/><Cell N="Color" V="{_a(title_color)}"/></Row>'
        f'<Row IX="1"><Cell N="Size" V="{_f(body_pt * _PT)}"/><Cell N="Style" V="0"/><Cell N="Color" V="{_a(body_color)}"/></Row>'
        f'<Row IX="2"><Cell N="Size" V="{_f(body_pt * _PT)}"/><Cell N="Style" V="1"/><Cell N="Color" V="{_a(body_color)}"/></Row>'
        '</Section>'
    )
    para = f'<Section N="Paragraph"><Row IX="0"><Cell N="HorzAlign" V="{align}"/></Row></Section>'
    parts = [f'<pp IX="0"/><cp IX="0"/>{_x(title)}']
    for j, r in enumerate(rows):
        parts.append("\n" + f'<cp IX="{2 if j in bold_rows else 1}"/>' + _x(r))
    return char + para, "<Text>" + "".join(parts) + "</Text>"


def _geom_rect() -> str:
    return (
        '<Section N="Geometry" IX="0"><Cell N="NoFill" V="0"/><Cell N="NoLine" V="0"/><Cell N="NoShow" V="0"/>'
        '<Cell N="NoSnap" V="0"/><Cell N="NoQuickDrag" V="0"/>'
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
    if n.shape == "banner":
        title_pt, body_pt, title_color, body_color = 15.0, 10.0, BANNER_TEXT, BANNER_TEXT
        align, valign, line_w, rounding = 0, 1, 0.0, 0.0
        fill, line = n.fill, n.fill
    elif n.shape == "note":
        title_pt, body_pt, title_color, body_color = 10.0, 10.0, "#5B4E00", "#5B4E00"
        align, valign, line_w, rounding = 0, 0, 0.0104, 0.0625
        fill, line = n.fill, n.line
    else:
        title_pt, body_pt, title_color, body_color = 12.0, 10.0, "#1F2A3A", "#333333"
        centered = n.align != "left"
        align, valign, line_w, rounding = (1 if centered else 0), (1 if centered else 0), 0.0104, 0.0625
        fill, line = n.fill, n.line
    bold_rows = {j for j, r in enumerate(n.rows) if str(r).strip().endswith("(PK)")}
    sections, text = _text_sections(n.title, n.rows, title_pt=title_pt, body_pt=body_pt, title_color=title_color,
                                    body_color=body_color, align=align, bold_rows=bold_rows)
    cells = (
        f'<Cell N="PinX" V="{_f(cx)}"/><Cell N="PinY" V="{_f(cy)}"/>'
        f'<Cell N="Width" V="{_f(n.w)}"/><Cell N="Height" V="{_f(n.h)}"/>'
        '<Cell N="LocPinX" V="0" F="Width*0.5"/><Cell N="LocPinY" V="0" F="Height*0.5"/>'
        '<Cell N="Angle" V="0"/><Cell N="FlipX" V="0"/><Cell N="FlipY" V="0"/>'
        '<Cell N="ResizeMode" V="0"/><Cell N="ObjType" V="1"/>'
        f'<Cell N="FillForegnd" V="{_a(fill)}"/><Cell N="FillPattern" V="1"/>'
        f'<Cell N="LineColor" V="{_a(line)}"/><Cell N="LineWeight" V="{_f(line_w)}"/>'
        f'<Cell N="LinePattern" V="{0 if line_w == 0 else 1}"/><Cell N="Rounding" V="{_f(rounding)}"/>'
        f'<Cell N="VerticalAlign" V="{valign}"/>'
    )
    return (f'<Shape ID="{sid}" Type="Shape" LineStyle="3" FillStyle="3" TextStyle="3">'
            + cells + sections + _geom_rect() + text + "</Shape>")


def _connector_xml(sid: int, bx: float, by: float, ex: float, ey: float,
                   src_id: int, dst_id: int, e: Edge) -> str:
    """A native Visio **dynamic connector** (``Master='2'``) glued to the two entity shapes.

    Begin/End follow the glued shapes (``_WALKGLUE`` / ``_XFTRIGGER``), so the line stays attached when a
    table is moved and Visio can re-route it ("Re-Layout Page"). The stored geometry is a right-angle "Z" so
    it already reads cleanly on open. Coordinates are Visio inches (bottom-left origin)."""
    dx, dy = ex - bx, ey - by
    pts = _elbow(bx, by, ex, ey)
    # Local frame: origin (0,0) is the Begin point, so a local point = page point minus Begin.
    rows = [f'<Row T="MoveTo" IX="1"><Cell N="X" V="{_f(pts[0][0] - bx)}"/><Cell N="Y" V="{_f(pts[0][1] - by)}"/></Row>']
    for i, (px, py) in enumerate(pts[1:], start=2):
        rows.append(f'<Row T="LineTo" IX="{i}"><Cell N="X" V="{_f(px - bx)}"/><Cell N="Y" V="{_f(py - by)}"/></Row>')
    if len(rows) < 3:  # master defines 3 geometry rows; delete any we don't use
        rows += [f'<Row T="LineTo" IX="{i}" Del="1"/>' for i in range(len(rows) + 1, 4)]
    end_arrow = 0 if e.end == "none" else 3  # arrow at the parent ("one") end; no crow's foot at the child end
    begin_arrow = 0
    line_pat = 2 if e.dashed else 1
    cells = (
        f'<Cell N="PinX" V="{_f((bx + ex) / 2)}" F="Inh"/><Cell N="PinY" V="{_f((by + ey) / 2)}" F="Inh"/>'
        f'<Cell N="Width" V="{_f(dx)}" F="GUARD(EndX-BeginX)"/><Cell N="Height" V="{_f(dy)}" F="GUARD(EndY-BeginY)"/>'
        f'<Cell N="LocPinX" V="{_f(dx / 2)}" F="Inh"/><Cell N="LocPinY" V="{_f(dy / 2)}" F="Inh"/>'
        f'<Cell N="BeginX" V="{_f(bx)}" F="_WALKGLUE(BegTrigger,EndTrigger,WalkPreference)"/>'
        f'<Cell N="BeginY" V="{_f(by)}" F="_WALKGLUE(BegTrigger,EndTrigger,WalkPreference)"/>'
        f'<Cell N="EndX" V="{_f(ex)}" F="_WALKGLUE(EndTrigger,BegTrigger,WalkPreference)"/>'
        f'<Cell N="EndY" V="{_f(ey)}" F="_WALKGLUE(EndTrigger,BegTrigger,WalkPreference)"/>'
        f'<Cell N="BegTrigger" V="2" F="_XFTRIGGER(Sheet.{src_id}!EventXFMod)"/>'
        f'<Cell N="EndTrigger" V="2" F="_XFTRIGGER(Sheet.{dst_id}!EventXFMod)"/>'
        '<Cell N="ConFixedCode" V="6"/><Cell N="ConLineRouteExt" V="1"/><Cell N="ShapeRouteStyle" V="16"/>'
        f'<Cell N="LineColor" V="{_a(e.color)}"/><Cell N="LineWeight" V="0.0104"/><Cell N="LinePattern" V="{line_pat}"/>'
        f'<Cell N="BeginArrow" V="{begin_arrow}"/><Cell N="EndArrow" V="{end_arrow}"/>'
        '<Cell N="BeginArrowSize" V="1"/><Cell N="EndArrowSize" V="1"/>'
        '<Cell N="TextBkgnd" V="#FFFFFF"/><Cell N="TxtAngle" V="0"/>'
    )
    geom = ('<Section N="Geometry" IX="0"><Cell N="NoFill" V="1"/><Cell N="NoLine" V="0"/><Cell N="NoShow" V="0"/>'
            '<Cell N="NoSnap" V="0"/><Cell N="NoQuickDrag" V="0"/>' + "".join(rows) + "</Section>")
    text = ""
    if e.label:
        label = e.label if len(e.label) <= 22 else e.label[:21] + "\u2026"
        sections, t = _text_sections(label, [], title_pt=8.0, body_pt=8.0, title_color="#555555",
                                     body_color="#555555", align=1, bold_rows=set())
        text = sections + t
    return (f'<Shape ID="{sid}" NameU="Dynamic connector" Name="Dynamic connector" Type="Shape" Master="2">'
            + cells + geom + text + "</Shape>")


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

    content_ids = {x.nid for x in page.nodes}
    sid = 1
    shapes: list[str] = []
    geom: dict[str, tuple[float, float, float, float, int]] = {}  # nid -> (cx, cy, w, h, shape_id)
    for n in [banner, *page.nodes, *extra]:
        shapes.append(_shape_xml(sid, n, page.h))
        if n.nid in content_ids:
            geom[n.nid] = (n.x + n.w / 2, page.h - (n.y + n.h / 2), n.w, n.h, sid)
        sid += 1

    # Draw connectors last so their lines sit above the entity fills, and glue each to its two shapes.
    connects: list[str] = []
    for e in page.edges:
        if e.a not in geom or e.b not in geom or e.a == e.b:
            continue
        ax, ay, aw, ah, aid = geom[e.a]
        bxc, byc, bw, bh, bid = geom[e.b]
        bx, by = _border_point(ax, ay, aw, ah, bxc, byc)
        ex, ey = _border_point(bxc, byc, bw, bh, ax, ay)
        shapes.append(_connector_xml(sid, bx, by, ex, ey, aid, bid, e))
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
        f'<Override PartName="/visio/masters/masters.xml" ContentType="{_CT_MASTERS}"/>',
        f'<Override PartName="/visio/masters/master1.xml" ContentType="{_CT_MASTER}"/>',
        f'<Override PartName="/visio/pages/pages.xml" ContentType="{_CT_PAGES}"/>',
        f'<Override PartName="/visio/windows.xml" ContentType="{_CT_WINDOWS}"/>',
        f'<Override PartName="/docProps/core.xml" ContentType="{_CT_CORE}"/>',
        f'<Override PartName="/docProps/app.xml" ContentType="{_CT_APP}"/>',
        f'<Override PartName="/docProps/custom.xml" ContentType="{_CT_CUSTOM}"/>',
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
            f'<Relationship Id="rId3" Type="{_REL_CORE}" Target="docProps/core.xml"/>'
            f'<Relationship Id="rId4" Type="{_REL_APP}" Target="docProps/app.xml"/>'
            f'<Relationship Id="rId5" Type="{_REL_CUSTOM}" Target="docProps/custom.xml"/>'
            '</Relationships>')


def _document_rels() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL_MASTERS}" Target="masters/masters.xml"/>'
            f'<Relationship Id="rId2" Type="{_REL_PAGES}" Target="pages/pages.xml"/>'
            f'<Relationship Id="rId3" Type="{_REL_WINDOWS}" Target="windows.xml"/>'
            '</Relationships>')


def _masters_rels() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL_MASTER}" Target="master1.xml"/>'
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
            '<PageSheet LineStyle="0" FillStyle="0" TextStyle="0">'
            f'<Cell N="PageWidth" V="{_f(p.w)}"/><Cell N="PageHeight" V="{_f(p.h)}"/>'
            '<Cell N="ShdwOffsetX" V="0.125"/><Cell N="ShdwOffsetY" V="-0.125"/>'
            '<Cell N="PageScale" V="1"/><Cell N="DrawingScale" V="1"/>'
            '<Cell N="DrawingSizeType" V="0"/><Cell N="DrawingScaleType" V="0"/>'
            '<Cell N="InhibitSnap" V="0"/><Cell N="UIVisibility" V="0"/>'
            '<Cell N="ShdwType" V="0"/><Cell N="ShdwObliqueAngle" V="0"/><Cell N="ShdwScaleFactor" V="1"/>'
            '<Cell N="DrawingResizeType" V="1"/><Cell N="PageShapeSplit" V="1"/>'
            '<Section N="Layer"><Row IX="0"><Cell N="Name" V="Connector"/><Cell N="Color" V="255"/>'
            '<Cell N="Status" V="0"/><Cell N="Visible" V="1"/><Cell N="Print" V="1"/><Cell N="Active" V="0"/>'
            '<Cell N="Lock" V="0"/><Cell N="Snap" V="1"/><Cell N="Glue" V="1"/><Cell N="NameUniv" V="Connector"/>'
            '<Cell N="ColorTrans" V="0"/></Row></Section>'
            '</PageSheet>'
        )
        out.append(
            f'<Page ID="{i}" NameU="{_a(name)}" Name="{_a(name)}" ViewScale="1" '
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
            '<Application>Microsoft Visio</Application></Properties>')


def _custom_props() -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
            'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="_VPID_ALTERNATENAMES">'
            '<vt:lpwstr/></property></Properties>')


def write_vsdx(pages: list[Page], out: Path) -> Path:
    """Write ``pages`` to a Microsoft Visio ``.vsdx`` package at ``out``. Returns ``out``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    n = len(pages)
    parts: dict[str, str] = {
        "[Content_Types].xml": _content_types(n),
        "_rels/.rels": _root_rels(),
        "docProps/core.xml": _core_props(),
        "docProps/app.xml": _app_props(),
        "docProps/custom.xml": _custom_props(),
        "visio/document.xml": _template("vsdx_document.xml"),
        "visio/windows.xml": _template("vsdx_windows.xml"),
        "visio/_rels/document.xml.rels": _document_rels(),
        "visio/masters/masters.xml": _template("vsdx_masters.xml"),
        "visio/masters/master1.xml": _template("vsdx_master1.xml"),
        "visio/masters/_rels/masters.xml.rels": _masters_rels(),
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
