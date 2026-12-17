"""Comprehensive Technical Report (DOCX, python-docx).

Per project, 16 sections (spec 17B). Every statement carries its basis (Observed fact / Static analysis
result / AI interpretation / Hypothesis / Recommendation) and, where available, its evidence ``path:line``.
Project purpose is only ever quoted from README files or manifests; otherwise the report states that the
evidence is insufficient.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from sqlalchemy.orm import Session

from cia import APP_NAME
from cia.core.constants import Basis, Severity, Verification
from cia.reporting import context as C
from cia.reporting.common import basis_label, clean, fmt_bytes, fmt_dt, fmt_int, fmt_pct, ref, safe_evidence, severity_label
from cia.reporting.context import ReportContext

PROJECT_SECTIONS = [
    "1. Project identity",
    "2. Purpose and functional understanding",
    "3. Architecture",
    "4. Technology stack",
    "5. Module structure",
    "6. Main components",
    "7. APIs and integrations",
    "8. Database design",
    "9. Dependencies",
    "10. Security assessment",
    "11. Code quality",
    "12. Test coverage evidence",
    "13. Maintainability",
    "14. Technical debt",
    "15. Operational and deployment observations",
    "16. Findings and recommendations",
]
INTEGRATION_KINDS = ["endpoint", "integration", "queue", "cache", "auth", "background_job"]
DB_KINDS = ["db_table", "db_relation", "db_access"]
OPS_KINDS = ["docker_service", "container_image", "ci_pipeline", "iac_resource", "entry_point"]
MAIN_KINDS = ["entry_point", "endpoint", "integration", "db_access", "queue", "cache", "auth", "background_job", "ui_view"]


class _Doc:
    def __init__(self, ctx: ReportContext, session: Session) -> None:
        self.ctx = ctx
        self.s = session
        self.doc = Document()
        st = self.doc.styles["Normal"]
        st.font.name = "Calibri"
        st.font.size = Pt(10)
        self.by_id = {p["id"]: p for p in ctx.projects}

    # --------------------------------------------------------------- primitives
    def h(self, text: str, level: int = 1) -> None:
        self.doc.add_heading(clean(text, 250), level=level)

    def para(self, text: str, italic: bool = False, size: float | None = None, bold: bool = False) -> None:
        p = self.doc.add_paragraph()
        r = p.add_run(clean(text))
        r.italic = italic
        r.bold = bold
        if size:
            r.font.size = Pt(size)

    def stmt(self, basis: str, text: str, evidence: str | None = None, confidence: str | None = None) -> None:
        """A statement prefixed with its basis label."""
        p = self.doc.add_paragraph()
        lab = p.add_run(f"[{basis_label(basis)}{', confidence ' + confidence if confidence else ''}] ")
        lab.bold = True
        lab.font.size = Pt(8.5)
        lab.font.color.rgb = RGBColor(0x1F, 0x3A, 0x5F)
        p.add_run(clean(text, 4000))
        if evidence:
            e = p.add_run(f"  (evidence: {clean(evidence, 600)})")
            e.italic = True
            e.font.size = Pt(8.5)

    def bullet(self, text: str) -> None:
        self.doc.add_paragraph(clean(text, 2000), style="List Bullet")

    def code(self, text: str) -> None:
        p = self.doc.add_paragraph()
        r = p.add_run(clean(text, 20000))
        r.font.name = "Consolas"
        r._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
        r.font.size = Pt(7.5)
        pPr = p._p.get_or_add_pPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), "F2F2F2")
        pPr.append(shd)

    def table(self, header: list[str], rows: list[list[Any]], note: str | None = None) -> None:
        if not rows:
            return
        ncol = len(header)
        # Allocate every row up front and address cells through the flat ``_cells`` list, computed once,
        # rather than a per-row ``add_row()`` + ``.cells`` that rebuilt python-docx wrappers each row.
        t = self.doc.add_table(rows=len(rows) + 1, cols=ncol)
        t.style = "Table Grid"
        cells = t._cells
        for i, htext in enumerate(header):
            run = cells[i].paragraphs[0].add_run(clean(htext))
            run.bold = True
            run.font.size = Pt(8)
        for ri, r in enumerate(rows):
            off = (ri + 1) * ncol
            for ci in range(ncol):
                v = r[ci] if ci < len(r) else ""
                run = cells[off + ci].paragraphs[0].add_run(clean(v if v is not None else "", 1500))
                run.font.size = Pt(8)
        if note:
            self.para(note, italic=True, size=8)

    def kv(self, pairs: list[tuple[str, Any]]) -> None:
        self.table(["Item", "Value"], [[k, v] for k, v in pairs])

    # --------------------------------------------------------------- document
    def build(self) -> Document:
        c = self.ctx
        idn = c.identity
        title = self.doc.add_heading(f"{APP_NAME} - Comprehensive Technical Report", 0)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p = self.doc.add_paragraph()
        r = p.add_run(c.banner)
        r.bold = True
        r.font.size = Pt(14)
        r.font.color.rgb = RGBColor(0x1E, 0x7B, 0x34) if c.complete else RGBColor(0xB4, 0x23, 0x18)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        self.kv([
            ("Analysis ID", idn["analysis_id"]),
            ("Archive filename", idn.get("archive_filename") or "-"),
            ("Archive SHA-256", idn.get("archive_sha256") or "-"),
            ("Archive size", fmt_bytes(idn.get("archive_size_bytes")) if idn.get("archive_size_bytes") else "-"),
            ("Analysis started / finished", f"{fmt_dt(idn.get('started_at'))} / {fmt_dt(idn.get('finished_at'))}"),
            ("Run status", idn.get("status")),
            ("Report generated", fmt_dt(c.generated_at)),
            ("CIA version", idn.get("cia_version")),
            ("Tool versions", ", ".join(f"{k} {v}" for k, v in sorted(c.tool_versions.items())) or "-"),
        ])
        self.para(
            "How to read this report: every statement is prefixed with its basis - Observed fact (directly seen in files), "
            "Static analysis result (parser or pattern analyser output), AI interpretation, Hypothesis (inferred, needs confirmation) "
            "or Recommendation. Evidence references use the form path:line relative to the extraction root.",
            italic=True,
            size=8.5,
        )
        self.coverage_section()
        self.portfolio_overview()
        for proj in c.projects:
            self.project(proj)
        self.cross_project()
        if c.d365:
            self.section(c.d365, "the D365 deliverables and the XLSX workbook")
        if c.android:
            self.section(c.android, "the XLSX workbook and the JSON export")
        self.appendices()
        return self.doc

    def coverage_section(self) -> None:
        cov = self.ctx.coverage
        self.h("Analysis coverage and trustworthiness", 1)
        ex = cov["extraction"]
        self.table(["Metric", "Value"], [
            ["Files discovered", fmt_int(cov["files_discovered"])],
            ["Files inventoried", fmt_int(cov["files_inventoried"])],
            ["Inventory coverage", fmt_pct(cov["inventory_coverage_pct"])],
            ["Total extracted files", fmt_int(cov["total_extracted_files"])],
            ["Eligible files", fmt_int(cov["eligible_files"])],
            ["Fully analysed", fmt_int(cov["fully_analyzed"])],
            ["Partially analysed", fmt_int(cov["partially_analyzed"])],
            ["Metadata only", fmt_int(cov["metadata_only"])],
            ["Excluded by policy", fmt_int(cov["excluded"])],
            ["Failed", fmt_int(cov["failed"])],
            ["Pending", fmt_int(cov["pending"])],
            ["Content analysis coverage", fmt_pct(cov["content_analysis_coverage_pct"])],
            ["Content analysis coverage incl. partial", fmt_pct(cov["content_analysis_coverage_incl_partial_pct"])],
            ["Extraction blocked / encrypted / failed / duplicate paths", f"{ex['blocked']} / {ex['encrypted']} / {ex['failed']} / {ex['duplicate_path']}"],
            ["Project discovery coverage",
             fmt_pct(cov["project_discovery_coverage"].get("coverage")) if cov["project_discovery_coverage"].get("measurable")
             else cov["project_discovery_coverage"].get("note", "not measurable")],
        ])
        self.h("Completeness conditions", 2)
        self.table(["Condition", "Satisfied", "Detail"], [[x["condition"], "yes" if x["satisfied"] else "NO", x["detail"]] for x in cov.get("conditions", [])])

    def portfolio_overview(self) -> None:
        c = self.ctx
        self.h("Portfolio overview", 1)
        self.stmt(Basis.OBSERVED, f"{len(c.projects)} projects were detected; {sum(1 for p in c.projects if p['is_git_repo'])} are Git repositories.")
        self.table(["ID", "Name", "Kind", "Root", "Primary language", "Files", "Code lines", "Parent"], [
            [p["uid"], p["name"], p["kind"], p["root_path"] or "(root)", p["primary_language"] or "-", fmt_int(p["file_count"]),
             fmt_int(p["code_lines"]), p["parent_uid"] or "-"]
            for p in c.projects
        ])
        if c.languages:
            self.h("Language distribution", 2)
            self.table(["Language", "Files", "Lines", "Code lines", "Projects"],
                       [[lang["language"], fmt_int(lang["files"]), fmt_int(lang["lines"]), fmt_int(lang["code_lines"]), lang["projects"]] for lang in c.languages[:40]])

    # --------------------------------------------------------------- per project
    def project(self, p: dict[str, Any]) -> None:
        c, s = self.ctx, self.s
        self.doc.add_page_break()
        self.h(f"{p['uid']} - {p['name']}", 1)
        pid = p["id"]
        insights = [i for i in c.insights if i["project_id"] == pid]
        arch = p["architecture"] or {}

        # 1 identity
        self.h(PROJECT_SECTIONS[0], 2)
        markers = ", ".join(f"{m.get('marker')} ({m.get('path')})" for m in (p["markers"] or [])[:12] if isinstance(m, dict))
        git = p["git"] or {}
        self.kv([
            ("Project ID", p["uid"]),
            ("Name", p["name"]),
            ("Root path", p["root_path"] or "(archive root)"),
            ("Kind", p["kind"]),
            ("Parent project", p["parent_uid"] or "-"),
            ("Relationship", p["relationship_note"] or "-"),
            ("Detection markers", markers or "-"),
            ("Manifest name / version", f"{p['manifest_name'] or '-'} / {p['manifest_version'] or '-'}"),
            ("Git repository", "yes" if p["is_git_repo"] else "no"),
            ("Git branch / head", f"{git.get('branch') or '-'} / {(git.get('head_commit') or '-')[:12]}"),
            ("Git remotes (credentials masked)", ", ".join(f"{k}: {v}" for k, v in (git.get("remotes") or {}).items()) or "-"),
            ("Last recorded activity", f"{fmt_dt(p['last_activity'])} ({p['last_activity_source'] or 'no evidence'})"),
            ("Discovery confidence", p["confidence"]),
        ])
        self.para("Basis: Observed fact (markers, manifests and Git metadata read from the archive).", italic=True, size=8)

        # 2 purpose
        self.h(PROJECT_SECTIONS[1], 2)
        if p["stated_description"]:
            self.stmt(Basis.OBSERVED, f"Stated description: “{p['stated_description']}”", evidence=p["description_source"])
        else:
            self.stmt(Basis.OBSERVED, "Evidence insufficient: no README paragraph or manifest description was found, so the project's purpose is not stated. "
                      "CIA does not infer business functionality.")
        for i in insights:
            if i["category"] in ("purpose", "functionality", "business_domain"):
                self.stmt(i["basis"], i["statement"], _ev(i["evidence"]), i["confidence"])

        # 3 architecture
        self.h(PROJECT_SECTIONS[2], 2)
        arch_items = [(k, v) for k, v in arch.items() if k not in ("diagrams",) and not isinstance(v, (dict, list))]
        if arch_items:
            self.kv([(k.replace("_", " "), v) for k, v in arch_items[:20]])
        for i in insights:
            if i["category"].startswith(("architecture", "layer", "pattern", "style", "auth", "messaging", "caching", "background", "api", "database_arch")):
                self.stmt(i["basis"], i["statement"], _ev(i["evidence"]), i["confidence"])
        diagrams = arch.get("diagrams") or {}
        for name, dgm in diagrams.items():
            if not isinstance(dgm, dict) or not dgm.get("mermaid"):
                continue
            self.para(f"Diagram: {name.replace('_', ' ')} (Mermaid source)", bold=True, size=9)
            if dgm.get("legend"):
                self.para(dgm["legend"], italic=True, size=8)
            self.code(dgm["mermaid"])
        if not (arch_items or diagrams or any(i["category"].startswith("architecture") for i in insights)):
            self.stmt(Basis.OBSERVED, "Evidence insufficient: no architecture analysis results were recorded for this project.")

        # 4 technology stack
        self.h(PROJECT_SECTIONS[3], 2)
        self.table(["Language", "Files", "Lines", "Code lines"],
                   [[lang["language"], fmt_int(lang["files"]), fmt_int(lang["lines"]), fmt_int(lang["code_lines"])] for lang in p["languages"][:25]])
        eco = ", ".join(p["ecosystems"] or []) or "-"
        fws = ", ".join((f if isinstance(f, str) else (f.get("name", "") if isinstance(f, dict) else str(f))) for f in (p["frameworks"] or [])) or "none detected"
        self.stmt(Basis.OBSERVED, f"Build ecosystems: {eco}. Primary language: {p['primary_language'] or '-'}.")
        self.stmt(Basis.STATIC, f"Frameworks detected: {fws}.")

        # 5 module structure
        self.h(PROJECT_SECTIONS[4], 2)
        mods = C.project_symbols_summary(s, c.run_id, pid)
        if mods:
            kinds = sorted({k for m in mods for k in m if k not in ("module", "total")})
            self.table(["Top-level module/folder", *kinds, "Total symbols"], [[m["module"], *[m.get(k, 0) for k in kinds], m["total"]] for m in mods])
        syms = p["symbols"]
        if syms:
            self.stmt(Basis.STATIC, "Symbols extracted: " + ", ".join(f"{k}: {v}" for k, v in sorted(syms.items())) + ".")
        else:
            self.stmt(Basis.STATIC, "No code symbols were extracted for this project (no analysed source files or analysis pending).")

        # 6 main components
        self.h(PROJECT_SECTIONS[5], 2)
        comps = C.project_components(s, c.run_id, pid, MAIN_KINDS, 40)
        if comps:
            self.table(["Kind", "Name", "Detail", "Evidence", "Method"],
                       [[x["kind"], x["name"], x["detail"] or "", ref(x["path"], x["line"]), x["method"] or ""] for x in comps])
        else:
            self.stmt(Basis.STATIC, "No architecture components were recorded.")

        # 7 APIs and integrations
        self.h(PROJECT_SECTIONS[6], 2)
        api = C.project_components(s, c.run_id, pid, INTEGRATION_KINDS, 60)
        if api:
            self.table(["Kind", "Name", "Detail", "Evidence", "Confidence"],
                       [[x["kind"], x["name"], x["detail"] or "", ref(x["path"], x["line"]), x["confidence"]] for x in api])
            total_api = sum(p["components"].get(k, 0) for k in INTEGRATION_KINDS)
            if total_api > len(api):
                self.para(f"Showing {len(api)} of {total_api}; all components are in the XLSX workbook.", italic=True, size=8)
        else:
            self.stmt(Basis.STATIC, "No API endpoints or external integrations were detected.")

        # 8 database
        self.h(PROJECT_SECTIONS[7], 2)
        dbc = C.project_components(s, c.run_id, pid, DB_KINDS, 60)
        if dbc:
            self.table(["Kind", "Name", "Detail", "Evidence"], [[x["kind"], x["name"], x["detail"] or "", ref(x["path"], x["line"])] for x in dbc])
        else:
            self.stmt(Basis.STATIC, "Evidence insufficient: no database schema or database access was detected.")

        # 9 dependencies
        self.h(PROJECT_SECTIONS[8], 2)
        d = p["dependencies"]
        self.stmt(Basis.OBSERVED, f"{d['total']} dependencies recorded ({d['direct']} direct, {d['dev']} development, {d['unpinned']} not pinned).")
        deps = C.project_dependencies(s, c.run_id, pid, 50)
        if deps:
            self.table(["Ecosystem", "Name", "Version spec", "Resolved", "Direct", "Pinned", "License", "Manifest"], [
                [x["ecosystem"], x["name"], x["version_spec"] or "", x["resolved_version"] or "", "yes" if x["is_direct"] else "no",
                 "yes" if x["is_pinned"] else "no", x["license"] or "", ref(x["manifest_path"], x["line"])]
                for x in deps
            ], note=(f"Showing {len(deps)} of {d['total']}." if d["total"] > len(deps) else None))

        # 10 security
        self.h(PROJECT_SECTIONS[9], 2)
        sc = p["security_counts"]
        self.stmt(Basis.STATIC, f"{p['security_total']} security findings: " + ", ".join(f"{Severity.LABELS[k]} {sc.get(k, 0)}" for k in Severity.ORDER) + ".")
        if p["risk"]:
            ri = {k: v for k, v in p["risk"].items() if not isinstance(v, (dict, list))}
            if ri:
                self.stmt(Basis.STATIC, "Risk indicators (heuristic): " + ", ".join(f"{k}={v}" for k, v in list(ri.items())[:10]) + ".")
        fins = C.project_security(s, c.run_id, pid, c.caps["docx_findings_per_project"], self.by_id)
        if fins:
            self.table(["ID", "Severity", "Certainty", "Title", "Evidence", "Masked snippet", "Remediation"], [
                [f["uid"], severity_label(f["severity"]), Verification.LABELS.get(f["verification_status"], f["verification_status"]),
                 f["title"], ref(f["path"], f["line"]), safe_evidence(f["evidence"], 200), clean(f["remediation"], 300)]
                for f in fins
            ], note=(f"Showing {len(fins)} of {p['security_total']}; all findings are in the XLSX workbook." if p["security_total"] > len(fins) else None))
        self.para("No findings does not mean the project is secure; CIA does not test exploitability.", italic=True, size=8)

        # 11 code quality
        self.h(PROJECT_SECTIONS[10], 2)
        if p["quality_counts"]:
            self.stmt(Basis.STATIC, "Quality findings by category: " + ", ".join(f"{k} {v}" for k, v in sorted(p["quality_counts"].items())) + ".")
        q = C.project_quality(s, c.run_id, pid, 30, self.by_id)
        if q:
            self.table(["ID", "Rule", "Severity", "Message", "Evidence", "Basis", "Tool"],
                       [[x["uid"], x["rule_id"], x["severity"], x["message"], ref(x["path"], x["line"]), x["basis"], x["tool"]] for x in q])
        qj = p["quality"] or {}
        flat = {k: v for k, v in qj.items() if not isinstance(v, (dict, list))}
        if flat:
            self.stmt(Basis.STATIC, "Quality indicators (heuristic where labelled): " + ", ".join(f"{k}={v}" for k, v in list(flat.items())[:15]) + ".")
        if not (p["quality_counts"] or flat):
            self.stmt(Basis.STATIC, "No quality results were recorded for this project.")

        # 12 tests
        self.h(PROJECT_SECTIONS[11], 2)
        tests = C.project_components(s, c.run_id, pid, ["test"], 15)
        self.stmt(Basis.OBSERVED, f"{p['test_file_count']} files are classified as tests by path/name conventions.")
        if tests:
            self.table(["Test component", "Detail", "Evidence"], [[x["name"], x["detail"] or "", ref(x["path"], x["line"])] for x in tests])
        tq = (p["quality"] or {}).get("tests")
        if isinstance(tq, dict) and tq:
            self.stmt(Basis.STATIC, "Test evidence: " + ", ".join(f"{k}={v}" for k, v in tq.items() if not isinstance(v, (dict, list))) + ".")
        self.para("Test coverage percentages are not measured: CIA does not execute test suites.", italic=True, size=8)

        # 13 maintainability
        self.h(PROJECT_SECTIONS[12], 2)
        cx = p["complexity"]
        if cx:
            self.stmt(Basis.STATIC, f"Cyclomatic complexity over {cx.get('measured_symbols')} measured functions/methods: average {cx.get('avg_complexity')}, "
                      f"maximum {cx.get('max_complexity')} (parser-exact for Python; keyword estimates for other languages).")
            longs = C.project_long_symbols(s, c.run_id, pid, 10)
            if longs:
                self.table(["Function / method", "Complexity", "Lines", "Nesting", "Evidence", "Method"],
                           [[x["name"], x["complexity"], x["length"], x["nesting"], ref(x["path"], x["line"]), x["complexity_method"] or x["method"] or ""] for x in longs])
        mi = (p["quality"] or {}).get("maintainability_index_avg") or (p["quality"] or {}).get("maintainability_index")
        if mi is not None:
            self.stmt(Basis.STATIC, f"Average maintainability index (radon, Python files): {mi}.")
        if not cx and mi is None:
            self.stmt(Basis.STATIC, "No maintainability measurements were recorded.")

        # 14 technical debt
        self.h(PROJECT_SECTIONS[13], 2)
        debt_cats = {k: v for k, v in p["quality_counts"].items() if k in ("dead_code", "duplication", "complexity", "size", "nesting", "dependencies", "documentation", "maintainability")}
        if debt_cats:
            self.stmt(Basis.STATIC, "Technical-debt indicators: " + ", ".join(f"{k} {v}" for k, v in sorted(debt_cats.items())) + ".")
        for i in insights:
            if i["category"] in ("technical_debt", "maintenance", "abandonment", "activity"):
                self.stmt(i["basis"], i["statement"], _ev(i["evidence"]), i["confidence"])
        if not debt_cats and not any(i["category"] in ("technical_debt", "maintenance", "abandonment", "activity") for i in insights):
            self.stmt(Basis.STATIC, "No technical-debt indicators were recorded.")

        # 15 operations
        self.h(PROJECT_SECTIONS[14], 2)
        ops = C.project_components(s, c.run_id, pid, OPS_KINDS, 40)
        if ops:
            self.table(["Kind", "Name", "Detail", "Evidence"], [[x["kind"], x["name"], x["detail"] or "", ref(x["path"], x["line"])] for x in ops])
        for i in insights:
            if i["category"] in ("deployment", "operations", "infrastructure"):
                self.stmt(i["basis"], i["statement"], _ev(i["evidence"]), i["confidence"])
        if not ops:
            self.stmt(Basis.STATIC, "No deployment artefacts (Dockerfiles, compose files, CI pipelines, IaC) were detected.")

        # 16 recommendations
        self.h(PROJECT_SECTIONS[15], 2)
        recs = [r for r in c.recommendations if r["project_id"] == pid]
        if recs:
            for r in recs[:25]:
                self.stmt(Basis.RECOMMENDATION, f"P{r['priority']} [{r['category']}] {r['title']} - {r['rationale']}", _ev(r["evidence"]))
        else:
            self.stmt(Basis.RECOMMENDATION, "No project-specific recommendations were generated.")
        other = [i for i in insights if i["category"] not in ("purpose", "functionality", "business_domain", "technical_debt", "maintenance",
                                                               "abandonment", "activity", "deployment", "operations", "infrastructure")
                 and not i["category"].startswith(("architecture", "layer", "pattern", "style", "auth", "messaging", "caching", "background", "api", "database_arch"))]
        for i in other[:20]:
            self.stmt(i["basis"], f"[{i['category']}] {i['statement']}", _ev(i["evidence"]), i["confidence"])

    # --------------------------------------------------------------- portfolio
    def cross_project(self) -> None:
        c = self.ctx
        dup = c.duplicates
        self.doc.add_page_break()
        self.h("Portfolio-level cross-project analysis", 1)
        self.stmt(Basis.OBSERVED, f"{dup['exact_groups']} groups of byte-identical files (SHA-256), {fmt_bytes(dup['wasted_bytes'])} redundant.")
        if dup["exact"]:
            self.table(["SHA-256 (prefix)", "Copies", "Size", "Projects", "Paths (up to 5)"],
                       [[g["sha256"][:16], g["count"], fmt_bytes(g["size_bytes"]), g["projects"], "; ".join(x["path"] for x in g["paths"][:5])] for g in dup["exact"][:40]])
        self.h("Project similarity", 2)
        if dup["similar_projects"]:
            self.table(["Project A", "Project B", "Combined", "Content", "Structure", "Dependencies", "Classification", "Confidence"], [
                [f"{x['a_uid']} {x['a_name']}", f"{x['b_uid']} {x['b_name']}", f"{(x['combined'] or 0):.2f}", f"{(x['content_jaccard'] or 0):.2f}",
                 f"{(x['structure_jaccard'] or 0):.2f}", f"{(x['dependency_jaccard'] or 0):.2f}", x["classification"] or "-", x["confidence"]]
                for x in dup["similar_projects"][:60]
            ])
            self.para("Similarity scores are Jaccard indices over content hashes, path structure and dependency names (static analysis results). "
                      "A classification such as 'likely versions of the same product' is a hypothesis to be confirmed.", italic=True, size=8)
        else:
            self.stmt(Basis.STATIC, "No project similarity results were recorded.")
        if dup["candidates"]:
            self.h("Shared components, repeated schemas and APIs", 2)
            self.table(["Kind", "Left", "Right", "Similarity", "Method", "Classification"],
                       [[x["kind"], x["left"] or "", x["right"] or "", f"{x['similarity']:.2f}" if x["similarity"] is not None else "-", x["method"] or "", x["classification"] or ""]
                        for x in dup["candidates"][:80]])
        if c.dependencies["shared"]:
            self.h("Common dependencies", 2)
            self.table(["Ecosystem", "Package", "Projects", "Distinct versions"],
                       [[x["ecosystem"], x["name"], x["projects"], x["versions"]] for x in c.dependencies["shared"][:40] if x["projects"] > 1])
        self.h("Technology portfolio map", 2)
        langs = [lang["language"] for lang in c.languages[:10]]
        if langs and c.projects:
            rows = []
            for p in c.projects[:150]:
                have = {lang["language"] for lang in p["languages"]}
                rows.append([f"{p['uid']} {p['name']}", *["x" if lang in have else "" for lang in langs]])
            self.table(["Project", *langs], rows)
        port = [i for i in c.insights if not i["project_id"]]
        if port:
            self.h("Portfolio observations", 2)
            for i in port[:40]:
                self.stmt(i["basis"], f"[{i['category']}] {i['statement']}", _ev(i["evidence"]), i["confidence"])
        prec = [r for r in c.recommendations if not r["project_id"]]
        if prec:
            self.h("Portfolio recommendations", 2)
            for r in prec[:30]:
                self.stmt(Basis.RECOMMENDATION, f"P{r['priority']} [{r['category']}] {r['title']} - {r['rationale']}", _ev(r["evidence"]))

    def section(self, d: dict[str, Any], full_list_in: str) -> None:
        """A report section (title, summary, KPIs, tables, limitations): D365 F&O, Android packages."""
        self.doc.add_page_break()
        self.h(d.get("title", ""), 1)
        for s in d.get("summary", []):
            self.para(str(s))
        if d.get("kpis"):
            self.kv([(k.get("label", ""), k.get("value", "")) for k in d["kpis"]])
        for tbl in d.get("tables", []):
            self.h(str(tbl.get("title", "")), 2)
            cols = [str(x) for x in tbl.get("columns", [])]
            rows = tbl.get("rows") or []
            cap = 200
            note = tbl.get("note")
            if len(rows) > cap:
                note = (note + " " if note else "") + f"Showing {cap} of {len(rows)} rows; the full list is in {full_list_in}."
            if cols and rows:
                self.table(cols, [list(r) for r in rows[:cap]], note=note)
            elif note:
                self.para(note, italic=True, size=8)
            else:
                self.para("No rows.", italic=True, size=8)
        for lim in d.get("limitations", []):
            self.bullet(f"Limitation: {lim}")

    def appendices(self) -> None:
        c = self.ctx
        self.doc.add_page_break()
        self.h("Appendix A - Known limitations", 1)
        for lim in c.limitations:
            self.bullet(lim)
        if c.notes:
            self.h("Report notes", 2)
            for n in c.notes:
                self.bullet(n)
        self.h("Appendix B - Excluded, metadata-only and failed files", 1)
        ex = c.exclusions
        if ex["extraction"]:
            self.table(["Extraction status", "Reason", "Files"], [[x["status"], x["reason"], fmt_int(x["count"])] for x in ex["extraction"][:60]])
        if ex["analysis"]:
            self.table(["Analysis status", "Reason", "Files"], [[x["status"], x["reason"], fmt_int(x["count"])] for x in ex["analysis"][:80]])
        self.para("Every file is listed individually with its reason in the 'Excluded Files' and 'Failed Analysis' sheets of the XLSX workbook.", italic=True, size=8)
        ev = c.events
        if ev["recent"]:
            self.h("Errors and warnings recorded during the run", 2)
            self.table(["Level", "Phase", "Message", "Path"], [[e["level"], e["phase"] or "", e["message"], e["path"] or ""] for e in ev["recent"][:100]],
                       note=f"Event totals: {', '.join(f'{k}: {v}' for k, v in ev['counts'].items())}.")
        self.h("Appendix C - Tool versions", 1)
        self.table(["Tool", "Version"], [[k, v] for k, v in sorted(c.tool_versions.items())])
        if c.tool_runs:
            self.table(["Tool", "Status", "Findings", "Duration (s)", "Note"],
                       [[t["tool"], t["status"], t["findings"], f"{t['duration_seconds']:.1f}" if t["duration_seconds"] else "-", t["error"] or ""] for t in c.tool_runs[:60]])
        if c.ai:
            self.h("AI processing records", 2)
            self.table(["Project", "Provider", "Model", "Status", "Files sent", "Characters", "Redactions", "User confirmed"],
                       [[a["project_uid"], a["provider"], a["model"] or "", a["status"], a["files_sent"], a["chars_sent"], a["redactions"], "yes" if a["user_confirmed"] else "no"] for a in c.ai])
        self.h("Appendix D - Configuration", 1)
        cfg = dict(c.config or {})
        self.code(json.dumps(cfg, indent=1, default=str)[:30000])
        if c.archive:
            self.h("Appendix E - Archive validation", 1)
            a = c.archive
            self.kv([(k.replace("_", " "), v if not isinstance(v, list) else "; ".join(map(str, v[:10])) or "-") for k, v in a.items()])


def _ev(evidence: list[Any] | None) -> str | None:
    if not evidence:
        return None
    parts = []
    for e in evidence[:4]:
        if isinstance(e, dict):
            parts.append(ref(e.get("path"), e.get("line")) or e.get("note") or json.dumps(e)[:80])
        else:
            parts.append(str(e))
    return ", ".join(p for p in parts if p) or None


def write_technical_docx(ctx: ReportContext, session: Session, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = _Doc(ctx, session).build()
    core = doc.core_properties
    core.title = f"CIA Technical Report {ctx.run_id}"
    core.subject = ctx.banner
    core.author = APP_NAME
    core.keywords = ctx.run_id
    doc.save(str(path))
    return path
