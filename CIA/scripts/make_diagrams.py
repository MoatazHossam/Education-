"""Generate CIA documentation diagrams as a draw.io (.drawio) file (and SVG previews).

Pages: (1) core database ERD, (2) Dynamics 365 ERD, (3) analysis pipeline process flow,
(4) data-flow diagram (DFD), (5) report-generation flow.

The diagram model (nodes + edges + layout) is defined in Python and emitted as:
  - a multi-page .drawio (draw.io / mxGraph XML), and
  - one .svg per page for quick preview in any browser.

A .drawio opens for free in diagrams.net (web / desktop / the VS Code extension) and exports to a
Visio .vsdx in one click (File -> Export as -> VSDX). Coordinates use a top-left origin with Y
pointing down, which is draw.io's own convention, so they are used as-is. Pure standard library.

Usage:
    python scripts/make_diagrams.py --out docs/diagrams
"""

from __future__ import annotations

import argparse
import html
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------- palette
NAVY = "#1F3A5F"
HUB = "#1F3A5F"
TBL = "#DCE6F1"
TBL_LINE = "#4472A8"
D365 = "#E7D8F0"
D365_LINE = "#8E5FB0"
PROC = "#DCE6F1"
PHASE = "#E2EFDA"
PHASE_LINE = "#4E8A4E"
STORE = "#FCE4D6"
STORE_LINE = "#C55A11"
EXT = "#FFF2CC"
EXT_LINE = "#BF9000"
OUT = "#EDEDED"
OUT_LINE = "#808080"
EDGE = "#8A8A8A"
EDGE_FK = "#4472A8"
WHITE = "#FFFFFF"

# text metrics (inches) shared by the .drawio box sizing and the SVG preview, so they stay consistent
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
    fill: str = TBL
    line: str = TBL_LINE
    text: str = "#1A1A1A"
    align: str = "left"  # left|center


@dataclass
class Edge:
    a: str
    b: str
    label: str = ""
    color: str = EDGE
    dashed: bool = False
    # side anchors: which edge of each box to leave/enter (auto if None)
    a_side: str | None = None
    b_side: str | None = None


@dataclass
class Page:
    name: str
    w: float
    h: float
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    note: str = ""


def grid(items, cols, x0, y0, dx, dy):
    """Return (col,row)->(x,y) top-left positions for a simple grid."""
    pos = {}
    for i, it in enumerate(items):
        r, c = divmod(i, cols)
        pos[it] = (x0 + c * dx, y0 + r * dy)
    return pos


