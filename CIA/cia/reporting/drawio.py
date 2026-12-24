"""draw.io (.drawio / mxGraph) output for a run's architecture.

draw.io files open for free in diagrams.net (web / desktop / the VS Code extension). This module is a
small, dependency-free emitter plus ``build_architecture_drawio`` that turns a run's projects, their
cross-project similarity and their architecture components into a multi-page .drawio produced alongside
the other reports (``CIA_Architecture_<RUN>.drawio``): a portfolio map, and for the largest projects a
component map, an ERD (tables + foreign keys) and a level-1 DFD, each emitted only where the static
analysis found the matching evidence.

``build_pages`` is the format-independent page model; ``cia.reporting.vsdx`` renders the same pages to a
native Microsoft Visio ``.vsdx`` file (``CIA_Architecture_<RUN>.vsdx``), which opens directly in Visio as
editable shapes. (diagrams.net can also export a .drawio to VSDX via File -> Export as -> VSDX; exporting
to SVG instead yields a flat picture, not Visio shapes.)

Layout aims to look professional in diagrams.net out of the box:
- every box is sized to its content (fit-to-text width) with wrap-aware height, so nothing is clipped and
  there are no huge near-empty boxes;
- ERDs render as proper entity tables (a coloured header bar + one row per column, primary keys marked)
  joined by crow's-foot foreign-key edges;
- each page carries a title banner and a short legend note, and the canvas is cropped tight to the content
  so the diagram opens at a sensible zoom.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

S = 64.0  # inches -> drawio units (1 inch = 64 px)

# Vertical metrics for a normal box (inches).
TITLE_H = 0.36
LINE_H = 0.22
PAD = 0.18
# Entity-table (ERD) metrics.
ER_HEADER = 0.44
ER_ROW = 0.30
# Average glyph width (inches) used for fit-to-content width and wrap estimation at ~11px.
CHAR_W = 0.082
SIDE_PAD = 0.42  # horizontal text padding inside a box (inches)

# ---- palette (one coherent, professional scheme) -------------------------------------------------
NAVY = "#1F3A5F"
BANNER_FILL = "#1F3A5F"
BANNER_TEXT = "#FFFFFF"
PROJ_FILL, PROJ_LINE = "#EAF1FB", "#2E5C9A"
HUB_FILL, HUB_LINE = "#D6E4F7", "#1F3A5F"
KIND_FILL, KIND_LINE = "#E8F3E2", "#4E8A4E"
ER_FILL, ER_LINE, ER_HEADER_FILL = "#FCE4D6", "#C55A11", "#F3C9A8"
STORE_FILL, STORE_LINE = "#FCE4D6", "#C55A11"
QUEUE_FILL, QUEUE_LINE = "#E7D8F0", "#8E5FB0"
CACHE_FILL, CACHE_LINE = "#DEEBF7", "#2E75B6"
EXT_FILL, EXT_LINE = "#FFF2CC", "#BF9000"
NOTE_FILL, NOTE_LINE = "#FFFDE7", "#BFAE00"
SIM_COLOR = "#8E5FB0"
FLOW_COLOR = "#4472A8"


def _ceil_div(a: int, b: int) -> int:
    return -(-a // max(1, b))


def _wrapped_lines(text: str, width_in: float) -> int:
    """Estimate how many visual lines ``text`` occupies in a box ``width_in`` inches wide."""
    cap = max(6, int((width_in - SIDE_PAD) / CHAR_W))
    return sum(max(1, _ceil_div(len(seg), cap)) for seg in str(text).split("\n")) or 1


def box_h(rows: list[str], width_in: float = 999.0) -> float:
    """Height (inches) of a title+rows box, counting text that wraps at ``width_in``."""
    lines = sum(_wrapped_lines(r, width_in) for r in rows) if rows else 0
    return round(TITLE_H + LINE_H * lines + PAD, 3)


def fit_w(strings: list[str], min_w: float, max_w: float) -> float:
    """Fit-to-content width (inches): wide enough for the longest string, clamped to [min_w, max_w]."""
    longest = max((len(s) for s in strings if s), default=1)
    return round(min(max_w, max(min_w, longest * CHAR_W + SIDE_PAD)), 2)


@dataclass
class Node:
    nid: str
    title: str
    rows: list[str]
    x: float
    y: float
    w: float
    h: float
    fill: str = PROJ_FILL
    line: str = PROJ_LINE
    align: str = "left"
    shape: str = ""  # "" box | "store" cylinder | "ext" rectangle | "er" entity table | "banner" | "note"


@dataclass
class Edge:
    a: str
    b: str
    label: str = ""
    color: str = "#8A8A8A"
    dashed: bool = False
    start: str = "none"   # arrowhead at source (e.g. "ERmany")
    end: str = "block"    # arrowhead at target (e.g. "ERone", "block", "none")


@dataclass
class Page:
    name: str
    w: float
    h: float
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    note: str = ""
    title: str = ""     # banner caption; defaults to name
    subtitle: str = ""  # small text under the banner caption


def _h(s: str) -> str:
    return html.escape(s, quote=False)


def _attr(s: str) -> str:
    return html.escape(s, quote=True)


def _pk(row: str) -> bool:
    return row.strip().endswith("(PK)")


def _node_value(n: Node) -> str:
    """HTML label fragment for a plain box (ER nodes are rendered separately)."""
    title = f"<b>{_h(n.title)}</b>"
    if not n.rows:
        return title
    body = "<br>".join(_h(r).replace("\n", "<br>") for r in n.rows)
    if n.align == "left":
        sep = '<hr size="1" style="border:none;border-top:1px solid #9db3cc;margin:3px 0"/>'
        return title + sep + body
    return title + "<br>" + body


def _node_style(n: Node) -> str:
    common = f"whiteSpace=wrap;html=1;fillColor={n.fill};strokeColor={n.line};fontSize=11;shadow=1;"
    if n.shape == "banner":
        return (f"rounded=0;whiteSpace=wrap;html=1;fillColor={n.fill};strokeColor={n.fill};"
                f"fontColor={BANNER_TEXT};fontSize=15;fontStyle=1;align=left;verticalAlign=middle;spacingLeft=14;shadow=0;")
    if n.shape == "note":
        return (f"rounded=1;whiteSpace=wrap;html=1;fillColor={n.fill};strokeColor={n.line};"
                "fontSize=10;align=left;verticalAlign=top;spacingLeft=10;spacingTop=6;spacingRight=8;shadow=0;")
    if n.shape == "store":
        return f"shape=cylinder3;boundedLbl=1;{common}align=center;verticalAlign=middle;"
    if n.shape == "ext":
        base = common
    else:
        base = "rounded=1;arcSize=6;" + common
    if n.align == "left":
        return base + "align=left;verticalAlign=top;spacingLeft=10;spacingTop=6;spacingRight=8;"
    return base + "align=center;verticalAlign=middle;"


def _er_cells(pfx: str, n: Node) -> list[str]:
    """Render an ER entity as a titled table: a header swimlane plus one child row per column."""
    hdr = int(ER_HEADER * S)
    rowh = int(ER_ROW * S)
    w = int(n.w * S)
    cid = _attr(pfx + n.nid)
    cont = (
        f'<mxCell id="{cid}" value="{_attr("<b>" + _h(n.title) + "</b>")}" '
        f'style="swimlane;html=1;childLayout=stackLayout;horizontal=1;startSize={hdr};horizontalStack=0;'
        f'resizeParent=0;resizeParentMax=0;collapsible=0;swimlaneFillColor={n.fill};fillColor={ER_HEADER_FILL};'
        f'strokeColor={n.line};fontSize=12;fontStyle=1;align=center;verticalAlign=middle;shadow=1;" '
        f'vertex="1" parent="{pfx}1">'
        f'<mxGeometry x="{int(n.x * S)}" y="{int(n.y * S)}" width="{w}" height="{int(n.h * S)}" as="geometry"/></mxCell>'
    )
    out = [cont]
    for j, row in enumerate(n.rows):
        bold = ";fontStyle=1" if _pk(row) else ""
        out.append(
            f'<mxCell id="{_attr(pfx + n.nid + "_r" + str(j))}" value="{_attr(_h(row))}" '
            f'style="text;html=1;align=left;verticalAlign=middle;spacingLeft=8;spacingRight=6;fontSize=11;'
            f'strokeColor={n.line};fillColor={n.fill}{bold};" vertex="1" parent="{cid}">'
            f'<mxGeometry y="{hdr + j * rowh}" width="{w}" height="{rowh}" as="geometry"/></mxCell>'
        )
    return out


def _finalize(page: Page) -> None:
    """Crop the canvas tight to the content and (re)place the banner and note so the page opens well."""
    content_r = max((n.x + n.w for n in page.nodes), default=12.0)
    content_b = max((n.y + n.h for n in page.nodes), default=6.0)
    page.w = round(max(content_r + 0.6, 10.0), 2)
    page.h = round(content_b + (1.5 if page.note else 0.5), 2)


def _page_xml(page: Page, pi: int) -> str:
    pfx = f"p{pi}_"
    _finalize(page)
    out = [
        f'<diagram id="{pfx}d" name="{_attr(page.name)}">',
        f'<mxGraphModel dx="1200" dy="800" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" '
        f'arrows="1" fold="1" page="1" pageScale="1" pageWidth="{int(page.w * S)}" pageHeight="{int(page.h * S)}" '
        f'math="0" shadow="0" background="#ffffff"><root>'
        f'<mxCell id="{pfx}0"/><mxCell id="{pfx}1" parent="{pfx}0"/>',
    ]
    # Title banner across the top.
    cap = page.title or page.name
    banner_val = f"<b>{_h(cap)}</b>" + (f'<br><span style="font-size:10px;font-weight:normal">{_h(page.subtitle)}</span>' if page.subtitle else "")
    banner = Node("_banner", cap, [], 0.3, 0.12, min(page.w - 0.6, 30.0), 0.7, fill=BANNER_FILL, shape="banner")
    out.append(
        f'<mxCell id="{pfx}_banner" value="{_attr(banner_val)}" style="{_node_style(banner)}" vertex="1" parent="{pfx}1">'
        f'<mxGeometry x="{int(banner.x * S)}" y="{int(banner.y * S)}" width="{int(banner.w * S)}" height="{int(banner.h * S)}" as="geometry"/></mxCell>'
    )

    ids = {n.nid for n in page.nodes}
    nodes = list(page.nodes)
    if page.note:
        nodes = nodes + [Node("_note", "Legend", [page.note], 0.3, page.h - 1.25,
                              min(page.w - 0.6, 34.0), 1.0, fill=NOTE_FILL, line=NOTE_LINE, shape="note")]
    for n in nodes:
        if n.shape == "er":
            out.extend(_er_cells(pfx, n))
            continue
        out.append(
            f'<mxCell id="{_attr(pfx + n.nid)}" value="{_attr(_node_value(n))}" style="{_node_style(n)}" vertex="1" parent="{pfx}1">'
            f'<mxGeometry x="{int(n.x * S)}" y="{int(n.y * S)}" width="{int(n.w * S)}" height="{int(n.h * S)}" as="geometry"/></mxCell>'
        )
    for i, e in enumerate(page.edges):
        if e.a not in ids or e.b not in ids or e.a == e.b:
            continue
        end_fill = "1" if e.end == "block" else "0"
        style = (f"edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;jettySize=auto;orthogonalLoop=1;"
                 f"strokeColor={e.color};fontSize=10;startArrow={e.start};startFill=0;endArrow={e.end};endFill={end_fill};")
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
# Real database engines worth drawing as their own data store in a DFD. Access libraries / mechanisms
# (JdbcTemplate, SQLAlchemy, ADO.NET, sqlite3.connect, "raw SQL", repository classes, …) are NOT engines
# and are collapsed into a single logical database rather than shown as separate stores.
_DB_ENGINES = {
    "sqlite": "SQLite", "postgres": "PostgreSQL", "postgresql": "PostgreSQL", "mysql": "MySQL",
    "mariadb": "MariaDB", "sql server": "SQL Server", "sqlserver": "SQL Server", "mssql": "SQL Server",
    "oracle": "Oracle", "mongodb": "MongoDB", "mongo": "MongoDB", "redis": "Redis", "cassandra": "Cassandra",
    "dynamodb": "DynamoDB", "cosmos": "Cosmos DB", "db2": "Db2",
}


def _grid(n: int, cols: int, x0: float, y0: float, dx: float, dy: float) -> list[tuple[float, float]]:
    return [(x0 + (i % cols) * dx, y0 + (i // cols) * dy) for i in range(n)]


def _db_engines(techs: list[str]) -> list[str]:
    """Pick out real database engines from db_access technology/engine/host strings (deduped, ordered)."""
    found: list[str] = []
    for t in techs:
        low = str(t).lower()
        for key, label in _DB_ENGINES.items():
            if key in low and label not in found:
                found.append(label)
    return found


def _portfolio_page(ctx: Any, session: Session) -> Page:
    from cia.database.models import ProjectSimilarity

    projects = list(ctx.projects)[:40]
    cols = 4
    page = Page("Portfolio", 10.0, 10.0,
                title="Portfolio map", subtitle="Discovered projects (top 40 by discovery)",
                note="Each card is a discovered project. Dashed purple links join similar / reused projects "
                     "(cross-project intelligence). Full detail is in the other reports.")
    node_w = 8.6
    dx, dy = node_w + 0.8, 2.5
    pos = _grid(len(projects), cols, x0=0.4, y0=1.1, dx=dx, dy=dy)
    for p, (x, y) in zip(projects, pos):
        rows = [f"uid {p['uid']}", f"{p.get('primary_language') or '-'} · {p.get('kind') or '-'}",
                f"{p.get('file_count', 0)} files · {p.get('code_lines', 0)} LOC"]
        page.nodes.append(Node(f"P{p['id']}", p["name"][:48], rows, x, y, node_w, box_h(rows, node_w), fill=PROJ_FILL, line=PROJ_LINE))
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
            page.edges.append(Edge(a, b, color=SIM_COLOR, dashed=True, end="none"))
    return page


def _project_page(p: dict, comps: list[dict]) -> Page | None:
    by_kind: dict[str, list[str]] = {}
    for c in comps:
        by_kind.setdefault(c["kind"], []).append(c["name"])
    kinds = [k for k in _COMPONENT_KINDS if k in by_kind]
    if not kinds:
        return None
    cols = 3 if len(kinds) > 2 else max(1, len(kinds))
    node_w = 8.6
    dx, dy = node_w + 1.0, 3.4
    page = Page(f"Arch: {p['name']}"[:40], 10.0, 10.0,
                title=f"Architecture · {p['name']}"[:60],
                subtitle=f"uid {p['uid']} · {p.get('primary_language') or '-'} · {p.get('kind') or '-'} · components grouped by kind (static evidence)",
                note="Architecture components found by static analysis, grouped by kind (up to 12 each). "
                     "See the technical report for full detail.")
    hub_w = 7.0
    hub_x = round(0.4 + (cols * dx - dx) / 2 + (node_w - hub_w) / 2, 2)
    proot = [f"uid {p['uid']}", f"{p.get('primary_language') or '-'} · {p.get('kind') or '-'}"]
    page.nodes.append(Node("__proj", p["name"][:48], proot, max(0.4, hub_x), 1.1, hub_w, box_h(proot, hub_w), fill=HUB_FILL, line=HUB_LINE, align="center"))
    pos = _grid(len(kinds), cols, x0=0.4, y0=3.7, dx=dx, dy=dy)
    for k, (x, y) in zip(kinds, pos):
        names = list(dict.fromkeys(by_kind[k]))
        items = names[:12]
        extra = len(names) - len(items)
        rows = items + ([f"(+{extra} more)"] if extra > 0 else [])
        page.nodes.append(Node(f"k_{k}", _KIND_LABEL.get(k, k), rows, x, y, node_w, box_h(rows, node_w), fill=KIND_FILL, line=KIND_LINE))
        page.edges.append(Edge("__proj", f"k_{k}", color=KIND_LINE))
    return page


def _column_rows(meta: dict) -> list[str]:
    """Format a db_table's columns (from its metadata) as ERD rows, PK marked."""
    cols = meta.get("columns") or []
    rows: list[str] = []
    for col in cols[:16]:
        if isinstance(col, dict):
            nm = str(col.get("name") or "?")
            ty = str(col.get("type") or "").strip()
            pk = " (PK)" if col.get("pk") or col.get("primary_key") else ""
            rows.append(f"{nm} : {ty}{pk}" if ty else f"{nm}{pk}")
        else:
            rows.append(str(col))
    extra = len(cols) - 16
    if extra > 0:
        rows.append(f"(+{extra} more columns)")
    return rows


