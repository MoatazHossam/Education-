"""D365 F&O reporting.

* ``build_d365_section(session, run_id)`` - compact section consumed by the main CIA reports
  (PDF / DOCX / XLSX / HTML / JSON). Returns None when the run has no D365 content.
* ``generate_d365_reports(session, run_id, out_dir, settings)`` - dedicated deliverables:
  CIA_D365_Assessment_<run>.docx (12 deliverables), CIA_D365_Inventory_<run>.xlsx and CIA_D365_<run>.json.

Every output separates: Microsoft compiler diagnostics, Microsoft Best Practice diagnostics, CIA static
findings, AI observations and runtime-verification requirements.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cia.core.masking import redact_line
from cia.core.timeutil import iso, utcnow
from cia.d365 import CLASSIFICATION_LABELS, MODULE_VERSION, SOURCE_LABELS
from cia.database.models import AnalysisRun, Insight, Project, Symbol, ToolRun
from cia.database.models_d365 import D365BusinessProcess, D365Diagnostic, D365Element, D365Integration, D365Model, D365Reference

SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
EFFORT = {  # heuristic remediation effort per rule family (S/M/L)
    "MD-LBL": "S", "PKG-005": "S", "MD-EXT": "S", "XPP-BP-003": "S", "SEC-D365-004": "S", "SEC-D365-005": "S", "RPT-001": "S",
    "XPP-OVL": "L", "PKG-002": "L", "SEC-D365-003": "L", "XPP-UPG-002": "L", "PKG-004": "M",
}
SECURITY_KINDS = ("role_duty", "role_privilege", "role_subrole", "duty_privilege", "privilege_entrypoint", "privilege_data_entity", "privilege_table")
EXT_KINDS = ("coc_extension", "event_handler", "extension_of")
LIMITATIONS = [
    "X++ is analysed by a CIA tokenizer and declaration-level parser with statement pattern detection; this is not the X++ compiler "
    "and does not provide full semantic understanding (no type checking, no macro expansion, limited name resolution).",
    "Performance findings are static risk indicators or runtime-verification requirements; no runtime evidence (Trace Parser, "
    "telemetry, data volumes) was available, so no runtime performance problem is asserted.",
    "Segregation-of-duties results are name-based candidates; a complete SoD assessment requires business SoD rules and user-role "
    "assignment data, which a source archive does not contain.",
    "Overlayering is reported only with metadata evidence (customer model in a standard package, or a configured standard metadata "
    "folder containing an element of the same type and name).",
    "Elements of standard Microsoft packages are generally not in a customisation archive; references to them cannot be validated.",
    "Business processes are mapped only when an element is extended, handled, related to or accessed structurally; names in strings "
    "or comments are not evidence. Components that the organisation's process catalog names itself are listed with basis 'declared'.",
]
BASIS_LABELS = {"static_analysis": "static analysis", "declared": "declared by the organisation"}


def effort_for(rule_id: str) -> str:
    for k, v in EFFORT.items():
        if rule_id.startswith(k):
            return v
    return "M"


def custom_rules_line(summary_json: dict[str, Any]) -> str | None:
    """One sentence about the organisational rules (d365.custom_rules_file), or None when none were configured."""
    cr = summary_json.get("custom_rules") or {}
    status = cr.get("status")
    if not status or status == "not_configured":
        return None
    name = Path(cr.get("file") or "").name or "custom_rules_file"
    if status == "failed":
        first = (cr.get("errors") or ["unknown problem"])[0]
        return f"Organisation rules: {name} could not be used, so no organisational rule ran ({first})."
    found = sum(r.get("findings", 0) for r in cr.get("rules", []))
    text = (f"Organisation rules: {cr.get('rules_loaded', 0)} rule(s) from {name} (SHA-256 {(cr.get('sha256') or '')[:12]}) "
            f"produced {found} finding(s), labelled 'Organisation rule'.")
    if status == "partial":
        text += f" {len(cr.get('errors') or [])} problem(s) in the file: those rules did not run (see the D365 assessment)."
    stopped = [r["id"] for r in cr.get("rules", []) if r.get("stopped")]
    if stopped:
        text += f" Stopped before the end (findings incomplete): {', '.join(stopped)}."
    return text


def process_catalog_line(summary_json: dict[str, Any]) -> str | None:
    """One sentence about the organisation process catalog (d365.process_catalog_file), or None when none was configured."""
    pc = summary_json.get("process_catalog") or {}
    status = pc.get("status")
    if not status or status == "not_configured":
        return None
    name = Path(pc.get("file") or "").name or "process_catalog_file"
    if status == "failed":
        first = (pc.get("errors") or ["unknown problem"])[0]
        return f"Process catalog: {name} could not be used, so only the built-in process list was applied ({first})."
    procs = pc.get("processes") or []
    new = sum(1 for p in procs if p.get("origin") == "new")
    moved = sum(len(p.get("moved") or {}) for p in procs)
    text = (f"Process catalog: {name} (SHA-256 {(pc.get('sha256') or '')[:12]}) adds {new} process(es) and extends "
            f"{len(procs) - new} built-in process(es) with {sum(p.get('names', 0) for p in procs)} name(s) and "
            f"{sum(len(p.get('patterns') or []) for p in procs)} pattern(s)")
    text += f"; {moved} standard name(s) moved from their built-in process." if moved else "."
    if status == "partial":
        text += f" {len(pc.get('errors') or [])} problem(s) in the file: those entries were not used."
    return text


def bp_suppressions_line(summary_json: dict[str, Any]) -> str | None:
    """One sentence about the Best Practice suppression lists found in the code (AxIgnoreDiagnosticList), or None if there are none."""
    bp = summary_json.get("bp_suppressions") or {}
    if not bp.get("files"):
        return None
    text = (f"Best Practice suppressions: {bp.get('count', 0)} warning(s) suppressed by the developers in {bp['files']} "
            f"suppression file(s) (AxIgnoreDiagnosticList)")
    missing = bp.get("without_justification", 0)
    return text + (f"; {missing} without a justification." if missing else ".")


def support_files_line(summary_json: dict[str, Any]) -> str | None:
    """Configuration XML found in Ax* folders that is not counted as a metadata element."""
    sf = summary_json.get("support_files") or {}
    if not sf.get("count"):
        return None
    kinds = ", ".join(f"{k} ({v})" for k, v in sorted((sf.get("by_type") or {}).items()))
    return f"{sf['count']} configuration file(s) in Ax* folders are not metadata elements and are not counted as elements: {kinds}."


def _suppression_rows(c: dict[str, Any], limit: int | None = None) -> list[list[Any]]:
    rows = [[r.get("package"), r.get("model"), r.get("diagnostic_type"), r.get("rule"), r.get("severity"), r.get("path"),
             r.get("justification") or "(none)", r.get("file")] for r in (c["summary"].get("bp_suppressions") or {}).get("entries", [])]
    return rows[:limit] if limit else rows


def _process_rows(c: dict[str, Any], evidence: bool = False) -> list[list[Any]]:
    rows = []
    for p in sorted(c["processes"], key=lambda p: (p.process, p.component_name)):
        row = [p.process, p.component_name, p.component_type, p.role or "", p.confidence, BASIS_LABELS.get(p.basis, p.basis or "")]
        if evidence:
            row.append("; ".join(f"{e.get('path')}:{e.get('line')} ({e.get('reference')} {e.get('target')})"
                                 for e in json.loads(p.evidence_json or "[]")[:4]))
        rows.append(row)
    return rows


# ------------------------------------------------------------------------------- collection


def collect(session: Session, run_id: str) -> dict[str, Any] | None:
    models = session.execute(select(D365Model).where(D365Model.run_id == run_id)).scalars().all()
    elements = session.execute(select(D365Element).where(D365Element.run_id == run_id)).scalars().all()
    if not models and not elements:
        return None
    refs = session.execute(select(D365Reference).where(D365Reference.run_id == run_id)).scalars().all()
    diags = session.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars().all()
    integ = session.execute(select(D365Integration).where(D365Integration.run_id == run_id)).scalars().all()
    procs = session.execute(select(D365BusinessProcess).where(D365BusinessProcess.run_id == run_id)).scalars().all()
    insights = session.execute(select(Insight).where(Insight.run_id == run_id, Insight.source == "cia-d365")).scalars().all()
    tool = session.execute(select(ToolRun).where(ToolRun.run_id == run_id, ToolRun.tool == "d365-xppc")).scalars().first()
    run = session.get(AnalysisRun, run_id)
    projects = {p.id: p for p in session.execute(select(Project).where(Project.run_id == run_id)).scalars()}
    summary_json: dict[str, Any] = {}
    if run is not None:
        p = Path(run.workspace_path) / "outputs" / "d365_summary.json"
        if p.exists():
            try:
                summary_json = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                summary_json = {}
    xsyms = session.execute(
        select(Symbol).where(Symbol.run_id == run_id, Symbol.language == "X++", Symbol.kind == "method", Symbol.complexity.is_not(None))
        .order_by(Symbol.complexity.desc()).limit(25)
    ).scalars().all()
    diags_sorted = sorted(diags, key=lambda d: (SEV_ORDER.get(d.severity, 9), d.rule_id, d.artifact_name or ""))
    return {"run": run, "models": models, "elements": elements, "refs": refs, "diags": diags_sorted, "integrations": integ,
            "processes": procs, "insights": insights, "tool": tool, "projects": projects, "summary": summary_json, "top_methods": xsyms}


def _by(items, key) -> dict[Any, list]:
    out: dict[Any, list] = defaultdict(list)
    for it in items:
        out[key(it)].append(it)
    return out


def _count(items, key) -> dict[Any, int]:
    out: dict[Any, int] = defaultdict(int)
    for it in items:
        out[key(it)] += 1
    return dict(out)


def _diag_row(d) -> list[Any]:
    return [d.uid or "", d.severity, CLASSIFICATION_LABELS.get(d.classification, d.classification), SOURCE_LABELS.get(d.source, d.source),
            d.rule_id, d.package_name or "", d.model_name or "", d.artifact_type or "", d.artifact_name or "",
            f"{d.path or ''}{':' + str(d.line) if d.line else ''}", redact_line(d.message or "")[:300], redact_line(d.evidence or "")[:200],
            d.remediation or ""]


DIAG_COLUMNS = ["ID", "Severity", "Classification", "Source", "Rule", "Package", "Model", "Artifact type", "Artifact", "Evidence (path:line)",
                "Finding", "Evidence detail (masked)", "Remediation"]
SUPPRESSION_COLUMNS = ["Package", "Model", "Diagnostic type", "Suppressed rule", "Severity", "Path / element", "Justification (masked)", "File"]


def package_comparison(c: dict[str, Any]) -> list[list[Any]]:
    rows = []
    el_by = _by(c["elements"], lambda e: (e.package_name or "(unknown)", e.model_name or "(unknown)"))
    d_by = _by(c["diags"], lambda d: (d.package_name or "(unknown)", d.model_name or "(unknown)"))
    pid_pkg = {}
    for e in c["elements"]:
        pid_pkg.setdefault(e.project_id, (e.package_name or "(unknown)", e.model_name or "(unknown)"))
    i_by = _by(c["integrations"], lambda i: pid_pkg.get(i.project_id, ("(unknown)", "(unknown)")))
    keys = sorted(set(el_by) | {(m.package_name, m.model_name) for m in c["models"]})
    model_info = {(m.package_name, m.model_name): m for m in c["models"]}
    for k in keys:
        es = el_by.get(k, [])
        ds = d_by.get(k, [])
        m = model_info.get(k)
        rows.append([k[0], k[1], (m.publisher if m else "") or "", (m.version if m else "") or "", len(es),
                     sum(1 for e in es if e.is_extension), sum(e.code_lines or 0 for e in es), sum(e.method_count or 0 for e in es),
                     sum(1 for d in ds if d.severity in ("critical", "high")), sum(1 for d in ds if d.severity == "medium"), len(ds),
                     len(i_by.get(k, []))])
    return rows


PKG_COLUMNS = ["Package", "Model", "Publisher", "Version", "Elements", "Extensions", "X++ code lines", "Methods", "High+ findings",
               "Medium findings", "All CIA findings", "Integrations"]


# ------------------------------------------------------------------------- main-report section


def build_d365_section(session: Session, run_id: str) -> dict[str, Any] | None:
    c = collect(session, run_id)
    if c is None:
        return None
    diags = c["diags"]
    by_cls = _count(diags, lambda d: d.classification)
    by_src = _count(diags, lambda d: d.source)
    by_type = _count(c["elements"], lambda e: e.element_type)
    ms_ran = by_src.get("ms_compiler", 0) + by_src.get("ms_best_practice", 0)
    tool = c["tool"]
    summary = [
        f"The archive contains Microsoft Dynamics 365 Finance & Operations source: {len(c['elements'])} metadata elements in "
        f"{len(c['models'])} model(s) across {len({m.package_name for m in c['models']})} package(s).",
        f"CIA static analysis produced {by_src.get('cia_static', 0)} findings ({by_cls.get('confirmed_metadata_issue', 0)} confirmed metadata "
        f"issues, {by_cls.get('static_risk_indicator', 0)} static risk indicators, {by_cls.get('runtime_verification_required', 0)} items "
        f"requiring runtime verification, {by_cls.get('observation', 0)} observations).",
        (f"Microsoft compiler / Best Practice diagnostics: {ms_ran}." if ms_ran else
         "Microsoft compiler and Best Practice diagnostics are NOT included: the Microsoft tooling was "
         f"{'not found' if not tool or tool.status == 'missing' else 'not authorised to run'} (no compilation was simulated)."),
        "AI-assisted observations: none (the AI layer is separate and off by default).",
    ]
    org_line = custom_rules_line(c["summary"])
    if org_line:
        summary.insert(2, org_line)
    catalog_line = process_catalog_line(c["summary"])
    if catalog_line:
        summary.append(catalog_line)
    suppression_line = bp_suppressions_line(c["summary"])
    if suppression_line:
        summary.append(suppression_line)
    for ins in c["insights"]:
        if ins.category in ("d365_overlayering", "d365_business_processes"):
            summary.append(f"[{ins.basis}] {ins.statement}")
    kpis = [
        {"label": "D365 packages", "value": len({m.package_name for m in c["models"]})},
        {"label": "Models", "value": len(c["models"])},
        {"label": "Metadata elements", "value": len(c["elements"])},
        {"label": "X++ code lines", "value": sum(e.code_lines or 0 for e in c["elements"])},
        {"label": "Extensions / CoC / handlers", "value": sum(1 for r in c["refs"] if r.kind in EXT_KINDS)},
        {"label": "CIA static findings", "value": by_src.get("cia_static", 0)},
        {"label": "Organisation-rule findings", "value": by_src.get("org_rule", 0)},
        {"label": "Microsoft diagnostics", "value": ms_ran},
        {"label": "Integrations catalogued", "value": len(c["integrations"])},
        {"label": "Business processes with evidence", "value": len({p.process for p in c["processes"] if p.basis != "declared"})},
    ]
    tables = [
        {"title": "D365 packages and models (comparison)", "columns": PKG_COLUMNS, "rows": package_comparison(c), "note": "Per package/model metrics side by side."},
        {"title": "Element types", "columns": ["Element type", "Count"], "rows": sorted(([k, v] for k, v in by_type.items()), key=lambda r: -r[1])},
        {"title": "Findings by classification and source", "columns": ["Classification", "Source", "Count"],
         "rows": sorted([[CLASSIFICATION_LABELS.get(k[0], k[0]), SOURCE_LABELS.get(k[1], k[1]), v]
                         for k, v in _count(diags, lambda d: (d.classification, d.source)).items()], key=lambda r: -r[2])},
        {"title": "Highest-severity D365 findings", "columns": DIAG_COLUMNS[:11],
         "rows": [_diag_row(d)[:11] for d in diags if d.severity in ("critical", "high")][:25], "note": "Full list in the D365 dedicated reports."},
        {"title": "Integration catalog", "columns": ["Name", "Kind", "Protocol", "Direction", "Destination", "Authentication", "Source component"],
         "rows": [[i.name, i.kind, i.protocol or "", i.direction or "", i.destination or "", i.authentication or "", i.source_component or ""]
                  for i in c["integrations"]][:40]},
        {"title": "ERP business logic map (implementation evidence or organisation declaration)",
         "columns": ["Process", "Component", "Type", "Role", "Confidence", "Basis"], "rows": _process_rows(c)[:60]},
    ]
    return {"title": "Microsoft Dynamics 365 Finance & Operations", "summary": summary, "kpis": kpis, "tables": tables, "limitations": list(LIMITATIONS)}


# ----------------------------------------------------------------------------- mermaid helpers


def _mid(name: str) -> str:
    return "n_" + "".join(ch if ch.isalnum() else "_" for ch in name)[:60]


def mermaid_dependencies(c: dict[str, Any]) -> str:
    lines = ["graph LR"]
    pk = {m.package_name for m in c["models"]}
    for m in c["models"]:
        for ref in json.loads(m.module_references_json or "[]"):
            style = "-->" if ref in pk else "-.->"
            lines.append(f"  {_mid(m.package_name)}[{m.package_name}] {style} {_mid(ref)}[{ref}]")
    lines.append("  %% solid = package in archive, dashed = external/standard or missing package (observed in descriptors)")
    return "\n".join(lines)


def mermaid_security(c: dict[str, Any], limit: int = 120) -> str:
    lines = ["graph LR"]
    n = 0
    for r in c["refs"]:
        if r.kind in SECURITY_KINDS:
            lines.append(f"  {_mid(r.source_type + r.source_name)}[\"{r.source_type.replace('AxSecurity', '')}: {r.source_name}\"] --> "
                         f"{_mid(r.target_type + r.target_name)}[\"{r.target_type.replace('AxSecurity', '').replace('AxMenuItem', 'MenuItem')}: {r.target_name}\"]")
            n += 1
            if n >= limit:
                lines.append("  %% truncated")
                break
    lines.append("  %% all edges observed in security metadata")
    return "\n".join(lines)


def mermaid_integrations(c: dict[str, Any]) -> str:
    lines = ["graph LR", "  D365((D365 F&O))"]
    for i, it in enumerate(c["integrations"][:60]):
        node = f"I{i}[\"{it.kind}: {it.name[:50]}\"]"
        if (it.direction or "").startswith("inbound"):
            lines.append(f"  {node} --> D365")
        elif (it.direction or "").startswith("outbound"):
            lines.append(f"  D365 --> {node}")
        else:
            lines.append(f"  D365 -.- {node}")
    lines.append("  %% solid = direction observed/derived from metadata or code; dotted = direction not discoverable")
    return "\n".join(lines)


# -------------------------------------------------------------------------- dedicated reports


def _security_rows(c: dict[str, Any]) -> list[list[Any]]:
    rows = []
    for r in c["refs"]:
        if r.kind in SECURITY_KINDS:
            meta = json.loads(r.metadata_json) if r.metadata_json else {}
            grant = ", ".join(f"{k}={v}" for k, v in (meta.get("grant") or {}).items())
            rows.append([r.source_type, r.source_name, r.kind, r.target_type, r.target_name, grant, f"{r.path}:{r.line or ''}"])
    return rows


def _access_analysis(c: dict[str, Any]) -> list[list[Any]]:
    """Role -> effective entry points (via duties, privileges and sub-roles found in the archive)."""
    edges = _by([r for r in c["refs"] if r.kind in SECURITY_KINDS], lambda r: (r.source_type, r.source_name.lower()))
    rows = []
    roles = sorted({r.source_name for r in c["refs"] if r.source_type == "AxSecurityRole"})
    for role in roles:
        seen = set()
        stack = [("AxSecurityRole", role)]
        entries: dict[str, set[str]] = defaultdict(set)
        while stack:
            t, n = stack.pop()
            if (t, n.lower()) in seen:
                continue
            seen.add((t, n.lower()))
            for e in edges.get((t, n.lower()), []):
                if e.kind in ("privilege_entrypoint", "privilege_data_entity", "privilege_table"):
                    meta = json.loads(e.metadata_json) if e.metadata_json else {}
                    entries[f"{e.target_type}:{e.target_name}"].update(k for k, v in (meta.get("grant") or {}).items() if v == "Allow")
                else:
                    stack.append((e.target_type, e.target_name))
        for ep, grants in sorted(entries.items()):
            rows.append([role, ep, ", ".join(sorted(grants)) or "(no explicit grant)"])
    return rows


def _report_rows(c: dict[str, Any]) -> list[list[Any]]:
    out = []
    for r in (c["summary"].get("reports") or []):
        out.append([r.get("report"), r.get("datasets"), ", ".join(r.get("dp_classes") or []), r.get("parameters"), r.get("designs"),
                    "yes" if r.get("used") else "no (candidate)", r.get("path")])
    return out


def _tables_rows(c: dict[str, Any]) -> list[list[Any]]:
    out = []
    for e in c["elements"]:
        if e.element_type != "AxTable":
            continue
        data = json.loads(e.properties_json or "{}")
        p, d = data.get("properties", {}), data.get("details", {})
        out.append([e.name, e.package_name, p.get("TableGroup") or "", p.get("TableType") or "Regular", p.get("field_count", 0),
                    len(d.get("indexes", [])), p.get("PrimaryIndex") or "(none)", p.get("ClusteredIndex") or "(none)",
                    "yes" if any(i.get("alternate_key") for i in d.get("indexes", [])) else "no", len(d.get("relations", [])),
                    p.get("CacheLookup") or "None (default)", len(d.get("delete_actions", []))])
    return out


TABLE_COLUMNS = ["Table", "Package", "TableGroup", "TableType", "Fields", "Indexes", "Primary index", "Clustered index", "Alternate key",
                 "Relations", "CacheLookup", "Delete actions"]


def _section_diags(c: dict[str, Any], prefixes: tuple[str, ...] = (), categories: tuple[str, ...] = ()) -> list[list[Any]]:
    return [_diag_row(d) for d in c["diags"] if (prefixes and d.rule_id.startswith(prefixes)) or (categories and d.category in categories)]


def _run_header(c: dict[str, Any]) -> list[tuple[str, str]]:
    run = c["run"]
    if run is None:
        return []
    tv = json.loads(run.tool_versions_json) if run.tool_versions_json else {}
    return [("Analysis ID", run.id), ("Archive", run.source_filename or run.source_path), ("Archive SHA-256", run.source_sha256 or "n/a (directory input)"),
            ("Analysis started", str(run.started_at or run.created_at)), ("Report generated", iso(utcnow()) or ""),
            ("D365 module version", MODULE_VERSION), ("Tool versions", ", ".join(f"{k} {v}" for k, v in sorted(tv.items())) or "-")]


def _debt_rows(c: dict[str, Any]) -> list[list[Any]]:
    return [[d.uid or "", d.artifact_type or "", d.artifact_name or "", d.rule_id, redact_line(d.message or "")[:200], d.category, d.severity,
             CLASSIFICATION_LABELS.get(d.classification, d.classification), SOURCE_LABELS.get(d.source, d.source), d.remediation or "",
             effort_for(d.rule_id), f"{d.path or ''}{':' + str(d.line) if d.line else ''}"] for d in c["diags"]]


DEBT_COLUMNS = ["ID", "Artifact type", "Artifact", "Rule", "Issue", "Category", "Severity", "Classification", "Source", "Remediation",
                "Effort (heuristic)", "Evidence"]


def generate_d365_reports(session: Session, run_id: str, out_dir: Path, settings=None) -> list[Path]:
    c = collect(session, run_id)
    if c is None:
        return []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [_docx(c, out_dir / f"CIA_D365_Assessment_{run_id}.docx", settings), _xlsx(c, out_dir / f"CIA_D365_Inventory_{run_id}.xlsx", settings),
             _json(c, out_dir / f"CIA_D365_{run_id}.json")]
    return paths


DOCX_SECTIONS = [
    "1. D365 F&O Executive Assessment",
    "2. X++ Code Quality Report",
    "3. Metadata Inventory",
    "4. Model and Package Dependency Report",
    "5. Extension and Upgrade Risk Report",
    "6. Database Design and Performance Risk Report",
    "7. Security Architecture Report",
    "8. SSRS and Reporting Assessment",
    "9. Integration Architecture Report",
    "10. ERP Business Logic Map",
    "11. Microsoft Compiler and Best Practice Diagnostics",
    "12. D365 F&O Technical Debt Register",
]


def _docx(c: dict[str, Any], path: Path, settings) -> Path:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    styles = doc.styles
    styles["Normal"].font.size = Pt(9)
    doc.add_heading("Microsoft Dynamics 365 Finance & Operations - CIA Assessment", 0)
    for k, v in _run_header(c):
        doc.add_paragraph(f"{k}: {v}")
    doc.add_paragraph(
        "How to read this report: each finding states its SOURCE (Microsoft compiler diagnostic, Microsoft Best Practice diagnostic, "
        "CIA static-analysis finding, AI-assisted observation) and its CLASSIFICATION (confirmed metadata issue, static risk indicator, "
        "runtime verification required, observation). No runtime evidence was available to CIA.")
    cap = 400

    def table(cols: list[str], rows: list[list[Any]], note: str | None = None) -> None:
        if not rows:
            doc.add_paragraph("None found in the archive.")
            return
        t = doc.add_table(rows=1, cols=len(cols))
        t.style = "Table Grid"
        for i, col in enumerate(cols):
            t.rows[0].cells[i].text = str(col)
        for r in rows[:cap]:
            cells = t.add_row().cells
            for i, v in enumerate(r[: len(cols)]):
                cells[i].text = "" if v is None else str(v)[:400]
        if len(rows) > cap:
            doc.add_paragraph(f"Showing {cap} of {len(rows)} rows; the full list is in the D365 XLSX inventory.")
        if note:
            doc.add_paragraph(note)

    def mermaid(src: str) -> None:
        p = doc.add_paragraph()
        r = p.add_run(src)
        r.font.name = "Consolas"
        r.font.size = Pt(8)
        doc.add_paragraph("(Mermaid diagram source - render with any Mermaid viewer.)")

    sec = build_d365_section_from(c)
    # 1
    doc.add_heading(DOCX_SECTIONS[0], 1)
    for s in sec["summary"]:
        doc.add_paragraph(s)
    table(["Indicator", "Value"], [[k["label"], k["value"]] for k in sec["kpis"]])
    doc.add_heading("Package / model comparison", 2)
    table(PKG_COLUMNS, package_comparison(c))
    doc.add_heading("Highest-severity findings", 2)
    table(DIAG_COLUMNS, [_diag_row(d) for d in c["diags"] if d.severity in ("critical", "high")][:30])
    cr = c["summary"].get("custom_rules") or {}
    if cr.get("status") and cr["status"] != "not_configured":
        doc.add_heading("Organisation rules (d365.custom_rules_file)", 2)
        doc.add_paragraph(custom_rules_line(c["summary"]) or "")
        if cr.get("rules"):
            table(["Rule", "Kind", "Title", "Severity", "Classification", "Findings", "Note"],
                  [[r["id"], r["kind"], r["title"], r["severity"], CLASSIFICATION_LABELS.get(r["classification"], r["classification"]), r["findings"],
                    f"stopped - incomplete ({r.get('stop_reason')})" if r.get("stopped") else (f"capped in {r['truncated']} element(s)" if r.get("truncated") else "")]
                   for r in cr["rules"]])
        for err in cr.get("errors") or []:
            doc.add_paragraph(f"Not applied: {err}", style="List Bullet")
        table(DIAG_COLUMNS, [_diag_row(d) for d in c["diags"] if d.source == "org_rule"])
    doc.add_heading("Limitations", 2)
    for lim in LIMITATIONS:
        doc.add_paragraph(lim, style="List Bullet")
    # 2
    doc.add_heading(DOCX_SECTIONS[1], 1)
    doc.add_paragraph("Method: CIA tokenizer + declaration-level parser; complexity is a keyword-count estimate. Not compiler output.")
    xpp = [e for e in c["elements"] if e.code_lines]
    table(["Metric", "Value"], [["Elements with X++ code", len(xpp)], ["X++ code lines", sum(e.code_lines or 0 for e in xpp)],
                                ["Methods", sum(e.method_count or 0 for e in xpp)]])
    if c["top_methods"]:
        doc.add_heading("Most complex methods (from static analysis symbols)", 2)
        table(["Method", "Complexity (estimate)", "Lines", "Max nesting"], [[s.qualified_name or s.name, s.complexity, s.length, s.nesting] for s in c["top_methods"]])
    table(DIAG_COLUMNS, _section_diags(c, categories=("code_quality", "best_practice", "error_handling", "transactions")))
    # 3
    doc.add_heading(DOCX_SECTIONS[2], 1)
    by_pkg_type = _count(c["elements"], lambda e: (e.package_name or "(unknown)", e.model_name or "(unknown)", e.element_type))
    table(["Package", "Model", "Element type", "Count"], [[k[0], k[1], k[2], v] for k, v in sorted(by_pkg_type.items())])
    if support_files_line(c["summary"]):
        doc.add_paragraph(support_files_line(c["summary"]))
    labels = c["summary"].get("labels") or []
    if labels:
        doc.add_heading("Label files", 2)
        table(["Path", "Package", "Model", "Language", "Labels", "Missing vs. other languages"],
              [[x.get("path"), x.get("package"), x.get("model"), x.get("language"), x.get("label_count"),
                "-" if x.get("missing_translations") is None else x.get("missing_translations")] for x in labels])
    # 4
    doc.add_heading(DOCX_SECTIONS[3], 1)
    table(["Package", "Model", "Display name", "Publisher", "Layer", "Version", "Module references", "Descriptor"],
          [[m.package_name, m.model_name, m.display_name or "", m.publisher or "", m.layer or "", m.version or "",
            ", ".join(json.loads(m.module_references_json or "[]")), m.descriptor_path or "(implied from folders)"] for m in c["models"]])
    mermaid(mermaid_dependencies(c))
    vs = c["summary"].get("vs_projects") or []
    if vs:
        doc.add_heading("Visual Studio projects (project membership)", 2)
        table(["Project", "Model", "Items", "Path"], [[p.get("name"), p.get("model"), p.get("item_count"), p.get("path")] for p in vs])
    table(DIAG_COLUMNS, _section_diags(c, prefixes=("PKG-",)))
    # 5
    doc.add_heading(DOCX_SECTIONS[4], 1)
    ext = [r for r in c["refs"] if r.kind in EXT_KINDS]
    table(["Kind", "Source", "Target type", "Target", "Details", "Evidence"],
          [[r.kind, r.source_name, r.target_type, r.target_name, r.metadata_json or "", f"{r.path}:{r.line or ''}"] for r in ext])
    ovl = c["summary"].get("overlayering") or {}
    doc.add_paragraph("Overlayering: " + (f"configuration found for {', '.join(ovl.get('overlay_models'))}." if ovl.get("overlay_models")
                                          else "no metadata evidence of overlayering" + ("" if ovl.get("standard_metadata_available")
                                                                                        else " (standard metadata not configured; element-level comparison not possible).")))
    table(DIAG_COLUMNS, _section_diags(c, prefixes=("XPP-COC", "XPP-UPG", "XPP-OVL", "MD-EXT")))
    # 6
    doc.add_heading(DOCX_SECTIONS[5], 1)
    doc.add_paragraph("No runtime evidence was available: items are confirmed metadata issues, static risk indicators or runtime verification requirements.")
    table(TABLE_COLUMNS, _tables_rows(c))
    table(DIAG_COLUMNS, _section_diags(c, categories=("performance", "database_design")) + _section_diags(c, prefixes=("XPP-TTS",)))
    # 7
    doc.add_heading(DOCX_SECTIONS[6], 1)
    doc.add_paragraph("Role -> duty -> privilege -> entry point graph (observed in security metadata). This graph is observed "
                      "structure, not a Segregation-of-Duties verdict; rule-based SoD (when a SoD matrix is supplied) is reported "
                      "in the 'Segregation of Duties (data-driven)' subsection below.")
    mermaid(mermaid_security(c))
    table(["Source type", "Source", "Relation", "Target type", "Target", "Grant", "Evidence"], _security_rows(c))
    doc.add_heading("Access analysis (effective entry points per role, within the archive)", 2)
    table(["Role", "Entry point / object", "Granted access"], _access_analysis(c))
    table(DIAG_COLUMNS, [_diag_row(d) for d in c["diags"]
                         if d.rule_id.startswith("SEC-D365") and d.rule_id not in ("SEC-D365-006", "SEC-D365-007")])
    doc.add_heading("Segregation of Duties (data-driven)", 2)
    sod = c["summary"].get("sod") or {}
    if not sod.get("rules"):
        doc.add_paragraph(
            "No business SoD matrix was supplied (d365.sod_rules_file), so only the name-based candidate check "
            "(SEC-D365-003, listed above) was evaluated. Supply a SoD matrix (config/d365_sod_rules.example.yaml) and, "
            "for user-level conflicts, a user-role assignment export (d365.user_role_assignments_file) to enable "
            "rule-based conflicts (SEC-D365-006 role / SEC-D365-007 user). Validate the files first with `cia check-sod`.")
    else:
        assigned = sod.get("assignment_users") or 0
        scope = (f" against {assigned} assigned user(s)" if assigned
                 else " (no user-role assignments supplied — only role-level conflicts were checked)")
        unknown = (f" {sod['users_with_unknown_roles']} user(s) hold role(s) not present in the archive and could not be expanded."
                   if sod.get("users_with_unknown_roles") else "")
        doc.add_paragraph(
            f"Evaluated {sod['rules']} business SoD rule(s){scope}. "
            f"Role-level conflicts (SEC-D365-006): {sod.get('role_conflicts', 0)}. "
            f"User-level conflicts (SEC-D365-007): {sod.get('user_conflicts', 0)}.{unknown} "
            "Rule-based results are only as complete as the SoD matrix and the security metadata present in the archive.")
        sod_diags = [d for d in c["diags"] if d.rule_id in ("SEC-D365-006", "SEC-D365-007")]
        if sod_diags:
            table(DIAG_COLUMNS, [_diag_row(d) for d in sod_diags])
        else:
            doc.add_paragraph("No role- or user-level SoD conflicts were found for the supplied matrix.")
    # 8
    doc.add_heading(DOCX_SECTIONS[7], 1)
    table(["Report", "Datasets", "Data provider classes", "Parameters", "Designs", "Has output menu item", "Path"], _report_rows(c))
    dp = [r for r in c["refs"] if r.kind in ("report_dp", "report_temp_table", "report_query")]
    table(["Report", "Relation", "Target type", "Target"], [[r.source_name, r.kind, r.target_type, r.target_name] for r in dp])
    table(DIAG_COLUMNS, _section_diags(c, prefixes=("RPT-",)))
    # 9
    doc.add_heading(DOCX_SECTIONS[8], 1)
    mermaid(mermaid_integrations(c))
    table(["Name", "Kind", "Source component", "Destination", "Protocol", "Authentication", "Direction", "Dependencies", "Error handling", "Evidence", "Confidence"],
          [[i.name, i.kind, i.source_component, i.destination or "not discoverable", i.protocol or "", i.authentication or "", i.direction or "",
            ", ".join(json.loads(i.dependencies_json or "[]")), i.error_handling or "", i.evidence_json or "", i.confidence] for i in c["integrations"]])
    # 10
    doc.add_heading(DOCX_SECTIONS[9], 1)
    doc.add_paragraph("A process is listed only with implementation evidence (extension, event handler, relation, data source or data access "
                      "to an element of that process). This mapping is an inference (basis: static analysis) and should be confirmed by functional experts. "
                      "A component that the organisation's process catalog (d365.process_catalog_file) names itself is listed with basis "
                      "'declared by the organisation': that row records the organisation's statement, not evidence found in the code.")
    if process_catalog_line(c["summary"]):
        doc.add_paragraph(process_catalog_line(c["summary"]))
    table(["Process", "Component", "Component type", "Role", "Confidence", "Basis", "Evidence"], _process_rows(c, evidence=True))
    # 11
    doc.add_heading(DOCX_SECTIONS[10], 1)
    ms = [d for d in c["diags"] if d.source in ("ms_compiler", "ms_best_practice")]
    tool = c["tool"]
    if ms:
        table(DIAG_COLUMNS, [_diag_row(d) for d in ms])
    else:
        doc.add_paragraph("Not available. Microsoft compiler and Best Practice diagnostics were not produced: "
                          + (f"tooling status '{tool.status}'" if tool else "tooling not detected")
                          + (f" ({json.loads(tool.details_json).get('note')})" if tool and tool.details_json else "")
                          + ". CIA did not simulate compilation; the CIA static findings in this report are not compiler diagnostics.")
    doc.add_heading("Best Practice suppressions in the code (AxIgnoreDiagnosticList)", 2)
    doc.add_paragraph((bp_suppressions_line(c["summary"]) or "No Best Practice suppression file was found in the archive.")
                      + " Each entry is a Best Practice warning that the developers chose to hide; review the justification of each one.")
    table(SUPPRESSION_COLUMNS, _suppression_rows(c))
    # 12
    doc.add_heading(DOCX_SECTIONS[11], 1)
    doc.add_paragraph("Effort is a heuristic estimate (S/M/L) by rule family, not a measured value.")
    table(DEBT_COLUMNS, _debt_rows(c))
    doc.save(str(path))
    return path


def build_d365_section_from(c: dict[str, Any]) -> dict[str, Any]:
    """Summary paragraphs and KPIs from an already collected dataset (used by the dedicated reports)."""
    by_cls = _count(c["diags"], lambda d: d.classification)
    by_src = _count(c["diags"], lambda d: d.source)
    ms_ran = by_src.get("ms_compiler", 0) + by_src.get("ms_best_practice", 0)
    tool = c["tool"]
    summary = [
        f"{len(c['elements'])} metadata elements in {len(c['models'])} model(s) across {len({m.package_name for m in c['models']})} package(s).",
        f"CIA static findings: {by_src.get('cia_static', 0)} (confirmed metadata issues {by_cls.get('confirmed_metadata_issue', 0)}, static risk "
        f"indicators {by_cls.get('static_risk_indicator', 0)}, runtime verification required {by_cls.get('runtime_verification_required', 0)}, "
        f"observations {by_cls.get('observation', 0)}).",
        (f"Microsoft compiler / Best Practice diagnostics: {ms_ran}." if ms_ran else
         f"Microsoft compiler / Best Practice diagnostics: not available ({'tooling not found' if not tool or tool.status == 'missing' else 'tooling not authorised'})."),
        "AI-assisted observations: none in this report.",
    ] + [line for line in (custom_rules_line(c["summary"]), process_catalog_line(c["summary"]), bp_suppressions_line(c["summary"])) if line] + [
        f"[{i.basis}] {i.statement}" for i in c["insights"] if i.category in ("d365_overlayering", "d365_business_processes", "d365_security")]
    kpis = [
        {"label": "Packages", "value": len({m.package_name for m in c["models"]})},
        {"label": "Models", "value": len(c["models"])},
        {"label": "Elements", "value": len(c["elements"])},
        {"label": "X++ code lines", "value": sum(e.code_lines or 0 for e in c["elements"])},
        {"label": "Extensions / CoC / handlers", "value": sum(1 for r in c["refs"] if r.kind in EXT_KINDS)},
        {"label": "CIA static findings", "value": by_src.get("cia_static", 0)},
        {"label": "Organisation-rule findings", "value": by_src.get("org_rule", 0)},
        {"label": "Microsoft diagnostics", "value": ms_ran},
        {"label": "Integrations", "value": len(c["integrations"])},
        {"label": "Business processes (evidence)", "value": len({p.process for p in c["processes"] if p.basis != "declared"})},
    ]
    return {"summary": summary, "kpis": kpis}


def _xlsx(c: dict[str, Any], path: Path, settings) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    first = True

    def sheet(title: str, cols: list[str], rows: list[list[Any]]) -> None:
        nonlocal first
        ws = wb.active if first else wb.create_sheet()
        first = False
        ws.title = title[:31]
        ws.append(cols)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E79")
        for r in rows[:1_000_000]:
            ws.append([("" if v is None else (v if isinstance(v, (int, float)) else str(v)[:32000])) for v in r])
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{len(rows[:1_000_000]) + 1}"
        for i, col in enumerate(cols, 1):
            width = max([len(str(col))] + [len(str(r[i - 1])) for r in rows[:300] if i - 1 < len(r) and r[i - 1] is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, width + 2))

    sec = build_d365_section_from(c)
    sheet("Summary", ["Item", "Value"], [[k, v] for k, v in _run_header(c)] + [[k["label"], k["value"]] for k in sec["kpis"]]
          + [["Note", s] for s in sec["summary"]] + [["Limitation", lim] for lim in LIMITATIONS])
    sheet("Package comparison", PKG_COLUMNS, package_comparison(c))
    sheet("Models", ["Package", "Model", "Display name", "Publisher", "Layer", "Version", "Module references", "Descriptor", "Elements"],
          [[m.package_name, m.model_name, m.display_name, m.publisher, m.layer, m.version, ", ".join(json.loads(m.module_references_json or "[]")),
            m.descriptor_path, m.element_count] for m in c["models"]])
    sheet("Metadata inventory", ["Package", "Model", "Element type", "Name", "Extension", "Extends / target", "X++ lines", "Methods", "Parse status", "Path", "Line"],
          [[e.package_name, e.model_name, e.element_type, e.name, "yes" if e.is_extension else "no", e.extends_target, e.code_lines, e.method_count,
            e.parse_status, e.path, e.line] for e in c["elements"]])
    sheet("Cross references", ["Source type", "Source", "Relation", "Target type", "Target", "Basis", "Confidence", "Path", "Line", "Details"],
          [[r.source_type, r.source_name, r.kind, r.target_type, r.target_name, r.basis, r.confidence, r.path, r.line, r.metadata_json] for r in c["refs"]])
    sheet("Diagnostics", DIAG_COLUMNS, [_diag_row(d) for d in c["diags"]])
    sheet("BP suppressions", SUPPRESSION_COLUMNS, _suppression_rows(c))
    sheet("Tables", TABLE_COLUMNS, _tables_rows(c))
    sheet("Security graph", ["Source type", "Source", "Relation", "Target type", "Target", "Grant", "Evidence"], _security_rows(c))
    sheet("Access analysis", ["Role", "Entry point / object", "Granted access"], _access_analysis(c))
    sheet("Reports", ["Report", "Datasets", "Data provider classes", "Parameters", "Designs", "Has output menu item", "Path"], _report_rows(c))
    sheet("Integrations", ["Name", "Kind", "Source component", "Destination", "Protocol", "Authentication", "Direction", "Dependencies", "Error handling",
                           "Evidence", "Confidence", "Basis"],
          [[i.name, i.kind, i.source_component, i.destination, i.protocol, i.authentication, i.direction, ", ".join(json.loads(i.dependencies_json or "[]")),
            i.error_handling, i.evidence_json, i.confidence, i.basis] for i in c["integrations"]])
    sheet("Business processes", ["Process", "Component", "Component type", "Role", "Confidence", "Basis", "Evidence"],
          [[p.process, p.component_name, p.component_type, p.role, p.confidence, p.basis, p.evidence_json] for p in c["processes"]])
    sheet("Technical debt register", DEBT_COLUMNS, _debt_rows(c))
    wb.save(str(path))
    return path


def _json(c: dict[str, Any], path: Path) -> Path:
    def row(o, fields):
        return {f: getattr(o, f) for f in fields}

    data = {
        "header": dict(_run_header(c)),
        "module_version": MODULE_VERSION,
        "source_labels": SOURCE_LABELS,
        "classification_labels": CLASSIFICATION_LABELS,
        "limitations": LIMITATIONS,
        "package_comparison": [dict(zip(PKG_COLUMNS, r)) for r in package_comparison(c)],
        "models": [row(m, ["package_name", "model_name", "display_name", "publisher", "layer", "version", "descriptor_path", "element_count"])
                   | {"module_references": json.loads(m.module_references_json or "[]")} for m in c["models"]],
        "elements": [row(e, ["package_name", "model_name", "element_type", "name", "is_extension", "extends_target", "path", "line", "code_lines",
                             "method_count", "parse_status"]) for e in c["elements"]],
        "references": [row(r, ["source_type", "source_name", "kind", "target_type", "target_name", "basis", "confidence", "path", "line"]) for r in c["refs"]],
        "diagnostics": [row(d, ["uid", "rule_id", "category", "severity", "source", "classification", "package_name", "model_name", "artifact_type",
                                "artifact_name", "path", "line", "message", "evidence", "remediation"]) for d in c["diags"]],
        "integrations": [row(i, ["name", "kind", "source_component", "destination", "protocol", "authentication", "direction", "error_handling",
                                 "confidence", "basis"]) | {"dependencies": json.loads(i.dependencies_json or "[]"), "evidence": json.loads(i.evidence_json or "[]")}
                         for i in c["integrations"]],
        "business_processes": [row(p, ["process", "component_type", "component_name", "role", "confidence", "basis"])
                               | {"evidence": json.loads(p.evidence_json or "[]")} for p in c["processes"]],
        "access_analysis": [dict(zip(["role", "entry_point", "granted"], r)) for r in _access_analysis(c)],
        "summary": c["summary"],
    }
    for d in data["diagnostics"]:
        d["message"] = redact_line(d["message"] or "")
        d["evidence"] = redact_line(d["evidence"] or "") if d["evidence"] else None
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    return path