# ============================================================================ content
def build_pages() -> list[Page]:
    pages: list[Page] = []

    # ---------- Page 1: core database ERD -------------------------------------------------
    # key columns only (PK, FKs, a few notable); full schema is in cia/database/models.py
    core = {
        "analysis_runs": ["id (PK)", "status, current_phase", "source_path, workspace_path", "coverage_json", "started/finished_at"],
        "archives": ["id (PK)", "run_id (FK)", "parent_archive_id (FK self)", "sha256, entry_count", "validation_status"],
        "phase_status": ["id (PK)", "run_id (FK)", "phase, order, status", "items_done/total", "started/finished_at"],
        "files": ["id (PK)", "run_id (FK)", "project_id (FK)", "archive_id (FK)", "rel_path, sha256, language", "analysis_status, eligibility"],
        "projects": ["id (PK)", "run_id (FK)", "parent_id (FK self)", "uid, name, kind", "primary_language", "file_count, code_lines"],
        "languages": ["id (PK)", "run_id (FK)", "project_id (FK)", "language, file_count, lines"],
        "symbols": ["id (PK)", "run_id (FK)", "file_id (FK)", "kind, name, complexity", "line_start/end"],
        "imports": ["id (PK)", "run_id (FK)", "file_id (FK)", "module, is_external", "resolved_file_id"],
        "components": ["id (PK)", "run_id (FK)", "file_id (FK)", "kind, name, method", "confidence"],
        "relationships": ["id (PK)", "run_id (FK)", "source/target (+kind)", "basis, confidence, weight"],
        "dependencies": ["id (PK)", "run_id (FK)", "ecosystem, name", "resolved_version, license", "is_direct, source"],
        "security_findings": ["id (PK), uid", "run_id (FK)", "rule_id, finding_class", "severity, confidence", "scanner, cwe, fingerprint"],
        "quality_findings": ["id (PK), uid", "run_id (FK)", "rule_id, category", "metric_name/value", "basis, tool"],
        "duplicate_candidates": ["id (PK)", "run_id (FK)", "kind, group_key", "member_count, similarity", "classification"],
        "project_similarity": ["id (PK)", "run_id (FK)", "project_a_id, project_b_id", "combined, *_jaccard", "classification"],
        "project_insights": ["id (PK)", "run_id (FK)", "category, statement", "basis, confidence", "source"],
        "recommendations": ["id (PK)", "run_id (FK)", "priority, category", "title, rationale", "effort"],
        "ai_analyses": ["id (PK)", "run_id (FK)", "provider, model, status", "chars_sent, redactions", "user_confirmed"],
        "reports": ["id (PK)", "run_id (FK)", "kind, path", "size_bytes, sha256", "status, coverage_complete"],
        "run_events": ["id (PK)", "run_id (FK)", "level, phase, code", "message, path"],
        "tool_runs": ["id (PK)", "run_id (FK)", "tool, version, status", "findings_count, exit_code", "duration_seconds"],
        "content_signatures": ["id (PK)", "run_id (FK)", "sha256, language", "signature (MinHash)"],
        "analysis_cache": ["key (PK)", "sha256, analyzer_version", "payload (zlib JSON)", "hits  [shared, no run_id]"],
        "schema_meta": ["key (PK)", "value  [schema version]"],
    }
    p = Page("Database ERD (core)", 46.0, 13.8,
             note="Every run-scoped table has run_id -> analysis_runs(id) ON DELETE CASCADE (edges omitted for clarity). "
                  "Cross-entity foreign keys are drawn. Key columns shown; full schema in cia/database/models.py.")
    # layout: analysis_runs as a hub on the left; the rest in a grid to its right
    order = [t for t in core if t != "analysis_runs"]
    gpos = grid(order, 5, x0=8.4, y0=0.9, dx=7.5, dy=2.4)
    p.nodes.append(Node("analysis_runs", "analysis_runs", core["analysis_runs"], 0.6, 5.1, 7.0, 3.6, fill="#C9D8EC", line=HUB, align="left"))
    for t in order:
        x, y = gpos[t]
        rows = core[t]
        fill = "#EFEFEF" if t in ("analysis_cache", "schema_meta") else TBL
        p.nodes.append(Node(t, t, rows, x, y, 7.0, box_h(rows), fill=fill, line=TBL_LINE, align="left"))
    fk = [
        ("archives", "analysis_runs"), ("archives", "archives"),
        ("files", "projects"), ("files", "archives"),
        ("projects", "projects"),
        ("languages", "projects"),
        ("symbols", "files"), ("imports", "files"), ("components", "files"),
        ("phase_status", "analysis_runs"),
    ]
    for a, b in fk:
        p.edges.append(Edge(a, b, color=EDGE_FK))
    pages.append(p)

    # ---------- Page 2: D365 ERD ----------------------------------------------------------
    p2 = Page("Dynamics 365 F&O ERD", 29.0, 8.5,
              note="D365 tables (cia/database/models_d365.py). All reference analysis_runs(id) via run_id. "
                   "d365_elements.model_id references d365_models(id) (logical).")
    p2.nodes.append(Node("analysis_runs2", "analysis_runs", ["id (PK)", "(see core ERD)"], 0.8, 3.2, 6.2, box_h(["a", "b"]), fill="#C9D8EC", line=HUB))
    d365 = {
        "d365_models": ["id (PK)", "run_id (FK)", "package_name, model_name", "layer, publisher, version", "is_customization", "element_count"],
        "d365_elements": ["id (PK)", "run_id (FK)", "model_id (-> d365_models)", "element_type, name", "is_extension, extends_target", "parse_status"],
        "d365_references": ["id (PK)", "run_id (FK)", "source/target (+type)", "kind, basis, confidence"],
        "d365_diagnostics": ["id (PK), uid", "run_id (FK)", "rule_id, category", "severity, classification", "source, message"],
        "d365_integrations": ["id (PK)", "run_id (FK)", "(integration surface)"],
    }
    gpos2 = grid(list(d365), 3, x0=7.8, y0=0.8, dx=7.0, dy=3.2)
    for t, rows in d365.items():
        x, y = gpos2[t]
        p2.nodes.append(Node(t, t, rows, x, y, 6.6, box_h(rows), fill=D365, line=D365_LINE))
    for t in d365:
        p2.edges.append(Edge(t, "analysis_runs2", color=D365_LINE, dashed=True))
    p2.edges.append(Edge("d365_elements", "d365_models", color=D365_LINE))
    pages.append(p2)

    # ---------- Page 3: pipeline process flow --------------------------------------------
    phases = [
        ("validation", "1. Archive validation", "SHA-256, central directory, zip-bomb / zip-slip / symlink guards"),
        ("extraction", "2. Extraction", "safe streaming extract; nested archives; per-entry limits"),
        ("inventory", "3. Inventory", "type/language/encoding; hashing; git status; eligibility"),
        ("discovery", "4. Project discovery", "detect projects, ecosystems, frameworks, READMEs"),
        ("static_analysis", "5. Static analysis", "per-file analyzers (workers); symbols, imports, components"),
        ("d365", "6. Dynamics 365 F&O", "X++/metadata parse; best-practice rules (if present)"),
        ("dependencies", "7. Dependency analysis", "manifests/lockfiles; SBOM; advisory matches"),
        ("security_scan", "8. Security scanning", "file/secret/advisory + APK + external tools"),
        ("quality", "9. Quality analysis", "metrics, thresholds, Ruff/ESLint/radon"),
        ("architecture", "10. Architecture", "diagrams, entry points, main paths"),
        ("cross_project", "11. Cross-project", "duplicates, similarity, reuse"),
        ("ai_analysis", "12. AI packets", "local packets; nothing sent unless enabled"),
        ("reporting", "13. Report generation", "PDF / DOCX / XLSX / HTML / JSON / SBOM / D365 / AI guide"),
    ]
    p3 = Page("Analysis pipeline (process flow)", 22.0, 40.0,
              note="Sequential phases; progress persisted in phase_status, so runs are resumable and cancellable. "
                   "A phase failure is recorded and the run continues where it can.")
    x = 6.0
    y = 1.0
    prev = None
    p3.nodes.append(Node("start", "START", ["cia analyze <archive.zip>"], x, y, 9.0, 1.3, fill=EXT, line=EXT_LINE, align="center"))
    prev = "start"
    y += 2.4
    for pid, title, detail in phases:
        p3.nodes.append(Node(pid, title, [detail], x, y, 9.0, 1.7, fill=PHASE, line=PHASE_LINE, align="center"))
        p3.edges.append(Edge(prev, pid, color=PHASE_LINE))
        prev = pid
        y += 2.55
    p3.nodes.append(Node("end", "END — reports in reports/<RUN-ID>/", ["COMPLETE or INCOMPLETE (coverage banner)"], x, y, 9.0, 1.3, fill=OUT, line=OUT_LINE, align="center"))
    p3.edges.append(Edge(prev, "end", color=PHASE_LINE))
    # side note: SQLite store
    p3.nodes.append(Node("db3", "SQLite\n(cia.db)", ["every phase reads/writes here", "phase_status, files, findings,", "reports, ..."], 17.0, 16.0, 4.2, 2.6, fill=STORE, line=STORE_LINE, align="center"))
    pages.append(p3)

    # ---------- Page 4: DFD (level 1) -----------------------------------------------------
    p4 = Page("Data-flow diagram (level 1)", 40.0, 24.0,
              note="Local-first: input is a ZIP on the user's machine; all processing and storage are local; "
                   "nothing leaves the machine by default. Arrows are data flows.")
    p4.nodes.append(Node("user", "User / CI", ["chooses ZIP; reads reports"], 1.0, 10.0, 5.5, 2.0, fill=EXT, line=EXT_LINE, align="center"))
    p4.nodes.append(Node("zip", "Software portfolio\n(.zip archive)", ["untrusted input"], 1.0, 1.5, 5.5, 2.0, fill=EXT, line=EXT_LINE, align="center"))
    procs = [
        ("pval", "P1 Validate &\nextract", "safe, streamed"),
        ("pinv", "P2 Inventory &\ndiscover", "files, projects"),
        ("pana", "P3 Analyse", "code, deps, security,\nquality, D365, APK"),
        ("pcross", "P4 Cross-project\n& architecture", "similarity, diagrams"),
        ("prep", "P5 Generate\nreports", "render outputs"),
    ]
    px = 9.5
    py = 6.5
    prev = None
    for pid, title, detail in procs:
        p4.nodes.append(Node(pid, title, [detail], px, py, 5.2, 2.4, fill=PROC, line=TBL_LINE, align="center"))
        px += 6.2
    # data store
    p4.nodes.append(Node("db", "D1  SQLite database (cia.db)", ["runs, files, projects, symbols, findings, dependencies, reports, cache"], 9.5, 16.5, 23.0, 1.8, fill=STORE, line=STORE_LINE, align="center"))
    # outputs
    p4.nodes.append(Node("reports", "Reports\nPDF/DOCX/XLSX/HTML/JSON + SBOM", ["reports/<RUN-ID>/"], 34.5, 6.8, 5.0, 3.0, fill=OUT, line=OUT_LINE, align="center"))
    # flows
    p4.edges += [
        Edge("zip", "pval", "archive bytes", color=EDGE),
        Edge("user", "pval", "start run", color=EDGE),
        Edge("pval", "pinv", "extracted files", color=EDGE),
        Edge("pinv", "pana", "inventory", color=EDGE),
        Edge("pana", "pcross", "symbols/findings", color=EDGE),
        Edge("pcross", "prep", "results", color=EDGE),
        Edge("pval", "db", "", color=EDGE_FK), Edge("pinv", "db", "", color=EDGE_FK),
        Edge("pana", "db", "", color=EDGE_FK), Edge("pcross", "db", "", color=EDGE_FK),
        Edge("db", "prep", "read all", color=EDGE_FK),
        Edge("prep", "reports", "files", color=EDGE),
        Edge("reports", "user", "read", color=EDGE),
    ]
    pages.append(p4)

    # ---------- Page 5: report generation flow -------------------------------------------
    p5 = Page("Report generation flow", 40.0, 22.0,
              note="generate_reports() builds one ReportContext from the database, then renders each format "
                   "independently (a failure in one is recorded, others still run). 'with the reports': all outputs below.")
    p5.nodes.append(Node("db5", "SQLite database\n(cia.db)", ["analysis results of the run"], 1.0, 9.0, 6.0, 2.4, fill=STORE, line=STORE_LINE, align="center"))
    p5.nodes.append(Node("ctx", "build_context()\n-> ReportContext", ["one streamed pass;", "coverage + sections"], 9.5, 9.0, 6.2, 2.4, fill=PROC, line=TBL_LINE, align="center"))
    p5.nodes.append(Node("gen", "generate_reports()", ["per-format, isolated;", "Report row per output"], 18.5, 9.0, 6.2, 2.4, fill=PROC, line=TBL_LINE, align="center"))
    outs = [
        ("r_pdf", "Executive PDF", ".pdf"),
        ("r_docx", "Technical report", ".docx (per project)"),
        ("r_xlsx", "Findings & inventory", ".xlsx (13 sheets)"),
        ("r_html", "Dashboard", ".html (offline)"),
        ("r_json", "Machine export", ".json"),
        ("r_sbom", "SBOM", "CycloneDX .cdx.json"),
        ("r_d365", "D365 assessment", ".docx/.xlsx/.json"),
        ("r_ai", "Claude guide", "CLAUDE_ANALYSIS_GUIDE.md"),
    ]
    for i, (rid, title, detail) in enumerate(outs):
        yy = 0.8 + i * 2.55
        p5.nodes.append(Node(rid, title, [detail], 28.5, yy, 10.0, 1.8, fill=OUT, line=OUT_LINE, align="center"))
        p5.edges.append(Edge("gen", rid, color=EDGE))
    p5.edges += [Edge("db5", "ctx", "read", color=EDGE_FK), Edge("ctx", "gen", "context", color=EDGE)]
    pages.append(p5)

    return pages