def _erd_match_keys(*names: str) -> list[str]:
    """Normalised lookup keys for an ERD endpoint, so a relation that names a model ('Customer', 'res.partner')
    still matches the table node even when the node is named after the SQL table ('customers', 'res_partner')."""
    out: list[str] = []
    for raw in names:
        s = (str(raw) if raw is not None else "").strip()
        if not s:
            continue
        low = s.lower()
        out += [s, low, low.split(".")[-1].split("\\")[-1], low.replace(".", "_"), low.replace("_", ".")]
    seen: set[str] = set()
    return [k for k in out if k and not (k in seen or seen.add(k))]


def _erd_resolve(index: dict[str, str], name: Any) -> str | None:
    for k in _erd_match_keys(name):
        if k in index:
            return index[k]
    return None


def _erd_page(p: dict, tables: list[dict], rels: list[dict]) -> Page | None:
    """ERD of the analysed project: entity tables (name header + columns) joined by crow's-foot FK edges."""
    if not tables or (not rels and len(tables) < 2):
        return None
    tables = tables[:30]
    index: dict[str, str] = {}  # every alias (table name, model name, normalised forms) -> node id
    specs: list[tuple[str, str, list[str]]] = []
    uniq_cols: dict[str, set[str]] = {}  # node id -> {column names that are PK or unique} (for 1:1 detection)
    for i, t in enumerate(tables):
        nid = f"t{i}"
        name = str(t["name"])
        meta = t.get("metadata") or {}
        for key in _erd_match_keys(name, str(meta.get("model") or ""), str(meta.get("name") or "")):
            index.setdefault(key, nid)  # first table wins a shared alias
        uniq_cols[nid] = {
            str(c.get("name")).lower() for c in (meta.get("columns") or [])
            if isinstance(c, dict) and (c.get("pk") or c.get("primary_key") or c.get("unique"))
        }
        specs.append((nid, name, _column_rows(meta)))
    # Entity width fits the widest column/name; height = header + one row per column. No giant empty boxes,
    # no clipped text; tables with no detected columns stay compact instead of a huge title-only box.
    node_w = fit_w([s for _, name, rows in specs for s in (name, *rows)], min_w=2.6, max_w=5.6)
    max_rows = max((len(rs) for _, _, rs in specs), default=1)
    cols_per = min(4, max(2, math.isqrt(max(1, len(specs))) + 1))
    dx = node_w + 1.6
    dy = ER_HEADER + ER_ROW * max_rows + 1.1
    pos = _grid(len(specs), cols_per, x0=0.4, y0=1.1, dx=dx, dy=dy)
    page = Page(f"ERD: {p['name']}"[:40], 10.0, 10.0,
                title=f"ERD · {p['name']}"[:60], subtitle=f"uid {p['uid']} · tables and foreign keys (observed static evidence)",
                note="Database schema parsed from SQL DDL / ORM models (incl. Django, SQLAlchemy and Odoo). "
                     "Columns are capped at 16 per table. Cardinality: a crow's-foot end = \"many\", a single bar = "
                     "\"one\" - so a foreign key reads many-to-one, and a unique/PK foreign key one-to-one. "
                     "Relations to tables outside this project are not drawn, and relations not shown here may still "
                     "exist in the live database.")
    for (nid, name, crows), (x, y) in zip(specs, pos):
        if not crows:  # a table whose columns the parser could not recover: label it honestly, don't draw an empty box
            crows = ["(columns not detected)"]
        h = round(ER_HEADER + ER_ROW * len(crows), 3)
        page.nodes.append(Node(nid, name, crows, x, y, node_w, h, fill=ER_FILL, line=ER_LINE, shape="er"))
    seen: set[tuple[str, str]] = set()
    for r in rels:
        md = r.get("metadata") or {}
        ida, idb = _erd_resolve(index, md.get("from_table")), _erd_resolve(index, md.get("to_table"))
        if not ida or not idb or ida == idb or (ida, idb) in seen:
            continue
        seen.add((ida, idb))
        cols = md.get("columns")
        label = ",".join(str(c) for c in cols) if isinstance(cols, list) and cols else "FK"
        # Cardinality at the child (from_table) end: a foreign key is many-to-one by default, but one-to-one when
        # the FK column(s) are themselves unique / the primary key of the child. The parent end is always "one".
        fk_cols = {str(c).lower() for c in cols} if isinstance(cols, list) and cols else set()
        child_uniq = uniq_cols.get(ida, set())
        one_to_one = bool(fk_cols) and fk_cols <= child_uniq
        page.edges.append(Edge(ida, idb, label=label[:40], color=ER_LINE,
                               start="ERone" if one_to_one else "ERmany", end="ERone"))
    return page


