"""Findings and Inventory workbook (XLSX, openpyxl write-only mode -> bounded memory).

Every sheet has a formatted header row, frozen panes, an auto-filter and readable column widths. Sheets are
capped at ``reports.max_excel_rows``; when the file inventory is capped the complete inventory is written
as CSV next to the workbook and the cap is stated in the Executive Summary sheet.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from cia.core.constants import AnalysisStatus, Basis, ExtractionStatus, Verification
from cia.database.models import Component, Dependency, FileRecord, QualityFinding, RunEvent, SecurityFinding
from cia.reporting.common import basis_label, clean, excel_safe, safe_evidence
from cia.reporting.context import ReportContext, iter_files, iter_model
from cia.reporting.csv_export import FILE_COLUMNS, file_row, write_files_csv

HEADER_FONT = Font(bold=True, color="FFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
TITLE_FONT = Font(bold=True, size=13)
_ILLEGAL = re.compile(r"[\000-\010]|[\013-\014]|[\016-\037]")
_SHEET_BAD = re.compile(r"[\[\]:*?/\\]")


def sheet_title(name: str, used: set[str]) -> str:
    base = _SHEET_BAD.sub("_", name).strip("'")[:31] or "Sheet"
    title = base
    i = 2
    while title.lower() in used:
        suffix = f" ({i})"
        title = base[: 31 - len(suffix)] + suffix
        i += 1
    used.add(title.lower())
    return title


def _val(v: Any) -> Any:
    v = excel_safe(v)
    if isinstance(v, str):
        v = _ILLEGAL.sub("", v)
    return v


class SheetWriter:
    def __init__(self, wb: Workbook, title: str, header: list[str], widths: list[int] | None = None, cap: int | None = None) -> None:
        self.ws = wb.create_sheet(title)
        self.header = header
        self.cap = cap
        self.rows = 0
        self.truncated = 0
        widths = widths or [18] * len(header)
        for i, w in enumerate(widths, 1):
            self.ws.column_dimensions[get_column_letter(i)].width = w
        self.ws.freeze_panes = "A2"
        cells = []
        for h in header:
            c = WriteOnlyCell(self.ws, value=h)
            c.font = HEADER_FONT
            c.fill = HEADER_FILL
            c.alignment = Alignment(wrap_text=True, vertical="top")
            cells.append(c)
        self.ws.append(cells)

    def add(self, row: list[Any]) -> bool:
        if self.cap is not None and self.rows >= self.cap:
            self.truncated += 1
            return False
        self.ws.append([_val(v) for v in row])
        self.rows += 1
        return True

    def add_all(self, rows: Iterable[list[Any]]) -> None:
        for r in rows:
            self.add(r)

    def close(self, note: str | None = None) -> None:
        last_col = get_column_letter(len(self.header))
        self.ws.auto_filter.ref = f"A1:{last_col}{max(1, self.rows + 1)}"
        if self.truncated:
            self.ws.append([])
            self.ws.append([_val(note or f"Truncated: showing {self.rows} of {self.rows + self.truncated} rows (Excel row limit setting).")])


def write_findings_xlsx(ctx: ReportContext, session: Session, path: Path, max_rows: int | None = None) -> tuple[Path, Path | None]:
    """Write the workbook. Returns (xlsx_path, full_files_csv_path_or_None)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cap = max_rows or ctx.caps.get("excel_rows", 1_000_000)
    cap = max(1, min(cap, 1_048_575))
    run_id = ctx.run_id
    puid = {p["id"]: p["uid"] for p in ctx.projects}
    wb = Workbook(write_only=True)
    used: set[str] = set()
    csv_path: Path | None = None
    notes: list[str] = list(ctx.notes)

    # ---- Files first (to know whether the CSV fallback is needed); sheets are re-ordered at the end.
    total_files = ctx.coverage.get("files_discovered", 0)
    files_ws = SheetWriter(wb, sheet_title("Files", used), FILE_COLUMNS,
                           [11, 9, 60, 40, 28, 9, 12, 14, 12, 11, 66, 19, 11, 7, 10, 8, 8, 8, 8, 8, 8, 6, 6, 13, 40, 10, 11, 14, 50, 9, 22, 40], cap)
    for f in iter_files(session, run_id):
        files_ws.add(file_row(f, puid.get(f.project_id, "") if f.project_id else ""))
    if files_ws.truncated:
        csv_path = path.with_name(path.stem + "_files_full.csv")
        write_files_csv(session, run_id, csv_path, puid)
        notes.append(f"Files sheet capped at {files_ws.rows} of {total_files} rows; the complete inventory is in {csv_path.name}.")
    files_ws.close(f"Truncated: showing {files_ws.rows} of {files_ws.rows + files_ws.truncated} files. Full inventory: {csv_path.name if csv_path else '-'}")

    # ---- Executive Summary
    ex = SheetWriter(wb, sheet_title("Executive Summary", used), ["Item", "Value"], [42, 110])
    idn = ctx.identity
    cov = ctx.coverage
    sec = ctx.security
    rows: list[list[Any]] = [
        ["Report", "CIA Findings and Inventory workbook"],
        ["Coverage status", ctx.banner],
        ["Analysis ID", idn["analysis_id"]],
        ["Archive filename", idn.get("archive_filename")],
        ["Archive SHA-256", idn.get("archive_sha256")],
        ["Archive size (bytes)", idn.get("archive_size_bytes")],
        ["Analysis started (UTC)", idn.get("started_at")],
        ["Analysis finished (UTC)", idn.get("finished_at")],
        ["Report generated (UTC)", ctx.generated_at],
        ["Run status", idn.get("status")],
        ["CIA version", idn.get("cia_version")],
        ["Tool versions", ", ".join(f"{k} {v}" for k, v in sorted(ctx.tool_versions.items()))],
        ["Projects detected", len(ctx.projects)],
        ["Files discovered", cov["files_discovered"]],
        ["Files inventoried", cov["files_inventoried"]],
        ["Inventory coverage (%)", cov["inventory_coverage_pct"]],
        ["Eligible files", cov["eligible_files"]],
        ["Fully analysed", cov["fully_analyzed"]],
        ["Content analysis coverage (%)", cov["content_analysis_coverage_pct"]],
        ["Content analysis coverage incl. partial (%)", cov["content_analysis_coverage_incl_partial_pct"]],
        ["Security findings", sec["total"]],
        *[[f"  {k}", v] for k, v in sec["by_severity"].items()],
        *[[f"  {Verification.LABELS.get(k, k)}", v] for k, v in sec["by_verification"].items()],
        ["Quality findings", ctx.quality["total"]],
        ["Dependencies", ctx.dependencies["total"]],
        ["Duplicate file groups", ctx.duplicates["exact_groups"]],
        ["Similar project pairs", ctx.duplicates["similar_projects_total"]],
    ]
    for n in notes:
        rows.append(["Note", n])
    for lim in ctx.limitations:
        rows.append(["Known limitation", lim])
    ex.add_all(rows)
    ex.close()

    # ---- Projects
    pw = SheetWriter(wb, sheet_title("Projects", used), [
        "Project ID", "Name", "Kind", "Root path", "Parent", "Relationship", "Primary language", "Ecosystems", "Frameworks", "Files",
        "Source files", "Test files", "Lines", "Code lines", "Bytes", "Git repo", "Last activity", "Critical", "High", "Medium", "Low",
        "Info", "Quality findings", "Dependencies", "Stated description", "Description source", "Discovery confidence",
    ], [10, 28, 14, 40, 9, 40, 14, 18, 22, 8, 8, 8, 10, 10, 12, 7, 19, 8, 8, 8, 8, 8, 9, 9, 60, 36, 10], cap)
    for p in ctx.projects:
        sc = p["security_counts"]
        fws = ", ".join((f if isinstance(f, str) else (f.get("name", "") if isinstance(f, dict) else str(f))) for f in (p["frameworks"] or []))
        pw.add([p["uid"], p["name"], p["kind"], p["root_path"], p["parent_uid"], p["relationship_note"], p["primary_language"],
                ", ".join(p["ecosystems"] or []), fws, p["file_count"], p["source_file_count"], p["test_file_count"], p["total_lines"],
                p["code_lines"], p["total_bytes"], p["is_git_repo"], p["last_activity"], sc.get("critical", 0), sc.get("high", 0),
                sc.get("medium", 0), sc.get("low", 0), sc.get("info", 0), p["quality_total"], p["dependencies"]["total"],
                p["stated_description"], p["description_source"], p["confidence"]])
    pw.close()

    # ---- Languages
    lw = SheetWriter(wb, sheet_title("Languages", used), ["Scope", "Project name", "Language", "Files", "Lines", "Code lines", "Bytes"],
                     [10, 30, 22, 9, 12, 12, 14], cap)
    for lang in ctx.languages:
        lw.add(["PORTFOLIO", "(all projects)", lang["language"], lang["files"], lang["lines"], lang["code_lines"], lang["bytes"]])
    for p in ctx.projects:
        for lang in p["languages"]:
            lw.add([p["uid"], p["name"], lang["language"], lang["files"], lang["lines"], lang["code_lines"], lang["bytes"]])
    lw.close()

    # ---- Dependencies
    dw = SheetWriter(wb, sheet_title("Dependencies", used), [
        "Project ID", "Ecosystem", "Name", "Version spec", "Resolved version", "Direct", "Dev", "Scope", "Pinned", "License",
        "License source", "PURL", "Manifest", "Line", "Source", "Parent",
    ], [10, 10, 32, 16, 14, 7, 6, 10, 7, 16, 18, 40, 40, 6, 10, 20], cap)
    for d in iter_model(session, Dependency, run_id):
        dw.add([puid.get(d.project_id, ""), d.ecosystem, d.name, d.version_spec, d.resolved_version, d.is_direct, d.is_dev, d.scope,
                d.is_pinned, d.license, d.license_source, d.purl, d.manifest_path, d.line, d.source, d.parent])
    dw.close()

    # ---- Security Findings
    sw = SheetWriter(wb, sheet_title("Security Findings", used), [
        "Finding ID", "Project ID", "File path", "Line", "Evidence reference", "Rule ID", "Category", "Class", "Severity", "Confidence",
        "Verification status", "Title", "Description", "Evidence (masked)", "Suggested remediation", "Scanner", "CWE",
    ], [11, 9, 50, 6, 50, 26, 18, 14, 9, 10, 22, 40, 50, 50, 50, 14, 10], cap)
    for f in iter_model(session, SecurityFinding, run_id):
        sw.add([f.uid or f"SEC-{f.id:06d}", puid.get(f.project_id, ""), f.path, f.line, f"{f.path}:{f.line}" if f.path and f.line else f.path,
                f.rule_id, f.category, f.finding_class, f.severity, f.confidence, Verification.LABELS.get(f.verification_status, f.verification_status),
                f.title, clean(f.description, 2000), safe_evidence(f.evidence, 1000), clean(f.remediation, 2000), f.scanner, f.cwe])
    sw.close()

    # ---- Quality Findings
    qw = SheetWriter(wb, sheet_title("Quality Findings", used), [
        "Finding ID", "Project ID", "File path", "Line", "Rule ID", "Category", "Severity", "Message", "Symbol", "Metric", "Value",
        "Threshold", "Basis", "Tool",
    ], [11, 9, 50, 6, 24, 16, 9, 60, 28, 16, 8, 9, 10, 10], cap)
    for q in iter_model(session, QualityFinding, run_id):
        qw.add([q.uid or f"QLT-{q.id:06d}", puid.get(q.project_id, ""), q.path, q.line, q.rule_id, q.category, q.severity, q.message,
                q.symbol, q.metric_name, q.metric_value, q.threshold, q.basis, q.tool])
    qw.close()

    # ---- Duplicate Files (one row per member of each identical-content group)
    xw = SheetWriter(wb, sheet_title("Duplicate Files", used), ["Group", "SHA-256", "Copies", "Size (bytes)", "Project ID", "Path"],
                     [8, 66, 8, 12, 10, 80], cap)
    from sqlalchemy import func

    usable = [ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE]
    groups = session.execute(
        select(FileRecord.sha256, func.count(FileRecord.id), func.max(FileRecord.size_bytes))
        .where(FileRecord.run_id == run_id, FileRecord.sha256.is_not(None), FileRecord.size_bytes > 0, FileRecord.extraction_status.in_(usable))
        .group_by(FileRecord.sha256)
        .having(func.count(FileRecord.id) > 1)
        .order_by((func.count(FileRecord.id) * func.max(FileRecord.size_bytes)).desc())
        .limit(cap)
    ).all()
    # Fetch the members of every duplicate group in one query (grouped in Python) instead of one query
    # per group - an archive with many identical small files produced thousands of queries here.
    meta = {sha: (gi, n, size) for gi, (sha, n, size) in enumerate(groups, 1)}
    members: dict[str, list[tuple[Any, str]]] = {}
    if meta:
        dup_shas = (
            select(FileRecord.sha256)
            .where(FileRecord.run_id == run_id, FileRecord.sha256.is_not(None), FileRecord.size_bytes > 0, FileRecord.extraction_status.in_(usable))
            .group_by(FileRecord.sha256).having(func.count(FileRecord.id) > 1)
        )
        for rel, pid, sha in session.execute(
            select(FileRecord.rel_path, FileRecord.project_id, FileRecord.sha256)
            .where(FileRecord.run_id == run_id, FileRecord.sha256.in_(dup_shas))
            .order_by(FileRecord.sha256, FileRecord.rel_path)
        ):
            if sha in meta:
                members.setdefault(sha, []).append((pid, rel))
    for sha, (gi, n, size) in meta.items():
        if xw.cap is not None and xw.rows >= xw.cap:
            xw.truncated += n
            continue
        for pid, rel in members.get(sha, []):
            xw.add([gi, sha, n, size, puid.get(pid, ""), rel])
    xw.close()

    # ---- Similar Projects
    simw = SheetWriter(wb, sheet_title("Similar Projects", used), [
        "Project A", "Name A", "Project B", "Name B", "Combined", "Content Jaccard", "Containment A in B", "Containment B in A",
        "Structure Jaccard", "Dependency Jaccard", "Similar file ratio", "Name similarity", "Classification", "Confidence", "Evidence",
    ], [10, 24, 10, 24, 9, 9, 9, 9, 9, 9, 9, 9, 24, 10, 60], cap)
    from cia.database.models import ProjectSimilarity

    for s in iter_model(session, ProjectSimilarity, run_id):
        simw.add([puid.get(s.project_a_id, s.project_a_id), (ctx.project(s.project_a_id) or {}).get("name", ""),
                  puid.get(s.project_b_id, s.project_b_id), (ctx.project(s.project_b_id) or {}).get("name", ""),
                  s.combined, s.content_jaccard, s.containment_a_in_b, s.containment_b_in_a, s.structure_jaccard, s.dependency_jaccard,
                  s.similar_file_ratio, s.name_similarity, s.classification, s.confidence, clean(s.evidence_json, 3000)])
    simw.close()

    # ---- Duplicate candidates (shared components, similar files, repeated schemas/APIs)
    from cia.database.models import DuplicateCandidate

    cw = SheetWriter(wb, sheet_title("Duplicate Candidates", used), [
        "Kind", "Left", "Right", "Left project", "Right project", "Members", "Size (bytes)", "Similarity", "Method", "Classification",
        "Confidence", "Evidence",
    ], [18, 50, 50, 10, 10, 8, 12, 9, 16, 22, 10, 60], cap)
    for c in iter_model(session, DuplicateCandidate, run_id):
        cw.add([c.kind, c.left_ref, c.right_ref, puid.get(c.left_project_id, ""), puid.get(c.right_project_id, ""), c.member_count,
                c.size_bytes, c.similarity, c.method, c.classification, c.confidence, clean(c.evidence_json, 3000)])
    cw.close()

    # ---- Architecture Components
    aw = SheetWriter(wb, sheet_title("Architecture Components", used), [
        "Project ID", "Kind", "Name", "Detail", "File path", "Line", "Evidence reference", "Language", "Method", "Confidence",
    ], [10, 16, 40, 40, 50, 6, 50, 12, 9, 10], cap)
    # Preload every file path once (one query) instead of a lookup per component (N+1 over ~tens of
    # thousands of files was the dominant cost of this sheet at scale).
    paths: dict[int, str] = dict(
        session.execute(select(FileRecord.id, FileRecord.rel_path).where(FileRecord.run_id == run_id, FileRecord.rel_path.is_not(None))).all()
    )
    for comp in iter_model(session, Component, run_id):
        p = (paths.get(comp.file_id) or "") if comp.file_id else ""
        aw.add([puid.get(comp.project_id, ""), comp.kind, comp.name, comp.detail, p, comp.line, f"{p}:{comp.line}" if p and comp.line else p,
                comp.language, comp.method, comp.confidence])
    aw.close()

    # ---- Excluded Files
    exw = SheetWriter(wb, sheet_title("Excluded Files", used), [
        "File ID", "Project ID", "Relative path", "Analysis status", "Exclusion reason", "Extraction status", "Extraction reason", "Size (bytes)", "Type",
    ], [11, 9, 70, 14, 60, 14, 50, 12, 12], cap)
    for f in iter_files(session, run_id, [or_(FileRecord.analysis_status.in_([AnalysisStatus.EXCLUDED, AnalysisStatus.METADATA_ONLY]),
                                              FileRecord.extraction_status.in_([ExtractionStatus.BLOCKED, ExtractionStatus.ENCRYPTED, ExtractionStatus.DUPLICATE_PATH]))]):
        exw.add([f"F{f.id:07d}", puid.get(f.project_id, "") if f.project_id else "", f.rel_path, AnalysisStatus.LABELS.get(f.analysis_status, f.analysis_status),
                 f.exclusion_reason, f.extraction_status, f.extraction_reason, f.size_bytes, f.file_type])
    exw.close()

    # ---- Failed Analysis (failed + partial files, then run errors)
    fw = SheetWriter(wb, sheet_title("Failed Analysis", used), [
        "Record", "Project ID", "Relative path", "Status", "Reason / error", "Analyzer", "Method", "Phase",
    ], [11, 9, 70, 14, 80, 22, 9, 14], cap)
    for f in iter_files(session, run_id, [or_(FileRecord.analysis_status.in_([AnalysisStatus.FAILED, AnalysisStatus.PARTIAL, AnalysisStatus.PENDING]),
                                              FileRecord.extraction_status == ExtractionStatus.FAILED)]):
        fw.add([f"F{f.id:07d}", puid.get(f.project_id, "") if f.project_id else "", f.rel_path, AnalysisStatus.LABELS.get(f.analysis_status, f.analysis_status),
                f.error or f.exclusion_reason or f.extraction_reason, f.analyzer, f.analysis_method, ""])
    for e in iter_model(session, RunEvent, run_id, [RunEvent.level == "error"]):
        fw.add([f"EVENT-{e.id}", "", e.path, "run error", e.message, "", "", e.phase])
    fw.close()

    # ---- Insights & Recommendations
    iw = SheetWriter(wb, sheet_title("Insights", used), ["Project ID", "Category", "Basis", "Confidence", "Statement", "Evidence", "Source"],
                     [10, 18, 22, 10, 80, 50, 14], cap)
    for i in ctx.insights:
        iw.add([i["project_uid"] or "PORTFOLIO", i["category"], basis_label(i["basis"]), i["confidence"], i["statement"], _evstr(i["evidence"]), i["source"]])
    iw.close()
    rw = SheetWriter(wb, sheet_title("Recommendations", used), ["Priority", "Project ID", "Category", "Title", "Rationale", "Evidence", "Effort", "Basis"],
                     [8, 10, 16, 50, 80, 50, 8, 16], cap)
    for r in ctx.recommendations:
        rw.add([r["priority"], r["project_uid"] or "PORTFOLIO", r["category"], r["title"], r["rationale"], _evstr(r["evidence"]), r["effort"],
                basis_label(Basis.RECOMMENDATION)])
    rw.close()

    # ---- Coverage Statistics
    cw2 = SheetWriter(wb, sheet_title("Coverage Statistics", used), ["Metric", "Value", "Notes"], [46, 22, 80])
    cw2.add_all([
        ["Coverage status", ctx.banner, ""],
        ["Files discovered", cov["files_discovered"], "File entries in the archive(s) incl. nested archives, or files walked"],
        ["Files inventoried", cov["files_inventoried"], ""],
        ["Inventory coverage (%)", cov["inventory_coverage_pct"], "Inventoried / discovered"],
        ["Total extracted files", cov["total_extracted_files"], ""],
        ["Eligible files", cov["eligible_files"], "Selected for content analysis by policy"],
        ["Fully analysed", cov["fully_analyzed"], ""],
        ["Partially analysed", cov["partially_analyzed"], ""],
        ["Metadata only", cov["metadata_only"], "Binary / no content analyzer"],
        ["Excluded by policy", cov["excluded"], "Vendor/build dirs, generated files, size limits, blocked entries"],
        ["Failed", cov["failed"], ""],
        ["Pending", cov["pending"], ""],
        ["Content analysis coverage (%)", cov["content_analysis_coverage_pct"], "Fully analysed / eligible"],
        ["Content analysis coverage incl. partial (%)", cov["content_analysis_coverage_incl_partial_pct"], "(Fully + partially analysed) / eligible"],
        *[[f"Extraction: {k}", v, ""] for k, v in cov["extraction"].items()],
        ["Project discovery coverage", cov["project_discovery_coverage"].get("coverage") if cov["project_discovery_coverage"].get("measurable") else "not measurable",
         cov["project_discovery_coverage"].get("note", "")],
        *[[f"Condition: {x['condition']}", "satisfied" if x["satisfied"] else "NOT satisfied", x["detail"]] for x in cov.get("conditions", [])],
        *[[f"Phase: {k}", v, ""] for k, v in cov.get("phases", {}).items()],
    ])
    cw2.close()

    # ---- D365 and Android sheets
    for prefix, section in (("D365 ", ctx.d365), ("Android ", ctx.android)):
        for tbl in (section or {}).get("tables", []):
            cols = [str(c) for c in tbl.get("columns", [])] or ["Value"]
            dws = SheetWriter(wb, sheet_title(prefix + str(tbl.get("title", "table")), used), cols, [24] * len(cols), cap)
            for r in tbl.get("rows") or []:
                dws.add(list(r)[: len(cols)])
            dws.close()
            if tbl.get("note"):
                dws.ws.append([_val(tbl["note"])])

    # Order: Executive Summary first, then the spec order.
    order = ["executive summary", "projects", "files", "languages", "dependencies", "security findings", "quality findings", "duplicate files",
             "similar projects", "duplicate candidates", "architecture components", "excluded files", "failed analysis", "insights",
             "recommendations", "coverage statistics"]
    rank = {n: i for i, n in enumerate(order)}
    wb._sheets.sort(key=lambda w: rank.get(w.title.lower(), len(order)))
    wb.save(str(path))
    return path, csv_path


def _evstr(evidence: list[Any] | None) -> str:
    out = []
    for e in (evidence or [])[:5]:
        if isinstance(e, dict):
            p, ln = e.get("path"), e.get("line")
            out.append(f"{p}:{ln}" if p and ln else str(p or e.get("note") or ""))
        else:
            out.append(str(e))
    return "; ".join(x for x in out if x)