# ============================================================================ draw.io (.drawio)
# draw.io / mxGraph XML. Opens for free in diagrams.net (web / desktop / the VS Code extension) and
# exports to Visio .vsdx in one click (File -> Export as -> VSDX), which is the reliable way to get a
# Visio file. One <diagram> per page; ids are prefixed per page so they stay unique across the file.
S = 64.0  # inches -> drawio units


def esc(s: str) -> str:
    """Escape a string for an XML attribute value (also used as SVG text)."""
    return html.escape(s, quote=True)


def _esc_text(s: str) -> str:
    """Escape text for an HTML fragment (&, <, >)."""
    return html.escape(s, quote=False)


def _node_value(n: Node) -> str:
    """Build the node's HTML label fragment (the caller XML-attribute-escapes it)."""
    title = f"<b>{_esc_text(n.title)}</b>"
    if not n.rows:
        return title
    body = "<br>".join(_esc_text(r).replace("\n", "<br>") for r in n.rows)
    if n.align == "left":
        sep = '<hr size="1" style="border:none;border-top:1px solid #9db3cc;margin:3px 0"/>'
        return title + sep + body
    return title + "<br>" + body


def _node_style(n: Node) -> str:
    base = (f"rounded=1;whiteSpace=wrap;html=1;fillColor={n.fill};strokeColor={n.line};"
            f"fontColor={n.text};fontSize=11;")
    if n.align == "left":
        return base + "align=left;verticalAlign=top;spacingLeft=8;spacingTop=4;spacingRight=6;"
    return base + "align=center;verticalAlign=middle;"


