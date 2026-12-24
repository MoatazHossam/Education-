"""Native Microsoft Visio (.vsdx) output for a run's architecture.

A ``.vsdx`` is an OPC package (a ZIP of XML parts, like .docx/.xlsx) using the Visio 2012 "main" schema.
Unlike an SVG — which Visio imports as a single flat picture — this emits real Visio **shapes** (rectangles
with text) joined by right-angle connector lines, so the diagram opens in Visio as editable geometry you can
move and restyle. The pages are exactly the ones ``cia.reporting.drawio`` builds (``build_pages``): a portfolio
map and, per top project, a component map, an ERD and a level-1 DFD; only the renderer differs.

Relationships are drawn as self-contained 2-D polylines routed border-to-border with right angles
(horizontal/vertical segments, a horizontal label on a white background), so each line visibly joins its two
entity boxes and reads clearly — rather than as a diagonal, or as a glued connector that depends on Visio
re-routing it on open. Each page is sized to its own content so the whole diagram fits without overflowing.

Visio validates the package strictly (it rejects a file with "some parts are missing or invalid" if the
document part lacks its stylesheets, ``windows.xml`` is missing, or a shape omits the cells it expects), so the
fixed parts — ``document.xml`` (with the full default stylesheet set + document sheet) and ``windows.xml`` —
are shipped verbatim as templates under ``reporting/templates/`` and the shapes mirror the exact cell layout
Visio writes: ``LineStyle/FillStyle/TextStyle`` references, ``ObjType`` and a ``Geometry`` section with the
expected flag cells. Shape text is kept to a single character run because Visio renders multi-run text (per-line
``<cp>`` references) at a broken tiny size. Dependency-free: the package is assembled with the standard-library
``zipfile`` and hand-written XML.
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
_CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
_CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
_CT_CUSTOM = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
_REL_DOC = "http://schemas.microsoft.com/visio/2010/relationships/document"
_REL_PAGES = "http://schemas.microsoft.com/visio/2010/relationships/pages"
_REL_PAGE = "http://schemas.microsoft.com/visio/2010/relationships/page"
_REL_WINDOWS = "http://schemas.microsoft.com/visio/2010/relationships/windows"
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
def _text_sections(lines: list[str], *, size_pt: float, color: str, align: int, bold: bool) -> tuple[str, str]:
    """A single-run Character/Paragraph section and the <Text> for a shape's whole text (title + rows).

    One size and style for the entire shape, on purpose: Visio renders *multi-run* text — a <Text> that
    references more than one Character row via per-line ``<cp IX>`` markers — with every run after the first
    collapsed to a broken, unreadably tiny size (confirmed against Visio; LibreOffice tolerates it). Keeping
    each shape to a single character run is the only layout that renders correctly in Visio, so hierarchy is
    carried by separate shapes (banner / entity / note), not by per-line formatting inside one shape."""
    char = ('<Section N="Character">'
            f'<Row IX="0"><Cell N="Size" V="{_f(size_pt * _PT)}"/><Cell N="Style" V="{1 if bold else 0}"/>'
            f'<Cell N="Color" V="{_a(color)}"/></Row></Section>')
    para = f'<Section N="Paragraph"><Row IX="0"><Cell N="HorzAlign" V="{align}"/></Row></Section>'
    body = _x("\n".join(lines))
    return char + para, f'<Text><pp IX="0"/><cp IX="0"/>{body}</Text>'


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
        size_pt, color, bold = 13.0, BANNER_TEXT, True
        align, valign, line_w, rounding = 0, 1, 0.0, 0.0
        fill, line = n.fill, n.fill
    elif n.shape == "note":
        size_pt, color, bold = 9.5, "#5B4E00", False
        align, valign, line_w, rounding = 0, 0, 0.0104, 0.0625
        fill, line = n.fill, n.line
    else:
        size_pt, color, bold = 10.0, "#1F2A3A", False
        centered = n.align != "left"
        align, valign, line_w, rounding = (1 if centered else 0), (1 if centered else 0), 0.0104, 0.0625
        fill, line = n.fill, n.line
    # One character run per shape: Visio renders multi-run text (per-line <cp>) at a broken tiny size.
    sections, text = _text_sections([n.title, *n.rows], size_pt=size_pt, color=color, align=align, bold=bold)
    cells = (
        f'<Cell N="PinX" V="{_f(cx)}"/><Cell N="PinY" V="{_f(cy)}"/>'
        f'<Cell N="Width" V="{_f(n.w)}"/><Cell N="Height" V="{_f(n.h)}"/>'
        f'<Cell N="LocPinX" V="{_f(n.w / 2)}" F="Width*0.5"/><Cell N="LocPinY" V="{_f(n.h / 2)}" F="Height*0.5"/>'
        '<Cell N="Angle" V="0"/><Cell N="FlipX" V="0"/><Cell N="FlipY" V="0"/>'
        '<Cell N="ResizeMode" V="0"/><Cell N="ObjType" V="1"/>'
        f'<Cell N="FillForegnd" V="{_a(fill)}"/><Cell N="FillPattern" V="1"/>'
        f'<Cell N="LineColor" V="{_a(line)}"/><Cell N="LineWeight" V="{_f(line_w)}"/>'
        f'<Cell N="LinePattern" V="{0 if line_w == 0 else 1}"/><Cell N="Rounding" V="{_f(rounding)}"/>'
        f'<Cell N="VerticalAlign" V="{valign}"/>'
    )
    return (f'<Shape ID="{sid}" Type="Shape" LineStyle="3" FillStyle="3" TextStyle="3">'
            + cells + sections + _geom_rect() + text + "</Shape>")


def _card_strokes(tip: tuple[float, float], nxt: tuple[float, float], kind: str) -> list[list[tuple[float, float]]]:
    """Crow's-foot / bar cardinality marks at ``tip`` (on the entity border), pointing along ``tip``->``nxt``.

    ``kind`` "ERmany" -> a crow's foot (three prongs = many); "ERone" -> a single bar (= one). Returns a list of
    extra strokes (each a list of page-coordinate points) to add to the connector geometry."""
    tx, ty = tip
    dx, dy = nxt[0] - tx, nxt[1] - ty
    d = (dx * dx + dy * dy) ** 0.5
    if d < 1e-6:
        return []
    ux, uy = dx / d, dy / d          # unit vector along the line, into the diagram
    px, py = -uy, ux                 # unit perpendicular (along the entity border)
    if kind == "ERmany":             # crow's foot: apex out on the line, three prongs onto the border
        lng, wid = 0.24, 0.13
        apex = (tx + ux * lng, ty + uy * lng)
        return [[apex, (tx + px * wid, ty + py * wid)], [apex, tip], [apex, (tx - px * wid, ty - py * wid)]]
    if kind == "ERone":              # single bar across the line, a short way off the border
        off, half = 0.13, 0.11
        c = (tx + ux * off, ty + uy * off)
        return [[(c[0] + px * half, c[1] + py * half), (c[0] - px * half, c[1] - py * half)]]
    return []


def _connector_xml(sid: int, bx: float, by: float, ex: float, ey: float, e: Edge) -> str:
    """A right-angle connector drawn as a 2-D polyline from the source border (bx,by) to the dest border
    (ex,ey) through a right-angle "Z" (page coords, Visio bottom-left origin).

    Drawn unrotated (Angle 0) so the relationship label stays horizontal and legible, and as a self-contained
    polyline (no connector master) so the exact route is what the file carries — the line visibly joins the two
    entity borders instead of relying on Visio re-routing a glued connector on open. Crow's-foot / bar cardinality
    marks are drawn into the geometry at each end: a crow's foot = "many", a single bar = "one" (so a classic
    foreign key reads as many-to-one, and a unique/PK foreign key as one-to-one)."""
    pts = _elbow(bx, by, ex, ey)
    # ER edges carry crow's-foot / bar cardinality marks drawn into the geometry (no arrowheads); other edges
    # (e.g. DFD flows) keep a plain arrowhead at the "block" end. ``e.start`` is the child/FK end (pts[0]),
    # ``e.end`` the parent end (pts[-1]).
    er = e.start in ("ERone", "ERmany") or e.end in ("ERone", "ERmany")
    strokes = [pts]
    if er:
        begin_arrow = end_arrow = 0
        strokes += _card_strokes(pts[0], pts[1], e.start)
        strokes += _card_strokes(pts[-1], pts[-2], e.end)
    else:
        begin_arrow = 3 if e.start == "block" else 0
        end_arrow = 3 if e.end == "block" else 0
    allpts = [p for s in strokes for p in s]
    xs = [p[0] for p in allpts]
    ys = [p[1] for p in allpts]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    w = max(maxx - minx, 0.01)
    h = max(maxy - miny, 0.01)
    line_pat = 2 if e.dashed else 1
    # Pin the shape by its centre (LocPin = half width/height), the same convention the entity boxes use and
    # that Visio renders reliably — a corner pin (LocPin 0) gets mis-placed. Geometry stays in the bbox's
    # lower-left local frame, so local (px-minx, py-miny) still lands at page (px, py).
    cells = (
        f'<Cell N="PinX" V="{_f((minx + maxx) / 2)}"/><Cell N="PinY" V="{_f((miny + maxy) / 2)}"/>'
        f'<Cell N="Width" V="{_f(w)}"/><Cell N="Height" V="{_f(h)}"/>'
        f'<Cell N="LocPinX" V="{_f(w / 2)}" F="Width*0.5"/><Cell N="LocPinY" V="{_f(h / 2)}" F="Height*0.5"/>'
        '<Cell N="Angle" V="0"/><Cell N="FlipX" V="0"/><Cell N="FlipY" V="0"/>'
        '<Cell N="ResizeMode" V="0"/><Cell N="ObjType" V="1"/>'
        f'<Cell N="LineColor" V="{_a(e.color)}"/><Cell N="LineWeight" V="0.0104"/><Cell N="LinePattern" V="{line_pat}"/>'
        f'<Cell N="BeginArrow" V="{begin_arrow}"/><Cell N="EndArrow" V="{end_arrow}"/>'
        '<Cell N="BeginArrowSize" V="1"/><Cell N="EndArrowSize" V="1"/>'
        '<Cell N="TextBkgnd" V="#FFFFFF"/>'
    )
    sections_geom = []
    for gi, stroke in enumerate(strokes):
        gr = [f'<Row T="MoveTo" IX="1"><Cell N="X" V="{_f(stroke[0][0] - minx)}"/><Cell N="Y" V="{_f(stroke[0][1] - miny)}"/></Row>']
        for i, (px, py) in enumerate(stroke[1:], start=2):
            gr.append(f'<Row T="LineTo" IX="{i}"><Cell N="X" V="{_f(px - minx)}"/><Cell N="Y" V="{_f(py - miny)}"/></Row>')
        sections_geom.append(f'<Section N="Geometry" IX="{gi}"><Cell N="NoFill" V="1"/><Cell N="NoLine" V="0"/>'
                             '<Cell N="NoShow" V="0"/><Cell N="NoSnap" V="0"/><Cell N="NoQuickDrag" V="0"/>'
                             + "".join(gr) + "</Section>")
    geom = "".join(sections_geom)
    text = ""
    txtform = ""
    if e.label:
        label = e.label if len(e.label) <= 22 else e.label[:21] + "\u2026"
        sections, t = _text_sections([label], size_pt=8.0, color="#555555", align=1, bold=False)
        text = sections + t
        # Give the label its own text block, a fixed horizontal width centred on the connector, so it never
        # inherits the shape's bounding box. A vertical connector has a near-zero-width box, which otherwise
        # wraps the label to one character per line (an unreadable vertical stack) in Visio.
        tw = max(len(label) * 0.075 + 0.1, 0.7)
        th = 0.22
        txtform = (
            f'<Cell N="TxtWidth" V="{_f(tw)}"/><Cell N="TxtHeight" V="{_f(th)}"/>'
            f'<Cell N="TxtPinX" V="{_f(w / 2)}" F="Width*0.5"/><Cell N="TxtPinY" V="{_f(h / 2)}" F="Height*0.5"/>'
            f'<Cell N="TxtLocPinX" V="{_f(tw / 2)}" F="TxtWidth*0.5"/><Cell N="TxtLocPinY" V="{_f(th / 2)}" F="TxtHeight*0.5"/>'
            '<Cell N="TxtAngle" V="0"/>'
        )
    return (f'<Shape ID="{sid}" Type="Shape" LineStyle="3" FillStyle="3" TextStyle="3">'
            + cells + txtform + geom + text + "</Shape>")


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

    # Draw connectors last so their lines sit above the entity fills. Each runs border-to-border between its
    # two entity shapes, so the relationship is visible without Visio having to re-route anything.
    for e in page.edges:
        if e.a not in geom or e.b not in geom or e.a == e.b:
            continue
        ax, ay, aw, ah, _ = geom[e.a]
        bxc, byc, bw, bh, _ = geom[e.b]
        bx, by = _border_point(ax, ay, aw, ah, bxc, byc)
        ex, ey = _border_point(bxc, byc, bw, bh, ax, ay)
        shapes.append(_connector_xml(sid, bx, by, ex, ey, e))
        sid += 1

    body = "<Shapes>" + "".join(shapes) + "</Shapes>"
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<PageContents xmlns="{_NS_MAIN}" xmlns:r="{_NS_R}" xml:space="preserve">{body}</PageContents>')


# ------------------------------------------------------------------ package parts
def _content_types(n_pages: int) -> str:
    overrides = [
        f'<Override PartName="/visio/document.xml" ContentType="{_CT_DOC}"/>',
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
            f'<Relationship Id="rId2" Type="{_REL_PAGES}" Target="pages/pages.xml"/>'
            f'<Relationship Id="rId3" Type="{_REL_WINDOWS}" Target="windows.xml"/>'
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
    for p in pages:  # size each page to its content before pages.xml is written (fit-to-content, not 10x10)
        _finalize(p)
    parts: dict[str, str] = {
        "[Content_Types].xml": _content_types(n),
        "_rels/.rels": _root_rels(),
        "docProps/core.xml": _core_props(),
        "docProps/app.xml": _app_props(),
        "docProps/custom.xml": _custom_props(),
        "visio/document.xml": _template("vsdx_document.xml"),
        "visio/windows.xml": _template("vsdx_windows.xml"),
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