def _dfd_page(p: dict, comps: list[dict]) -> Page | None:
    """Level-1 data-flow / context diagram of the analysed project built from its components."""
    by: dict[str, list[dict]] = {}
    for c in comps:
        by.setdefault(c["kind"], []).append(c)

    def techs(items: list[dict], keys: tuple[str, ...]) -> list[str]:
        out: list[str] = []
        for c in items:
            md = c.get("metadata") or {}
            val = next((md[k] for k in keys if md.get(k)), None) or c.get("name")
            out.append(str(val))
        return list(dict.fromkeys(out))

    endpoints = by.get("endpoint", []) + by.get("entry_point", [])
    tables = by.get("db_table", [])
    engines = _db_engines(techs(by.get("db_access", []), ("technology", "engine", "host", "name")))
    hosts = techs(by.get("integration", []), ("host", "technology"))[:8]
    mqs = techs(by.get("queue", []), ("technology", "engine"))
    chs = techs(by.get("cache", []), ("technology", "engine"))
    has_db_access = bool(by.get("db_access"))
    if not (endpoints or tables or engines or hosts or mqs or chs or has_db_access):
        return None

    targets: list[tuple[str, str, str, str]] = []  # (title, shape, fill, line)
    if engines:
        for e in engines:
            suffix = f" · {len(tables)} tables" if tables else ""
            targets.append((f"Database: {e}{suffix}", "store", STORE_FILL, STORE_LINE))
    elif tables:
        targets.append((f"Database · {len(tables)} tables", "store", STORE_FILL, STORE_LINE))
    elif has_db_access:
        targets.append(("Database", "store", STORE_FILL, STORE_LINE))
    for m in mqs:
        targets.append((f"Queue: {m}", "store", QUEUE_FILL, QUEUE_LINE))
    for ch in chs:
        targets.append((f"Cache: {ch}", "store", CACHE_FILL, CACHE_LINE))
    for host in hosts:
        targets.append((f"External: {host}", "ext", EXT_FILL, EXT_LINE))

    n = max(len(targets), 1)
    store_w = fit_w([t for t, *_ in targets], min_w=2.6, max_w=5.6)
    proc_x, proc_w = 0.6, 7.2
    store_x = round(proc_x + proc_w + 3.0, 2)
    gap = 2.0
    page = Page(f"DFD: {p['name']}"[:40], 10.0, 10.0,
                title=f"DFD (level 1) · {p['name']}"[:60], subtitle=f"uid {p['uid']} · process, data stores and external systems",
                note="Level-1 data-flow / context diagram. The application process reads/writes the data stores "
                     "(cylinders) and talks to external systems (boxes); clients are inferred from HTTP endpoints. "
                     "Database access libraries are collapsed into the logical database. Derived from static "
                     "analysis; a live system may have more flows.")
    mid_y = 1.3 + (n - 1) * gap / 2
    page.nodes.append(Node("__proj", p["name"][:46], [f"uid {p['uid']}", "(application process)"],
                           proc_x, mid_y, proc_w, box_h(["a", "b"], proc_w), fill=HUB_FILL, line=HUB_LINE, align="center"))
    if endpoints:
        page.nodes.append(Node("clients", "API / web clients", ["(inferred from endpoints)"],
                               proc_x, max(0.9, mid_y - 2.6), proc_w, box_h(["a"], proc_w), fill=EXT_FILL, line=EXT_LINE,
                               align="center", shape="ext"))
        page.edges.append(Edge("clients", "__proj", label=f"calls ({len(endpoints)} endpoints)", color="#8A8A8A"))
    for i, (title, shape, fill, line) in enumerate(targets):
        tid = f"g{i}"
        page.nodes.append(Node(tid, title, [], store_x, 1.3 + i * gap, store_w, 1.2, fill=fill, line=line,
                               align="center", shape=shape))
        page.edges.append(Edge("__proj", tid, color=FLOW_COLOR))
    return page