def page_xml(page: Page, pi: int) -> str:
    pfx = f"p{pi}_"
    out = [
        f'<diagram id="{pfx}d" name="{esc(page.name)}">',
        f'<mxGraphModel dx="1200" dy="800" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" '
        f'arrows="1" fold="1" page="1" pageScale="1" pageWidth="{int(page.w * S)}" '
        f'pageHeight="{int(page.h * S)}" math="0" shadow="0" background="#ffffff"><root>'
        f'<mxCell id="{pfx}0"/><mxCell id="{pfx}1" parent="{pfx}0"/>',
    ]
    nodes = list(page.nodes)
    if page.note:
        nodes.append(Node("_note", "Note", [page.note], 0.6, page.h - 1.2,
                          min(page.w - 1.2, 30.0), 0.9, fill="#FFFDE7", line="#BFAE00", align="left"))
    for n in nodes:
        out.append(
            f'<mxCell id="{esc(pfx + n.nid)}" value="{esc(_node_value(n))}" style="{_node_style(n)}" '
            f'vertex="1" parent="{pfx}1"><mxGeometry x="{int(n.x * S)}" y="{int(n.y * S)}" '
            f'width="{int(n.w * S)}" height="{int(n.h * S)}" as="geometry"/></mxCell>'
        )
    ids = {n.nid for n in page.nodes}
    for i, e in enumerate(page.edges):
        if e.a not in ids or e.b not in ids or e.a == e.b:  # self-references are noted in the box text
            continue
        style = f"edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;strokeColor={e.color};fontSize=10;"
        if e.dashed:
            style += "dashed=1;"
        out.append(
            f'<mxCell id="{esc(pfx + "e" + str(i))}" value="{esc(e.label)}" style="{style}" edge="1" parent="{pfx}1" '
            f'source="{esc(pfx + e.a)}" target="{esc(pfx + e.b)}">'
            f'<mxGeometry relative="1" as="geometry"/></mxCell>'
        )
    out.append("</root></mxGraphModel></diagram>")
    return "".join(out)


