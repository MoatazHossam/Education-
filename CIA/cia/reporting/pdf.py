"""Executive Report (PDF, ReportLab).

Sections 1-10 of the executive report, preceded by an identity block and the coverage banner. Every page
footer repeats the banner (COMPLETE / INCOMPLETE) and the analysis ID.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import HorizontalBarChart, VerticalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from cia import APP_NAME
from cia.core.constants import Severity, Verification
from cia.reporting.common import basis_label, fmt_bytes, fmt_dt, fmt_int, fmt_pct, ref, safe_evidence, severity_label
from cia.reporting.context import ReportContext

# Right-to-left shaping. ReportLab does not reshape Arabic letters into their connected forms or apply the
# Unicode bidirectional algorithm, so Arabic comes out disconnected and in reversed order. When these two
# optional libraries are present, RTL runs are reshaped + reordered to visual order before drawing; without
# them, text is left unchanged (English is unaffected either way).
try:
    import arabic_reshaper

    try:
        from bidi.algorithm import get_display
    except Exception:  # pragma: no cover - newer python-bidi moved the symbol
        from bidi import get_display
    _RTL_OK = True
except Exception:  # pragma: no cover - libraries not installed
    _RTL_OK = False

# Hebrew, Arabic, Syriac, Thaana, Arabic Supplement/Extended-A and the Arabic Presentation Forms.
_RTL_RE = re.compile(r"[\u0590-\u05FF\u0600-\u06FF\u0700-\u074F\u0780-\u07BF\u0750-\u077F\u08A0-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]")


def _shape_rtl(s: str) -> str:
    """Reshape + reorder Arabic/Hebrew runs to visual order for a SINGLE line (canvas String / chart labels).
    No-op for text with no RTL characters, or when the optional libraries are unavailable."""
    if not (_RTL_OK and s and _RTL_RE.search(s)):
        return s
    try:
        return get_display(arabic_reshaper.reshape(s))
    except Exception:  # pragma: no cover - never let shaping break report generation
        return s


def _rtl_wrap_lines(s: str, font: str, size: float, avail: float) -> list[str]:
    """Greedily wrap ``s`` to ``avail`` points in LOGICAL (reading) order. Returns the lines still in logical
    order; the caller reshapes + reorders each line for display. Wrapping must happen in logical order - if
    you reorder the whole string to visual order first and then let it wrap, the *line order* comes out
    reversed (the last words land on the first line), which is the classic broken-Arabic-PDF bug."""
    out: list[str] = []
    for part in s.split("\n"):
        cur = ""
        for word in part.split():
            trial = f"{cur} {word}".strip()
            width = pdfmetrics.stringWidth(get_display(arabic_reshaper.reshape(trial)), font, size)
            if cur and width > avail:
                out.append(cur)
                cur = word
            else:
                cur = trial
        out.append(cur)
    return out

SEV_COLORS = {
    Severity.CRITICAL: colors.HexColor("#8B0000"),
    Severity.HIGH: colors.HexColor("#D9480F"),
    Severity.MEDIUM: colors.HexColor("#E8A317"),
    Severity.LOW: colors.HexColor("#2F6FB3"),
    Severity.INFO: colors.HexColor("#7A7A7A"),
}
FONT_CANDIDATES = [
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/consola.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf", "/Library/Fonts/Courier New.ttf"),
]
_REGISTERED: tuple[str, str, str] | None = None


def _fonts(mode: str) -> tuple[str, str, str, bool]:
    """Return (regular, bold, mono, unicode_capable). ``mode`` = auto | standard."""
    global _REGISTERED
    if mode == "standard":
        return "Helvetica", "Helvetica-Bold", "Courier", False
    if _REGISTERED is None:
        windir = os.environ.get("WINDIR")
        candidates = list(FONT_CANDIDATES)
        if windir:
            candidates.insert(0, tuple(str(Path(windir) / "Fonts" / f) for f in ("arial.ttf", "arialbd.ttf", "consola.ttf")))
        for reg, bold, mono in candidates:
            if Path(reg).exists() and Path(bold).exists():
                try:
                    pdfmetrics.registerFont(TTFont("CIA-Regular", reg))
                    pdfmetrics.registerFont(TTFont("CIA-Bold", bold))
                    mono_name = "Courier"
                    if Path(mono).exists():
                        pdfmetrics.registerFont(TTFont("CIA-Mono", mono))
                        mono_name = "CIA-Mono"
                    for bold_flag, italic_flag, face in ((0, 0, "CIA-Regular"), (1, 0, "CIA-Bold"), (0, 1, "CIA-Regular"), (1, 1, "CIA-Bold")):
                        addMapping("CIA-Regular", bold_flag, italic_flag, face)
                        addMapping("CIA-Bold", bold_flag, italic_flag, face if bold_flag else "CIA-Regular")
                    _REGISTERED = ("CIA-Regular", "CIA-Bold", mono_name)
                    break
                except Exception:
                    continue
        if _REGISTERED is None:
            _REGISTERED = ("Helvetica", "Helvetica-Bold", "Courier")
    return _REGISTERED[0], _REGISTERED[1], _REGISTERED[2], _REGISTERED[0] != "Helvetica"


class _Writer:
    def __init__(self, ctx: ReportContext, font_mode: str) -> None:
        self.ctx = ctx
        self.reg, self.bold, self.mono, self.unicode = _fonts(font_mode)
        ss = getSampleStyleSheet()
        self.st = {
            "title": ParagraphStyle("t", parent=ss["Title"], fontName=self.bold, fontSize=20, leading=24),
            "h1": ParagraphStyle("h1", parent=ss["Heading1"], fontName=self.bold, fontSize=15, leading=19, spaceBefore=10, spaceAfter=6,
                                 textColor=colors.HexColor("#1F3A5F")),
            "h2": ParagraphStyle("h2", parent=ss["Heading2"], fontName=self.bold, fontSize=12, leading=15, spaceBefore=6, spaceAfter=4),
            "body": ParagraphStyle("b", parent=ss["BodyText"], fontName=self.reg, fontSize=9.5, leading=12.5, spaceAfter=4),
            "small": ParagraphStyle("s", parent=ss["BodyText"], fontName=self.reg, fontSize=7.8, leading=9.6),
            "cell": ParagraphStyle("c", parent=ss["BodyText"], fontName=self.reg, fontSize=7.6, leading=9.2),
            "cellb": ParagraphStyle("cb", parent=ss["BodyText"], fontName=self.bold, fontSize=7.6, leading=9.2),
            "cellh": ParagraphStyle("ch", parent=ss["BodyText"], fontName=self.bold, fontSize=7.6, leading=9.2, textColor=colors.white),
            "mono": ParagraphStyle("m", parent=ss["Code"], fontName=self.mono, fontSize=7, leading=8.6),
            "banner": ParagraphStyle("bn", parent=ss["BodyText"], fontName=self.bold, fontSize=13, leading=17, alignment=TA_CENTER,
                                     textColor=colors.white),
        }

    # ------------------------------------------------------------------ text helpers
    def t(self, value: Any, limit: int | None = None) -> str:
        """Escape a value for a SINGLE-LINE context (canvas String, chart title/axis labels). RTL text is
        reshaped + reordered to visual order here; for wrapping Paragraphs use ``para``/``cell`` instead,
        which reorder per wrapped line (see ``_rtl_html``)."""
        s = "" if value is None else str(value)
        if limit and len(s) > limit:
            s = s[: limit - 1] + "\u2026"
        if not self.unicode:
            s = s.encode("cp1252", "replace").decode("cp1252")  # standard (non-Unicode) font: Arabic cannot render
        else:
            s = _shape_rtl(s)  # reshape + reorder Arabic/Hebrew so it renders correctly with a Unicode font
        return escape(s)

    def _rtl_html(self, s: str, style: ParagraphStyle, width: float) -> str | None:
        """For text containing RTL characters, wrap it to ``width`` in LOGICAL order, then reshape + reorder
        each line to visual order and join with ``<br/>``. This is what makes Arabic render correctly inside a
        wrapping Paragraph: reordering the whole string first (as ``_shape_rtl`` does) reverses the *line order*
        once ReportLab wraps it. Returns None when the text has no RTL (use the normal path) or shaping is off."""
        if not (self.unicode and _RTL_OK and _RTL_RE.search(s)):
            return None
        try:
            avail = max(10.0, width - 10.0)  # leave room for cell padding so ReportLab never re-wraps a line
            lines = _rtl_wrap_lines(s, style.fontName, style.fontSize, avail)
            return "<br/>".join(escape(get_display(arabic_reshaper.reshape(ln))) for ln in lines)
        except Exception:  # pragma: no cover - never let shaping break report generation
            return escape(_shape_rtl(s))

    def cell(self, value: Any, style_name: str, width: float, limit: int | None = None) -> Paragraph:
        """A table/paragraph cell that renders RTL text correctly inside its column ``width`` (in points)."""
        s = "" if value is None else str(value)
        if limit and len(s) > limit:
            s = s[: limit - 1] + "\u2026"
        style = self.st[style_name]
        html = self._rtl_html(s, style, width)
        if html is not None:
            rstyle = ParagraphStyle(style_name + "_rtl", parent=style, alignment=TA_RIGHT)
            return Paragraph(html, rstyle)
        return Paragraph(self.t(s), style)

    def _clip(self, value: Any, limit: int) -> str:
        """Truncate a RAW value (no shaping/escaping) for passing into table()/kv(), which shape it once."""
        s = "" if value is None else str(value)
        return s if len(s) <= limit else s[: limit - 1] + "\u2026"

    def p(self, text: str, style: str = "body") -> Paragraph:
        return Paragraph(text, self.st[style])

    def para(self, value: Any, style: str = "body", limit: int | None = None, width: float = 17 * cm) -> Paragraph:
        return self.cell(value, style, width, limit)

    def table(self, header: list[str], rows: list[list[Any]], widths: list[float] | None = None, zebra: bool = True) -> Table:
        ncol = len(header)
        cw = list(widths) if widths else [17.0 * cm / max(1, ncol)] * ncol
        data = [[self.cell(h, "cellh", cw[i] if i < len(cw) else 4 * cm) for i, h in enumerate(header)]]
        for r in rows:
            data.append([c if isinstance(c, (Paragraph, Drawing))
                         else self.cell(c, "cell", cw[i] if i < len(cw) else 4 * cm, 600) for i, c in enumerate(r)])
        tbl = Table(data, colWidths=widths, repeatRows=1)
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B0B7C3")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ]
        if zebra:
            for i in range(1, len(data)):
                if i % 2 == 0:
                    style.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#F2F5F9")))
        tbl.setStyle(TableStyle(style))
        return tbl

    def kv(self, pairs: list[tuple[str, Any]], widths: tuple[float, float] = (5.2 * cm, 11.8 * cm)) -> Table:
        data = [[self.cell(k, "cellb", widths[0]), self.cell(v, "cell", widths[1], 800)] for k, v in pairs]
        tbl = Table(data, colWidths=list(widths))
        tbl.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B0B7C3")),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EEF1F6")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return tbl

    def banner(self) -> Table:
        complete = self.ctx.complete
        tbl = Table([[Paragraph(self.t(self.ctx.banner), self.st["banner"])]], colWidths=[17 * cm])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#1E7B34") if complete else colors.HexColor("#B42318")),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ]))
        return tbl

    def hbar(self, labels: list[str], values: list[float], title: str, width: float = 16 * cm) -> Drawing:
        n = max(1, len(values))
        height = 30 + 16 * n
        d = Drawing(width, height + 20)
        d.add(String(0, height + 8, self.t(title).replace("&amp;", "&"), fontName=self.bold, fontSize=9))
        if not values or max(values) <= 0:
            d.add(String(0, height - 10, "No data", fontName=self.reg, fontSize=8))
            return d
        ch = HorizontalBarChart()
        ch.x, ch.y = 120, 10
        ch.width, ch.height = width - 150, height - 20
        ch.data = [values]
        ch.categoryAxis.categoryNames = [_shape_rtl(lbl[:24]) for lbl in labels]  # single-line axis labels
        ch.categoryAxis.labels.fontName = self.reg
        ch.categoryAxis.labels.fontSize = 7
        ch.valueAxis.labels.fontName = self.reg
        ch.valueAxis.labels.fontSize = 7
        ch.valueAxis.valueMin = 0
        ch.bars[0].fillColor = colors.HexColor("#2F6FB3")
        ch.barLabelFormat = "%d"
        ch.barLabels.fontName = self.reg
        ch.barLabels.fontSize = 6.5
        ch.barLabels.nudge = 8
        d.add(ch)
        return d

    def severity_chart(self, counts: dict[str, int]) -> Drawing:
        d = Drawing(16 * cm, 150)
        d.add(String(0, 140, "Security findings by severity", fontName=self.bold, fontSize=9))
        vals = [counts.get(s, 0) for s in Severity.ORDER]
        if sum(vals) == 0:
            d.add(String(0, 110, "No security findings recorded (this is not evidence of security).", fontName=self.reg, fontSize=8))
            return d
        ch = VerticalBarChart()
        ch.x, ch.y, ch.width, ch.height = 40, 20, 14 * cm - 40, 105
        ch.data = [vals]
        ch.categoryAxis.categoryNames = [Severity.LABELS[s] for s in Severity.ORDER]
        ch.categoryAxis.labels.fontName = self.reg
        ch.categoryAxis.labels.fontSize = 7
        ch.valueAxis.labels.fontName = self.reg
        ch.valueAxis.labels.fontSize = 7
        ch.valueAxis.valueMin = 0
        for i, s in enumerate(Severity.ORDER):
            ch.bars[(0, i)].fillColor = SEV_COLORS[s]
        ch.barLabelFormat = "%d"
        ch.barLabels.fontName = self.reg
        ch.barLabels.fontSize = 7
        ch.barLabels.nudge = 6
        d.add(ch)
        return d

    # ------------------------------------------------------------------ sections
    def build(self) -> list[Any]:
        c = self.ctx
        idn = c.identity
        story: list[Any] = []
        story.append(self.p(self.t(f"{APP_NAME} - Executive Report"), "title"))
        story.append(self.banner())
        story.append(Spacer(1, 8))
        tools = ", ".join(f"{k} {v}" for k, v in sorted(c.tool_versions.items())) or "-"
        story.append(self.kv([
            ("Analysis ID", idn["analysis_id"]),
            ("Archive filename", idn.get("archive_filename") or "-"),
            ("Archive SHA-256", idn.get("archive_sha256") or ("n/a (directory input)" if idn.get("source_kind") == "directory" else "-")),
            ("Archive size", fmt_bytes(idn.get("archive_size_bytes")) if idn.get("archive_size_bytes") else "-"),
            ("Analysis started", fmt_dt(idn.get("started_at"))),
            ("Analysis finished", fmt_dt(idn.get("finished_at"))),
            ("Run status", idn.get("status")),
            ("Report generated", fmt_dt(c.generated_at)),
            ("CIA version", idn.get("cia_version")),
            ("Tool versions", tools),
        ]))
        cov = c.coverage
        unmet = [x for x in cov.get("conditions", []) if not x["satisfied"]]
        if unmet:
            story.append(Spacer(1, 4))
            story.append(self.p("<b>Unmet coverage conditions:</b> " + "; ".join(self.t(f"{x['condition']} ({x['detail']})") for x in unmet), "small"))
        story += self.section1()
        story += self.section2()
        story += self.section3()
        story += self.section4()
        story += self.section5()
        story += self.section6()
        story += self.section7()
        story += self.section8()
        story += self.section9()
        story += self.section10()
        if c.d365:
            story += self.section_generic(c.d365, "the D365 deliverables and XLSX workbook", "D365")
        if c.android:
            story += self.section_generic(c.android, "the XLSX workbook and JSON export", "Android")
        story += self.section_limitations()
        story += self.section_config()
        return story

    def section1(self) -> list[Any]:
        c, cov, sec, q, dup = self.ctx, self.ctx.coverage, self.ctx.security, self.ctx.quality, self.ctx.duplicates
        out: list[Any] = [self.p("1. Executive summary", "h1")]
        n_proj = len(c.projects)
        langs = [lang["language"] for lang in c.languages[:5]]
        out.append(self.para(
            f"Analysis {c.run_id} covered {fmt_int(cov['files_discovered'])} discovered files ({fmt_bytes(cov.get('total_bytes'))}) "
            f"and detected {n_proj} project{'s' if n_proj != 1 else ''}. Inventory coverage is {fmt_pct(cov['inventory_coverage_pct'])}; "
            f"content-analysis coverage is {fmt_pct(cov['content_analysis_coverage_pct'])} of {fmt_int(cov['eligible_files'])} eligible files "
            f"({fmt_pct(cov['content_analysis_coverage_incl_partial_pct'])} including partially analysed files)."
        ))
        if langs:
            out.append(self.para("Most prevalent languages by lines of code: " + ", ".join(langs) + "."))
        bs = sec["by_severity"]
        bv = sec["by_verification"]
        out.append(self.para(
            f"Security: {fmt_int(sec['total'])} findings - {bs.get('critical', 0)} critical, {bs.get('high', 0)} high, {bs.get('medium', 0)} medium, "
            f"{bs.get('low', 0)} low, {bs.get('info', 0)} informational. By certainty: {bv.get(Verification.CONFIRMED, 0)} confirmed issues "
            f"(deterministic matches, not proven exploitable), {bv.get(Verification.POTENTIAL, 0)} potential vulnerabilities, "
            f"{bv.get(Verification.HEURISTIC, 0)} heuristic warnings."
        ))
        out.append(self.para(f"Code quality: {fmt_int(q['total'])} quality findings across {len(q['by_category'])} categories."))
        out.append(self.para(
            f"Duplication: {fmt_int(dup['exact_groups'])} groups of byte-identical files ({fmt_bytes(dup['wasted_bytes'])} redundant); "
            f"{fmt_int(dup['similar_projects_total'])} project pairs with recorded similarity."
        ))
        out.append(self.para(f"Coverage status: {c.banner}."))
        return out

    def section2(self) -> list[Any]:
        c, cov = self.ctx, self.ctx.coverage
        out: list[Any] = [self.p("2. Portfolio overview", "h1")]
        kinds: dict[str, int] = {}
        for p in c.projects:
            kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
        tot_code = sum(p["code_lines"] or 0 for p in c.projects)
        tot_lines = sum(p["total_lines"] or 0 for p in c.projects)
        out.append(self.kv([
            ("Projects detected", f"{len(c.projects)} ({', '.join(f'{k}: {v}' for k, v in sorted(kinds.items())) or '-'})"),
            ("Git repositories", sum(1 for p in c.projects if p["is_git_repo"])),
            ("Lines (all text files in projects)", fmt_int(tot_lines)),
            ("Code lines (analysed files)", fmt_int(tot_code)),
            ("Languages", len(c.languages)),
            ("Dependencies recorded", f"{fmt_int(c.dependencies['total'])} ({fmt_int(c.dependencies['direct'])} direct)"),
            ("Architecture components recorded", fmt_int(c.components["total"])),
        ]))
        out.append(self.p("Coverage statistics (separate metrics)", "h2"))
        ex = cov["extraction"]
        out.append(self.table(["Metric", "Value"], [
            ["Files discovered", fmt_int(cov["files_discovered"])],
            ["Files inventoried", fmt_int(cov["files_inventoried"])],
            ["Inventory coverage", fmt_pct(cov["inventory_coverage_pct"])],
            ["Total extracted files", fmt_int(cov["total_extracted_files"])],
            ["Eligible for content analysis", fmt_int(cov["eligible_files"])],
            ["Fully analysed", fmt_int(cov["fully_analyzed"])],
            ["Partially analysed", fmt_int(cov["partially_analyzed"])],
            ["Metadata only", fmt_int(cov["metadata_only"])],
            ["Excluded by policy", fmt_int(cov["excluded"])],
            ["Failed", fmt_int(cov["failed"])],
            ["Pending", fmt_int(cov["pending"])],
            ["Content analysis coverage", fmt_pct(cov["content_analysis_coverage_pct"])],
            ["Content analysis coverage incl. partial", fmt_pct(cov["content_analysis_coverage_incl_partial_pct"])],
            ["Extraction: blocked / encrypted / failed / duplicate paths",
             f"{ex['blocked']} / {ex['encrypted']} / {ex['failed']} / {ex['duplicate_path']}"],
            ["Project discovery coverage",
             fmt_pct(cov["project_discovery_coverage"].get("coverage")) if cov["project_discovery_coverage"].get("measurable")
             else cov["project_discovery_coverage"].get("note", "not measurable")],
        ], widths=[8 * cm, 9 * cm]))
        return out

    def section3(self) -> list[Any]:
        c = self.ctx
        out: list[Any] = [self.p("3. Project inventory", "h1")]
        if not c.projects:
            out.append(self.para("No projects were detected (no project markers found or discovery did not run)."))
            return out
        cap = 150
        rows = []
        for p in c.projects[:cap]:
            sc = p["security_counts"]
            rows.append([p["uid"], self._clip(p["name"], 40), p["kind"], p["primary_language"] or "-", fmt_int(p["file_count"]),
                         fmt_int(p["code_lines"]), f"{sc.get('critical', 0)}/{sc.get('high', 0)}", p["root_path"] or "(root)"])
        out.append(self.table(["ID", "Name", "Kind", "Primary language", "Files", "Code lines", "Crit/High", "Root"],
                              rows, widths=[1.3 * cm, 3.2 * cm, 2.2 * cm, 2.2 * cm, 1.3 * cm, 1.6 * cm, 1.4 * cm, 3.8 * cm]))
        if len(c.projects) > cap:
            out.append(self.para(f"Showing {cap} of {len(c.projects)} projects; the complete list is in the XLSX workbook.", "small"))
        return out

    def section4(self) -> list[Any]:
        c = self.ctx
        out: list[Any] = [self.p("4. Technology landscape", "h1")]
        top = c.languages[:12]
        out.append(self.hbar([lang["language"] for lang in top], [float(lang["code_lines"] or lang["lines"]) for lang in top],
                             "Lines of code by language (top 12)"))
        out.append(self.table(["Language", "Files", "Lines", "Code lines", "Projects"],
                              [[lang["language"], fmt_int(lang["files"]), fmt_int(lang["lines"]), fmt_int(lang["code_lines"]), lang["projects"]]
                               for lang in c.languages[:25]], widths=[5 * cm, 2.5 * cm, 3 * cm, 3 * cm, 2.5 * cm]))
        if c.ecosystems:
            out.append(self.para("Build ecosystems (number of projects): " + ", ".join(f"{k} ({v})" for k, v in c.ecosystems.items()) + "."))
        fw: dict[str, int] = {}
        for p in c.projects:
            for f in p["frameworks"] or []:
                name = f if isinstance(f, str) else (f.get("name") if isinstance(f, dict) else str(f))
                if name:
                    fw[name] = fw.get(name, 0) + 1
        if fw:
            out.append(self.para("Frameworks detected (number of projects): " + ", ".join(f"{k} ({v})" for k, v in sorted(fw.items(), key=lambda x: -x[1])[:30]) + "."))
        return out

    def section5(self) -> list[Any]:
        c, sec = self.ctx, self.ctx.security
        out: list[Any] = [self.p("5. Overall risk summary", "h1"), self.severity_chart(sec["by_severity"])]
        rows = [[k, fmt_int(v)] for k, v in sorted(sec["by_class"].items())]
        rows += [[Verification.LABELS.get(k, k), fmt_int(v)] for k, v in sorted(sec["by_verification"].items())]
        if rows:
            out.append(self.table(["Finding class / certainty", "Count"], rows, widths=[10 * cm, 4 * cm]))
        risky = sorted(c.projects, key=lambda p: (-(p["security_counts"].get("critical", 0)), -(p["security_counts"].get("high", 0))))[:10]
        risky = [p for p in risky if p["security_total"]]
        if risky:
            out.append(self.p("Projects with the most severe findings", "h2"))
            out.append(self.table(["Project", "Critical", "High", "Medium", "Low", "Info", "Risk index (heuristic)"], [
                [f"{p['uid']} {p['name']}", *[p["security_counts"].get(s, 0) for s in Severity.ORDER],
                 p["risk"].get("security_risk_index", p["risk"].get("risk_index", "-"))]
                for p in risky
            ], widths=[5.5 * cm, 1.5 * cm, 1.5 * cm, 1.5 * cm, 1.5 * cm, 1.5 * cm, 3.5 * cm]))
        out.append(self.para("The absence of findings for a project is not evidence that it is secure.", "small"))
        return out

    def section6(self) -> list[Any]:
        sec = self.ctx.security
        out: list[Any] = [self.p("6. Critical findings", "h1")]
        items = [f for f in sec["top"] if f["severity"] in (Severity.CRITICAL, Severity.HIGH)][:40]
        if not items:
            out.append(self.para("No critical or high severity findings were recorded."))
            return out
        for f in items:
            block = [
                self.p(f"<b>{self.t(f['uid'])} - {self.t(severity_label(f['severity']))} - {self.t(f['title'], 160)}</b>", "body"),
                self.p(self.t(f"Project {f['project_uid'] or '-'} | {ref(f['path'], f['line'])} | rule {f['rule_id']} | "
                              f"{Verification.LABELS.get(f['verification_status'], f['verification_status'])} | confidence {f['confidence']} | "
                              f"scanner {f['scanner']}"), "small"),
            ]
            ev = safe_evidence(f.get("evidence"), 300)
            if ev:
                block.append(self.p(self.t(ev), "mono"))
            if f.get("remediation"):
                block.append(self.p("Remediation: " + self.t(f["remediation"], 400), "small"))
            block.append(Spacer(1, 4))
            out.append(KeepTogether(block))
        if len(items) == 40:
            out.append(self.para("Only the first 40 critical/high findings are listed; see the XLSX workbook for all findings.", "small"))
        return out

    def section7(self) -> list[Any]:
        c, q = self.ctx, self.ctx.quality
        out: list[Any] = [self.p("7. Quality overview", "h1")]
        if q["by_category"]:
            out.append(self.table(["Category", "Findings"], [[k, fmt_int(v)] for k, v in sorted(q["by_category"].items(), key=lambda x: -x[1])],
                                  widths=[8 * cm, 4 * cm]))
        else:
            out.append(self.para("No quality findings were recorded."))
        if q["by_basis"]:
            out.append(self.para("Basis of quality findings: " + ", ".join(f"{k}: {v}" for k, v in q["by_basis"].items())
                                 + " ('measured' = computed metric; 'heuristic' = indicator requiring review)."))
        rows = []
        for p in c.projects:
            qi = p["quality"]
            cx = p["complexity"]
            if not qi and not cx:
                continue
            rows.append([f"{p['uid']} {p['name']}", qi.get("quality_index", "-"), cx.get("avg_complexity", "-"), cx.get("max_complexity", "-"),
                         p["test_file_count"], p["quality_total"]])
        if rows:
            out.append(self.p("Per-project indicators", "h2"))
            out.append(self.table(["Project", "Quality index (heuristic)", "Avg complexity", "Max complexity", "Test files", "Quality findings"],
                                  rows[:60], widths=[5.5 * cm, 3 * cm, 2.2 * cm, 2.2 * cm, 2 * cm, 2.1 * cm]))
        return out

    def section8(self) -> list[Any]:
        dup = self.ctx.duplicates
        out: list[Any] = [self.p("8. Major duplication opportunities", "h1")]
        if dup["similar_projects"]:
            out.append(self.p("Similar or related projects", "h2"))
            out.append(self.table(["Project A", "Project B", "Combined", "Content Jaccard", "Classification", "Confidence"], [
                [f"{s['a_uid']} {s['a_name']}", f"{s['b_uid']} {s['b_name']}", f"{(s['combined'] or 0):.2f}", f"{(s['content_jaccard'] or 0):.2f}",
                 s["classification"] or "-", s["confidence"]]
                for s in dup["similar_projects"][:15]
            ], widths=[4 * cm, 4 * cm, 1.8 * cm, 2.2 * cm, 3.2 * cm, 1.8 * cm]))
        if dup["exact"]:
            out.append(self.p("Largest groups of identical files", "h2"))
            out.append(self.table(["SHA-256 (prefix)", "Copies", "Size", "Projects", "Example paths"], [
                [g["sha256"][:16], g["count"], fmt_bytes(g["size_bytes"]), g["projects"], "; ".join(x["path"] for x in g["paths"][:3])]
                for g in dup["exact"][:10]
            ], widths=[3 * cm, 1.4 * cm, 1.8 * cm, 1.6 * cm, 9.2 * cm]))
        shared = [x for x in dup["candidates"] if x["kind"] in ("shared_component", "repeated_schema", "repeated_api")]
        if shared:
            out.append(self.p("Shared components and repeated implementations", "h2"))
            out.append(self.table(["Kind", "Left", "Right", "Similarity", "Classification"], [
                [x["kind"], x["left"] or "-", x["right"] or "-", f"{x['similarity']:.2f}" if x["similarity"] is not None else "-", x["classification"] or "-"]
                for x in shared[:15]
            ], widths=[3 * cm, 5 * cm, 5 * cm, 1.8 * cm, 2.2 * cm]))
        if not (dup["similar_projects"] or dup["exact"] or shared):
            out.append(self.para("No duplication candidates were recorded."))
        else:
            out.append(self.para("Similarity is computed from content hashes, file signatures, structure and dependencies; names alone are "
                                 "never used to declare duplicates.", "small"))
        return out

    def section9(self) -> list[Any]:
        c = self.ctx
        out: list[Any] = [self.p("9. Strategic observations", "h1")]
        portfolio = [i for i in c.insights if not i["project_id"]]
        if not portfolio:
            portfolio = c.insights[:20]
        if not portfolio:
            out.append(self.para("No strategic observations were recorded for this run (architecture / cross-project phases may not have run)."))
        for i in portfolio[:25]:
            ev = ", ".join(ref(e.get("path"), e.get("line")) if isinstance(e, dict) else str(e) for e in (i["evidence"] or [])[:3])
            out.append(self.p(
                f"<b>[{self.t(basis_label(i['basis']))}, confidence {self.t(i['confidence'])}]</b> "
                f"{self.t((i['project_uid'] + ': ') if i['project_uid'] else '')}{self.t(i['statement'], 500)}"
                + (f" <font size=7>(evidence: {self.t(ev, 300)})</font>" if ev else ""),
                "body",
            ))
        return out

    def section10(self) -> list[Any]:
        c = self.ctx
        out: list[Any] = [self.p("10. Recommended priorities", "h1")]
        if not c.recommendations:
            out.append(self.para("No recommendations were generated for this run."))
            return out
        rows = []
        for r in c.recommendations[:30]:
            rows.append([f"P{r['priority']}", r["project_uid"] or "Portfolio", r["category"], self._clip(r["title"], 160), self._clip(r["rationale"], 300)])
        out.append(self.table(["Priority", "Scope", "Category", "Recommendation", "Rationale"], rows,
                              widths=[1.4 * cm, 1.8 * cm, 2.3 * cm, 5 * cm, 6.5 * cm]))
        out.append(self.para("Recommendations are generated by deterministic rules from the recorded findings (basis: Recommendation).", "small"))
        return out

    def section_generic(self, d: dict[str, Any], full_list_in: str, label: str) -> list[Any]:
        """A report section (title, summary, KPIs, tables, limitations): D365 F&O, Android packages."""
        out: list[Any] = [PageBreak(), self.p(self.t(d.get("title", "")), "h1")]
        for s in d.get("summary", []):
            out.append(self.para(s))
        if d.get("kpis"):
            out.append(self.kv([(k.get("label", ""), k.get("value", "")) for k in d["kpis"]]))
        for tbl in d.get("tables", [])[:4]:
            cols = [str(x) for x in tbl.get("columns", [])][:7]
            rows = [[r[i] if i < len(r) else "" for i in range(len(cols))] for r in (tbl.get("rows") or [])[:15]]
            out.append(self.p(self.t(tbl.get("title", "")), "h2"))
            if cols and rows:
                out.append(self.table(cols, rows))
            total = len(tbl.get("rows") or [])
            note = tbl.get("note")
            if total > 15:
                note = (note + " " if note else "") + f"Showing 15 of {total} rows; see {full_list_in}."
            if note:
                out.append(self.para(note, "small"))
        if len(d.get("tables", [])) > 4:
            out.append(self.para(f"{len(d['tables']) - 4} further {label} tables are in the Technical Report and {full_list_in}.", "small"))
        for lim in d.get("limitations", []):
            out.append(self.para("Limitation: " + str(lim), "small"))
        return out

    def section_limitations(self) -> list[Any]:
        out: list[Any] = [PageBreak(), self.p("Known limitations", "h1")]
        for lim in self.ctx.limitations:
            out.append(self.para("\u2022 " + lim, "small"))
        if self.ctx.notes:
            out.append(self.p("Report notes", "h2"))
            for n in self.ctx.notes:
                out.append(self.para("\u2022 " + n, "small"))
        return out

    def section_config(self) -> list[Any]:
        cfg = self.ctx.config or {}
        out: list[Any] = [self.p("Configuration summary", "h1")]
        lim = cfg.get("limits", {})
        an = cfg.get("analysis", {})
        tools = cfg.get("tools", {})
        ai = cfg.get("ai", {})
        out.append(self.kv([
            ("Analysis workers", an.get("workers", "-")),
            ("Max source file size", fmt_bytes(an.get("max_source_file_bytes")) if an.get("max_source_file_bytes") else "-"),
            ("Max source file lines", fmt_int(an.get("max_source_file_lines"))),
            ("Excluded directory names", ", ".join(an.get("excluded_dir_names", [])[:40]) or "-"),
            ("Analyse excluded dirs / generated files", f"{an.get('analyze_excluded_dirs', False)} / {an.get('analyze_generated_files', False)}"),
            ("Max total uncompressed size", fmt_bytes(lim.get("max_total_uncompressed_bytes")) if lim.get("max_total_uncompressed_bytes") else "-"),
            ("Max file size", fmt_bytes(lim.get("max_file_size_bytes")) if lim.get("max_file_size_bytes") else "-"),
            ("Max compression ratio (entry / total)", f"{lim.get('max_compression_ratio', '-')} / {lim.get('max_total_compression_ratio', '-')}"),
            ("Max nested archive depth", lim.get("max_nested_depth", "-")),
            ("Max file count", fmt_int(lim.get("max_file_count"))),
            ("External tools enabled", tools.get("enabled", "-")),
            ("Tools may use network", tools.get("allow_network", False)),
            ("AI layer", f"enabled={ai.get('enabled', False)}, provider={ai.get('provider', 'none')}"),
        ]))
        if self.ctx.tool_runs:
            out.append(self.p("External tool executions", "h2"))
            out.append(self.table(["Tool", "Version", "Status", "Findings", "Duration (s)", "Note"], [
                [t["tool"], t["version"] or "-", t["status"], t["findings"], f"{t['duration_seconds']:.1f}" if t["duration_seconds"] else "-",
                 self._clip(t["error"] or "", 120)]
                for t in self.ctx.tool_runs[:40]
            ], widths=[2.2 * cm, 3.5 * cm, 1.8 * cm, 1.6 * cm, 2 * cm, 5.9 * cm]))
        return out


def write_executive_pdf(ctx: ReportContext, path: Path, font_mode: str = "auto", compress: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    w = _Writer(ctx, font_mode)
    banner = ctx.banner
    run_id = ctx.run_id

    def on_page(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(w.reg, 7)
        canvas.setFillColor(colors.HexColor("#1E7B34") if ctx.complete else colors.HexColor("#B42318"))
        footer = f"{banner}  |  Analysis {run_id}  |  page {doc.page}"
        if not w.unicode:
            footer = footer.encode("cp1252", "replace").decode("cp1252")
        canvas.drawString(2 * cm, 1.1 * cm, footer)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawRightString(A4[0] - 2 * cm, A4[1] - 1.1 * cm, f"{APP_NAME} - Executive Report")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title=f"CIA Executive Report {run_id}",
        subject=f"{banner} - analysis {run_id}",
        author=APP_NAME,
        keywords=f"{run_id}, {ctx.identity.get('archive_sha256') or ''}",
        pageCompression=1 if compress else 0,
    )
    doc.build(w.build(), onFirstPage=on_page, onLaterPages=on_page)
    return path