def build_pages(session: Session, ctx: Any, max_project_pages: int = 8) -> list[Page]:
    """Build the architecture pages for a run (portfolio map + per-project component / ERD / DFD pages).

    This is the format-independent model: ``write_drawio`` renders it to .drawio and ``cia.reporting.vsdx``
    renders the same pages to Visio .vsdx, so both emitters stay in step. Returns ``[]`` when there are no
    projects to draw.
    """
    from cia.reporting.context import project_components

    projects = list(ctx.projects)
    if not projects:
        return []
    pages = [_portfolio_page(ctx, session)]
    top = sorted(projects, key=lambda p: p.get("code_lines", 0) or 0, reverse=True)[:max_project_pages]
    for p in top:
        pid = p["id"]
        comps = project_components(session, ctx.run_id, pid, _COMPONENT_KINDS, 120)
        pg = _project_page(p, comps)
        if pg is not None:
            pages.append(pg)
        tables = project_components(session, ctx.run_id, pid, ["db_table"], 300)
        rels = project_components(session, ctx.run_id, pid, ["db_relation"], 400)
        erd = _erd_page(p, tables, rels)
        if erd is not None:
            pages.append(erd)
        flows = project_components(
            session, ctx.run_id, pid,
            ["endpoint", "entry_point", "db_access", "integration", "queue", "cache"], 400,
        )
        dfd = _dfd_page(p, flows + tables)
        if dfd is not None:
            pages.append(dfd)
    return pages


def build_architecture_drawio(session: Session, ctx: Any, path: Path, max_project_pages: int = 8) -> Path | None:
    """Build CIA_Architecture_<RUN>.drawio from the run's projects, similarity, components and schema.

    Per top project the file holds an architecture-components page, plus an ERD (tables + foreign keys)
    and a level-1 DFD of that project when the static analysis found schema / data-flow evidence.
    Returns the path, or None when there are no projects to draw.
    """
    pages = build_pages(session, ctx, max_project_pages)
    if not pages:
        return None
    return write_drawio(pages, path)