def write_drawio(pages: list[Page], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(page_xml(p, i) for i, p in enumerate(pages))
    out.write_text(f'<mxfile host="CIA" type="device">{body}</mxfile>', encoding="utf-8")
    return out


# ============================================================================ SVG preview
def write_svg(page: Page, out: Path, scale: float = 85.0) -> Path:
    byid = {n.nid: n for n in page.nodes}
    W, H = page.w * scale, page.h * scale
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W:.0f}" height="{H:.0f}" viewBox="0 0 {W:.0f} {H:.0f}" font-family="Segoe UI, Arial, sans-serif">']
    s.append(f'<rect width="{W:.0f}" height="{H:.0f}" fill="white"/>')
    s.append('<defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="8" refY="3" orient="auto" markerUnits="strokeWidth">'
             '<path d="M0,0 L8,3 L0,6 z" fill="#8A8A8A"/></marker></defs>')

    def anchor(n: Node, tx: float, ty: float):
        cx, cy = n.x + n.w / 2, n.y + n.h / 2
        dx, dy = tx - cx, ty - cy
        if abs(dx) * n.h >= abs(dy) * n.w:
            px = n.x + n.w if dx >= 0 else n.x
            py = cy
        else:
            px = cx
            py = n.y + n.h if dy >= 0 else n.y
        return px, py

    for e in page.edges:
        if e.a not in byid or e.b not in byid or e.a == e.b:
            continue
        a, b = byid[e.a], byid[e.b]
        x1, y1 = anchor(a, b.x + b.w / 2, b.y + b.h / 2)
        x2, y2 = anchor(b, a.x + a.w / 2, a.y + a.h / 2)
        dash = 'stroke-dasharray="6,4"' if e.dashed else ""
        s.append(f'<line x1="{x1*scale:.1f}" y1="{y1*scale:.1f}" x2="{x2*scale:.1f}" y2="{y2*scale:.1f}" '
                 f'stroke="{e.color}" stroke-width="1.6" marker-end="url(#arrow)" {dash}/>')
        if e.label:
            mx, my = (x1 + x2) / 2 * scale, (y1 + y2) / 2 * scale
            s.append(f'<rect x="{mx-len(e.label)*3.3:.1f}" y="{my-7:.1f}" width="{len(e.label)*6.6:.1f}" height="13" fill="white" opacity="0.85"/>')
            s.append(f'<text x="{mx:.1f}" y="{my+3:.1f}" font-size="10" fill="#555" text-anchor="middle">{esc(e.label)}</text>')

    def wrap(text: str, max_px: float, font_px: float) -> list[str]:
        maxc = max(6, int(max_px / (0.55 * font_px)))
        lines, cur = [], ""
        for wd in text.split():
            t = (cur + " " + wd).strip()
            if len(t) <= maxc:
                cur = t
            else:
                if cur:
                    lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
        return lines or [""]

    def draw_node(n: Node):
        x, y, w, h = n.x * scale, n.y * scale, n.w * scale, n.h * scale
        s.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="5" fill="{n.fill}" stroke="{n.line}" stroke-width="1.6"/>')
        title_sz = 0.155 * scale
        row_sz = 0.125 * scale
        step = LINE_H * scale
        pad = 0.12 * scale
        if n.align == "left":
            tx = x + pad
            s.append(f'<text x="{tx:.1f}" y="{y+0.28*scale:.1f}" font-size="{title_sz:.1f}" font-weight="bold" fill="{NAVY}">{esc(n.title)}</text>')
            s.append(f'<line x1="{x:.1f}" y1="{y+0.40*scale:.1f}" x2="{x+w:.1f}" y2="{y+0.40*scale:.1f}" stroke="{n.line}" stroke-width="0.8" opacity="0.6"/>')
            yy = y + 0.60 * scale
            for row in n.rows:
                for seg in row.split("\n"):
                    for ln in wrap(seg, w - 2 * pad, row_sz):
                        s.append(f'<text x="{tx:.1f}" y="{yy:.1f}" font-size="{row_sz:.1f}" fill="#333">{esc(ln)}</text>')
                        yy += step
        else:
            title_lines = n.title.split("\n")
            dlines: list[str] = []
            for row in n.rows:
                for seg in row.split("\n"):
                    dlines += wrap(seg, w - 2 * pad, row_sz)
            block = len(title_lines) * title_sz * 1.15 + (0.08 * scale if dlines else 0) + len(dlines) * step
            cx = x + w / 2
            yy = y + max(0.22 * scale, (h - block) / 2) + title_sz * 0.9
            for tl in title_lines:
                s.append(f'<text x="{cx:.1f}" y="{yy:.1f}" font-size="{title_sz:.1f}" font-weight="bold" fill="{NAVY}" text-anchor="middle">{esc(tl)}</text>')
                yy += title_sz * 1.15
            yy += 0.06 * scale
            for ln in dlines:
                s.append(f'<text x="{cx:.1f}" y="{yy:.1f}" font-size="{row_sz:.1f}" fill="#333" text-anchor="middle">{esc(ln)}</text>')
                yy += step
    # note first (background), then nodes
    if page.note:
        note = Node("_note", "Note", [page.note], 0.6, page.h - 1.4, min(page.w - 1.2, 30.0), 1.1, fill="#FFFDE7", line="#BFAE00", align="left")
        draw_node(note)
    for n in page.nodes:
        draw_node(n)
    s.append("</svg>")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(s), encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/diagrams")
    a = ap.parse_args()
    out = Path(a.out)
    pages = build_pages()
    drawio = write_drawio(pages, out / "CIA_Documentation.drawio")
    svgs = []
    for i, page in enumerate(pages):
        slug = f"{i+1}_" + "".join(c if c.isalnum() else "_" for c in page.name.lower()).strip("_")
        svgs.append(write_svg(page, out / f"{slug}.svg"))
    print("wrote", drawio)
    for sv in svgs:
        print("wrote", sv)


if __name__ == "__main__":
    main()
