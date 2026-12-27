"""Pipeline phase ``d365``: Dynamics 365 Finance & Operations intelligence.

Reads every D365 artifact of the run (Ax* metadata XML, X++ sources, descriptors, VS projects, labels),
builds the metadata inventory and cross-reference graph, runs the CIA static rules and audits
(dependencies, extensions/upgrade, performance indicators, security, reporting, integrations,
business-process mapping) and records everything in the d365_* tables. Idempotent per run.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, or_, select

from cia.core.constants import ExtractionStatus
from cia.core.masking import redact_line
from cia.database.models import FileRecord, Insight, ToolRun
from cia.database.models_d365 import (
    D365BusinessProcess,
    D365Diagnostic,
    D365Element,
    D365Integration,
    D365Model,
    D365Reference,
)
from cia.d365 import MODULE_VERSION
from cia.d365.custom_rules import (
    CodeHit,
    evaluate_custom_rules,
    load_custom_rules,
    report_code_hits,
    scan_code,
)
from cia.d365.labels import LabelFile, evaluate_label_coverage, parse_label_entries, split_label_filename
from cia.d365.metadata import (
    LAYER_NAMES,
    ElementInfo,
    is_support_file,
    parse_bp_suppressions,
    parse_descriptor,
    parse_element,
    parse_label_txt,
    parse_rnrproj,
    read_xml_text,
)
from cia.d365.process_catalog import ProcessCatalog, load_process_catalog
from cia.d365.sod import evaluate_sod, load_sod_rules, load_user_role_assignments
from cia.d365.rules import (
    CODE_REF_KINDS,
    STRONG_REF_KINDS,
    DiagSink,
    Elem,
    classify_extensions,
    dependency_analysis,
    evaluate_code,
    evaluate_extensions,
    evaluate_metadata,
    evaluate_overlayering,
    evaluate_reports,
    evaluate_odata_exposure,
    evaluate_security,
    find_xpp_security,
    security_graph,
)
from cia.d365.xpp import extension_target, extract_source_blocks, extract_xpo_blocks, handler_targets, parse_code, shift_unit_lines
from cia.d365.xpp_analyzer import CODE_ELEMENT_TYPES, parse_xml_code
from cia.inventory.filetypes import d365_folder

D365_LANGS = ("X++", "D365 Metadata")
SOURCE = "cia-d365"


def _clear(ctx) -> None:
    with ctx.session() as s:
        for model in (D365BusinessProcess, D365Integration, D365Diagnostic, D365Reference, D365Element, D365Model):
            s.execute(delete(model).where(model.run_id == ctx.run_id))
        s.execute(delete(Insight).where(Insight.run_id == ctx.run_id, Insight.source == SOURCE))
        s.execute(delete(ToolRun).where(ToolRun.run_id == ctx.run_id, ToolRun.tool == "d365-xppc"))


def _files(ctx) -> list[Any]:
    usable = [ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE]
    with ctx.session() as s:
        return s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.filename, FileRecord.extension, FileRecord.language,
                   FileRecord.project_id, FileRecord.size_bytes)
            .where(
                FileRecord.run_id == ctx.run_id,
                FileRecord.extraction_status.in_(usable),
                FileRecord.is_vendor.is_(False),
                or_(
                    FileRecord.language.in_(D365_LANGS),
                    FileRecord.extension.in_([".xpp", ".xpo", ".rnrproj"]),
                    FileRecord.filename.like("%.label.txt"),
                ),
            )
            .order_by(FileRecord.id)
        ).all()


def _parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


# Files that mark a D365 FO *deployable package* (a compiled build/deployment artifact
# produced by the AX build, e.g. AXDeployablePackage_*.zip) rather than model source.
_DP_MARKER_FILES = ("axupdateinstaller.exe", "axmergedeployablepackage.exe", "defaulttopologydata.xml",
                    "defaultservicemodeldata.xml", "hotfixinstallationinfo.xml", "releasedpackages.xml")


def _dp_model_name(filename: str) -> str:
    """`dynamicsax-paradisepolicy.7.0.7521.60.zip` -> `dynamicsax-paradisepolicy`."""
    stem = re.sub(r"\.(zip|nupkg)$", "", filename, flags=re.IGNORECASE)
    return re.sub(r"\.\d.*$", "", stem)


def _deployable_package_signal(ctx) -> dict[str, Any] | None:
    """Detect that the run's input is a D365 FO *deployable package* — a compiled
    build/deployment artifact (deployment runbooks + SQL/XML config + *compiled* model
    binaries), not the X++ model source CIA analyses. Returns the markers hit and the
    custom model package names present, or None when the signature is absent. Real model
    source trees (Descriptor/AxClass/AxTable…) carry none of these markers, so a genuine
    source export does not trip it."""
    with ctx.session() as s:
        rows = s.execute(
            select(FileRecord.rel_path, FileRecord.filename).where(
                FileRecord.run_id == ctx.run_id,
                or_(
                    FileRecord.filename.ilike("AXUpdateInstaller.exe"),
                    FileRecord.filename.ilike("AXMergeDeployablePackage.exe"),
                    FileRecord.filename.ilike("DefaultTopologyData.xml"),
                    FileRecord.filename.ilike("DefaultServiceModelData.xml"),
                    FileRecord.filename.ilike("HotfixInstallationInfo.xml"),
                    FileRecord.filename.ilike("ReleasedPackages.xml"),
                    FileRecord.rel_path.ilike("%AOSService/Scripts/%"),
                    FileRecord.rel_path.ilike("%AOSService/Packages/%"),
                    FileRecord.filename.ilike("dynamicsax-%"),
                    FileRecord.filename.ilike("%.netmodule"),
                    FileRecord.rel_path.ilike("%/GeneratedXppSource/%"),
                ),
            )
        ).all()
    installer = topology = scripts = packages = compiled = False
    models: set[str] = set()
    for rel, name in rows:
        low = (name or "").lower()
        rl = ("/" + (rel or "")).lower()
        if low in _DP_MARKER_FILES:
            if low.endswith(".exe"):
                installer = True
            else:
                topology = True
        if "/aosservice/scripts/" in rl:
            scripts = True
        if "/aosservice/packages/" in rl:
            packages = True
        if low.startswith("dynamicsax-") and low.endswith((".zip", ".nupkg")):
            models.add(_dp_model_name(name))
        if low.endswith(".netmodule") or "/generatedxppsource/" in rl:
            compiled = True
    markers = [k for k, v in (("installer", installer), ("topology", topology), ("aosservice_scripts", scripts),
                              ("aosservice_packages", packages), ("model_packages", bool(models)),
                              ("compiled_binaries", compiled)) if v]
    # A single unambiguous marker (the installer or topology data), or any two independent ones.
    if installer or topology or len(markers) >= 2:
        return {"markers": markers, "models": sorted(models)}
    return None


def _deployable_package_event(signal: dict[str, Any]) -> dict[str, Any]:
    names = ", ".join(signal["models"][:8]) or "none identified by name"
    if len(signal["models"]) > 8:
        names += f", … (+{len(signal['models']) - 8} more)"
    return {
        "level": "warning", "code": "d365_deployable_package", "path": None,
        "message": (
            "Input looks like a D365 FO deployable package — a compiled build/deployment artifact, not model source. "
            "It holds deployment runbooks (PowerShell), SQL and XML config plus COMPILED model binaries "
            "(.netmodule/.dll and only auto-generated .xpp); the hand-written X++ source CIA analyses is not inside it. "
            f"Custom model packages present (compiled): {names}. "
            "For X++/D365 analysis, give CIA the model SOURCE instead: a zip of the PackagesLocalDirectory\\<Model> "
            "metadata tree (AxClass/AxTable/AxForm *.xml), or a Visual Studio / source-control export of the model."
        ),
    }


def run_d365(ctx) -> None:
    if not ctx.settings.d365.enabled:
        ctx.progress(message="D365 F&O module disabled (d365.enabled: false)", force=True)
        return
    files = _files(ctx)
    dp_signal = _deployable_package_signal(ctx)
    dp_event = _deployable_package_event(dp_signal) if dp_signal else None
    if dp_event:
        ctx.progress(message="detected a D365 deployable package (compiled build artifact) — point CIA at model source for X++ analysis", force=True)
    if not files:
        if dp_event:
            with ctx.session() as s:
                ctx.events_bulk(s, [dp_event])
            ctx.progress(done=0, total=0, message="no X++ model source in this run — a D365 deployable package was detected (see warning)", force=True)
        else:
            ctx.progress(done=0, total=0, message="no Dynamics 365 F&O content in this run", force=True)
        return
    _clear(ctx)
    st = ctx.settings.d365
    std_packages = set(st.standard_packages)
    std_publishers = set(st.standard_publishers)
    total = len(files)
    ctx.progress(done=0, total=total, message=f"{total} D365 F&O artifacts", force=True)
    events: list[dict[str, Any]] = [dp_event] if dp_event else []
    custom = load_custom_rules(ctx.settings.resolve(st.custom_rules_file) if st.custom_rules_file.strip() else None)
    for err in custom.errors:
        events.append({"level": "warning", "code": "d365_custom_rules", "message": f"custom_rules_file: {err}", "path": custom.path})
    if custom.status == "failed":
        events.append({"level": "warning", "code": "d365_custom_rules_failed", "path": custom.path,
                       "message": "No organisational D365 rule ran: the custom_rules_file could not be used (see the previous messages)."})
    catalog = load_process_catalog(ctx.settings.resolve(st.process_catalog_file) if st.process_catalog_file.strip() else None)
    for err in catalog.errors:
        events.append({"level": "warning", "code": "d365_process_catalog", "message": f"process_catalog_file: {err}", "path": catalog.path})
    if catalog.status == "failed":
        events.append({"level": "warning", "code": "d365_process_catalog_failed", "path": catalog.path,
                       "message": "The process_catalog_file could not be used; only the built-in process list was applied (see the previous messages)."})
    sod_rules = load_sod_rules(ctx.settings.resolve(st.sod_rules_file) if st.sod_rules_file.strip() else None)
    for err in sod_rules.errors:
        events.append({"level": "warning", "code": "d365_sod_rules", "message": f"sod_rules_file: {err}", "path": sod_rules.path})
    if sod_rules.status == "failed" and sod_rules.path:
        events.append({"level": "warning", "code": "d365_sod_rules_failed", "path": sod_rules.path,
                       "message": "No data-driven SoD rule ran: the sod_rules_file could not be used (see the previous messages)."})
    sod_assignments = load_user_role_assignments(
        ctx.settings.resolve(st.user_role_assignments_file) if st.user_role_assignments_file.strip() else None)
    for err in sod_assignments.errors:
        events.append({"level": "warning", "code": "d365_sod_assignments", "message": f"user_role_assignments_file: {err}", "path": sod_assignments.path})
    if sod_assignments.status == "failed" and sod_assignments.path:
        events.append({"level": "warning", "code": "d365_sod_assignments_failed", "path": sod_assignments.path,
                       "message": "User-level SoD was skipped: the user_role_assignments_file could not be used (see the previous messages)."})
    code_rules = [r for r in custom.rules if r.kind == "code_pattern"]
    wanted_properties = {r.prop.lower() for r in custom.rules if r.kind == "metadata_property"}
    code_rules_custom_only = all(r.custom_only for r in code_rules)
    pub_lower = {p.lower() for p in std_publishers}
    code_hits: list[tuple[Elem, list[CodeHit]]] = []
    xpp_inj_hits: list[tuple[Elem, int, dict[str, Any]]] = []  # (elem, line, injection-hit dict)

    # ---------------------------------------------------------------- descriptors / layout
    models: list[dict[str, Any]] = []
    package_roots: dict[str, str] = {}  # rel dir of package root -> package name
    model_by_folder: dict[tuple[str, str], dict[str, Any]] = {}
    for f in files:
        if f.filename.lower().endswith(".xml") and _parent(f.rel_path).endswith("Descriptor") and d365_folder(f.rel_path) == "Descriptor":
            try:
                desc = parse_descriptor(read_xml_text(ctx.abs_path(f.rel_path)))
            except (OSError, ValueError) as exc:
                events.append({"level": "warning", "code": "d365_descriptor", "message": f"descriptor unreadable: {exc}", "path": f.rel_path})
                continue
            if desc is None:
                continue
            pkg_root = _parent(_parent(f.rel_path))
            pkg = desc.get("ModelModule") or (pkg_root.rsplit("/", 1)[-1] if pkg_root else "(root)")
            package_roots[pkg_root] = pkg
            mname = desc.get("Name") or Path(f.filename).stem
            layer = desc.get("Layer")
            m = {"package": pkg, "model": mname, "references": desc.get("ModuleReferences") or [], "path": f.rel_path,
                 "project_id": f.project_id, "publisher": desc.get("Publisher"), "display_name": desc.get("DisplayName"),
                 "layer": LAYER_NAMES.get(str(layer), layer) if layer is not None else None, "version": desc.get("Version"),
                 "guid": desc.get("Id"), "description": desc.get("Description"), "file_id": f.id, "root": pkg_root,
                 "customization": desc.get("Customization"), "parse_error": desc.get("parse_error")}
            models.append(m)
            model_by_folder[(pkg_root, mname.lower())] = m
            model_by_folder.setdefault((pkg_root, Path(f.filename).stem.lower()), m)

    def locate(rel: str) -> tuple[str | None, str | None, dict[str, Any] | None]:
        parts = rel.split("/")
        for k in range(len(parts) - 1, -1, -1):
            root = "/".join(parts[:k])
            if root in package_roots and k < len(parts) - 1:
                folder = parts[k]
                m = model_by_folder.get((root, folder.lower()))
                return package_roots[root], (m["model"] if m else folder), m
        ax_idx = next((i for i, p in enumerate(parts) if p.startswith("Ax") and i == len(parts) - 2), None)
        if ax_idx is not None and ax_idx >= 1:
            model_folder = parts[ax_idx - 1]
            pkg = parts[ax_idx - 2] if ax_idx >= 2 else model_folder
            return pkg, model_folder, None
        return None, None, None

    implied_models: dict[tuple[str, str], dict[str, Any]] = {}
    elems: list[Elem] = []
    label_stats: list[dict[str, Any]] = []
    label_files: list[LabelFile] = []
    projects_vs: list[dict[str, Any]] = []
    support_files: list[dict[str, Any]] = []  # XML in Ax* folders that is configuration, not an element (e.g. IgnoreDiagnostics)
    bp_suppressions: list[dict[str, Any]] = []
    thresholds = {
        "high_complexity": ctx.settings.analysis.high_complexity,
        "very_high_complexity": ctx.settings.analysis.very_high_complexity,
        "long_function_lines": ctx.settings.analysis.long_function_lines,
    }
    done = 0
    for f in files:
        ctx.cancel.check()
        done += 1
        if done % 200 == 0:
            ctx.progress(done=done)
        rel = f.rel_path
        low = f.filename.lower()
        if d365_folder(rel) == "Descriptor":
            continue
        path = ctx.abs_path(rel)
        try:
            if low.endswith(".label.txt"):
                txt = path.read_text(encoding="utf-8-sig", errors="replace")
                pkg, mdl, _ = locate(rel)
                lang = low[: -len(".label.txt")].rsplit(".", 1)[-1] if low.count(".") >= 3 else None
                label_stats.append({"path": rel, "package": pkg, "model": mdl, "language": lang, **parse_label_txt(txt), "project_id": f.project_id, "file_id": f.id})
                parts = split_label_filename(f.filename)
                if parts:
                    label_files.append(LabelFile(path=rel, package=pkg, model=mdl, project_id=f.project_id, label_file=parts[0],
                                                 language=parts[1], entries=parse_label_entries(txt)))
                continue
            text = read_xml_text(path)
        except (OSError, ValueError) as exc:
            events.append({"level": "warning", "code": "d365_unreadable", "message": f"D365 artifact not parsed: {exc}", "path": rel})
            pkg, mdl, _ = locate(rel)
            info = ElementInfo(element_type=d365_folder(rel) or "Unknown", name=Path(f.filename).stem)
            info.parse_error = str(exc)
            elems.append(Elem(f.id, f.project_id, rel, pkg, mdl, None, info))
            continue
        if low.endswith(".rnrproj"):
            info = parse_rnrproj(text)
            projects_vs.append({"path": rel, "file_id": f.id, "project_id": f.project_id, **info})
            continue
        pkg, mdl, mrec = locate(rel)
        if mrec is None and pkg and mdl:
            implied_models.setdefault((pkg, mdl), {"package": pkg, "model": mdl, "references": [], "path": None,
                                                    "project_id": f.project_id, "publisher": None, "implied": True})
        segments: list[tuple[str, int]] = []
        if low.endswith(".xpp"):
            segments = [(text, 1)]
            unit = parse_code(text)
            name = unit.classes[0].name if unit.classes else Path(f.filename).stem
            info = ElementInfo(element_type="AxClass" if unit.classes else "XppSource", name=name)
            elem = Elem(f.id, f.project_id, rel, pkg, mdl, None, info, [unit])
        elif low.endswith(".xpo"):
            etype, ename, blocks = extract_xpo_blocks(text)
            units = []
            segments = [(b.text, b.base_line) for b in blocks]
            for b in blocks:
                u = parse_code(b.text, owner=ename)
                shift_unit_lines(u, b.base_line - 1)
                units.append(u)
            info = ElementInfo(element_type=etype or "XpoExport", name=ename or Path(f.filename).stem)
            info.parse_error = "AX 2012 XPO export (legacy, best-effort)"
            elem = Elem(f.id, f.project_id, rel, pkg, mdl, None, info, units)
        else:
            info = parse_element(text, d365_folder(rel), wanted_properties)
            if is_support_file(info):
                row = {"path": rel, "type": info.element_type, "name": info.name, "package": pkg, "model": mdl, "file_id": f.id}
                if info.element_type == "IgnoreDiagnostics":
                    sup = parse_bp_suppressions(text)
                    row.update(entries=sup.get("total", len(sup["entries"])), parse_error=sup.get("parse_error"))
                    for e in sup["entries"]:  # free text written by developers: mask credential-looking values
                        clean = {k: redact_line(v) if isinstance(v, str) else v for k, v in e.items() if k != "fields"}
                        clean["fields"] = {k: redact_line(v) for k, v in e["fields"].items()}
                        bp_suppressions.append({"package": pkg, "model": mdl, "file": rel, **clean})
                support_files.append(row)
                continue
            units = []
            if info.element_type in CODE_ELEMENT_TYPES and "<![CDATA[" in text:
                units, notes = parse_xml_code(text, info.element_type, info.name)
                if notes:
                    info.details["parse_notes"] = notes
            elem = Elem(f.id, f.project_id, rel, pkg, mdl, None, info, units)
        # class-level facts
        for c in elem.classes():
            ext = extension_target(c.attributes)
            if ext and elem.etype == "AxClass":
                info.is_extension = True
                info.target_type, info.extends_target = ext[0], ext[1]
            elif c.extends and elem.etype in ("AxClass", "XppSource") and not info.extends_target:
                info.extends_target = c.extends
        standard_model = mrec is not None and (mrec.get("publisher") or "").lower() in pub_lower
        if code_rules and not (standard_model and code_rules_custom_only):
            if not segments and info.element_type in CODE_ELEMENT_TYPES and "<![CDATA[" in text:
                segments = [(b.text, b.base_line) for b in extract_source_blocks(text)]
            hits = scan_code(code_rules, elem, segments)
            if hits:
                code_hits.append((elem, hits))
        # X++ dynamic-code taint over the element's raw X++ source (custom models only): SQL injection
        # (executeQuery/executeUpdate) and code injection (runBuf/evalBuf).
        if not standard_model:
            xpp_segs = segments
            if not xpp_segs and info.element_type in CODE_ELEMENT_TYPES and "<![CDATA[" in text:
                xpp_segs = [(b.text, b.base_line) for b in extract_source_blocks(text)]
            for seg_text, base in xpp_segs:
                for hit in find_xpp_security(seg_text):
                    xpp_inj_hits.append((elem, base + hit["line"] - 1, hit))
        elems.append(elem)
    ctx.progress(done=done, message="cross-referencing", force=True)

    all_models = models + list(implied_models.values())
    model_custom = {(m["package"], m["model"]): not ((m.get("publisher") or "").lower() in pub_lower) for m in all_models}
    for e in elems:
        e.custom = model_custom.get((e.package, e.model), True)

    by_name: dict[tuple[str, str], list[Elem]] = defaultdict(list)
    by_any: dict[str, list[Elem]] = defaultdict(list)
    for e in elems:
        if not e.info.is_extension:
            by_name[(e.etype, e.name.lower())].append(e)
            by_any[e.name.lower()].append(e)
    tables = {n: es[0] for (t, n), es in by_name.items() if t == "AxTable"}
    archive_names = set(by_any)

    # ------------------------------------------------------------------ rules
    sink = DiagSink(ctx.run_id, extra_rules=custom.catalog)
    for e in elems:
        evaluate_metadata(e, sink)
        evaluate_code(e, sink, tables, thresholds)
    ext_rows = classify_extensions(elems)
    evaluate_extensions(elems, sink, by_name, ext_rows, archive_names)
    graph = security_graph(elems)
    evaluate_security(elems, sink, graph)
    sod_summary = evaluate_sod(graph, sod_rules, sod_assignments, sink)
    odata_summary = evaluate_odata_exposure(elems, sink, graph)
    report_rows = evaluate_reports(elems, sink, by_name)
    dep = dependency_analysis(models, sink, std_packages, elems, by_name)
    std_index = _standard_index(st, elems)
    ovl = evaluate_overlayering(models, elems, sink, std_packages, std_publishers, std_index)
    label_coverage = evaluate_label_coverage(label_files, sink, ctx.settings.d365.required_label_languages)
    for row in label_stats:
        row.update(label_coverage.get(row["path"], {"missing_translations": None}))
    evaluate_custom_rules(custom.rules, elems, sink)
    for e, hits in code_hits:
        report_code_hits(sink, e, hits)
    # X++ security candidates (SQL / code / command / path / SSRF injection + unsafe-XML/XXE). For injection,
    # `tainted` means a user-input getter feeds the argument (data-flow), otherwise it is a dynamic-code pattern;
    # XXE is a configuration pattern (never tainted). Each hit carries its own `basis` so the reported confidence
    # matches how it was found rather than being inferred here.
    _XPP_INJ_MSG = {
        "XPP-SEC-SQLI": ("user input reaches dynamic SQL executed by {s}()",
                         "a dynamically built SQL string is executed by {s}()",
                         "Use bound parameters (SqlStatementExecutePermission + a parameterised Statement) instead of "
                         "concatenating or strFmt-ing values into the SQL string."),
        "XPP-SEC-EXEC": ("user input reaches X++ compiled and executed by {s}()",
                         "a dynamically built X++ string is compiled and executed by {s}()",
                         "Do not build the X++ source for runBuf/evalBuf from form, dialog, args or request values; "
                         "use fixed typed branches or validate against a strict allow-list."),
        "XPP-SEC-CMDI": ("user input reaches an OS command run by {s}()",
                         "a dynamically built OS command is run by {s}()",
                         "Pass a fixed executable with separately-supplied, allow-listed argument values; never build a "
                         "command line from form, dialog, args or request values."),
        "XPP-SEC-PATH": ("user input reaches a file path opened by {s}()",
                         "a dynamically built file path is opened by {s}()",
                         "Resolve the path against a fixed base directory and reject path separators / '..', or map the "
                         "input through an allow-list of permitted file identifiers."),
        "XPP-SEC-SSRF": ("user input reaches the URL requested by {s}()",
                         "a dynamically built URL is requested by {s}()",
                         "Validate the target URL against a strict allow-list of hosts and reject internal/metadata "
                         "addresses before calling System.Net.WebRequest/WebClient/HttpClient."),
        "XPP-SEC-LDAP": ("user input reaches the LDAP/AD search filter built for {s}()",
                         "a dynamically built LDAP/AD search filter is passed to {s}()",
                         "Escape each value for an LDAP filter (RFC 4515: '*', '(', ')', '\\\\', NUL) or map the input "
                         "through a strict allow-list before building a DirectorySearcher filter."),
        "XPP-SEC-XSS": ("user input is written as HTML by {s}() without encoding",
                        "input-derived HTML is written by {s}() without encoding (cross-site scripting risk)",
                        "HTML-encode each value before it reaches {s}(), or render it through a text (non-HTML) control, "
                        "so script in the input cannot execute in the browser."),
        "XPP-SEC-XPATH": ("user input reaches the XPath expression evaluated by {s}()",
                          "a dynamically built XPath expression is passed to {s}()",
                          "Pass the input as an XPath variable (XsltContext / XPathExpression.SetContext) or map it "
                          "through a strict allow-list before building the {s}() query."),
        "XPP-SEC-REDIRECT": ("user input sets the redirect target passed to {s}()",
                             "a dynamically built redirect target is passed to {s}()",
                             "Validate the target against a strict allow-list of internal paths / hosts, or map an "
                             "input key to a known destination, before calling {s}()."),
        "XPP-SEC-MAILHEADER": ("user input reaches the e-mail header set by {s}()",
                               "a dynamically built e-mail header is passed to {s}()",
                               "Strip CR/LF from the value (or reject newlines) before it reaches {s}(), so extra "
                               "headers cannot be injected into the message."),
        "XPP-SEC-LOGINJECT": ("user input is written to the log by {s}() without neutralising CR/LF",
                              "a dynamically built log entry is written by {s}()",
                              "Strip or encode CR/LF (and other control characters) from the value before it reaches "
                              "{s}(), so an attacker cannot forge extra log lines or corrupt the log."),
        "XPP-SEC-FORMATSTR": ("user input is used as the format string of {s}()",
                              "a dynamically built format string is passed to {s}()",
                              "Pass a constant format string and put the value in a format argument "
                              "({s}(\"%1\", value), not {s}(value)), so the input cannot inject placeholders."),
        "XPP-SEC-XXE": ("an XML reader with external entities enabled ({s}) is used on untrusted XML",
                        "{s} is set to resolve DTDs / external entities (XML external entity risk)",
                        "Set DtdProcessing to Prohibit (or Ignore) and XmlResolver to null before loading untrusted XML."),
        "XPP-SEC-XCOMPANY": ("user input selects the company ({s}) whose data is read/written",
                             "{s} accesses data across legal entities without a company restriction",
                             "Confirm the user is authorised across these legal entities; restrict a crossCompany select "
                             "to the required companies and never derive the changeCompany() target from input."),
        "XPP-SEC-QRANGE": ("user input reaches a query range value ({s}) without queryValue/SysQuery::value escaping",
                           "a query range value ({s}) is built without queryValue/SysQuery::value escaping",
                           "Wrap the range value with queryValue() / SysQuery::value() (or pass a typed value) so range "
                           "operators and wildcards in the input cannot rewrite the query filter."),
        "XPP-SEC-DIRECTSQL": ("direct SQL via {s} runs on user input, bypassing AOS data security",
                              "{s} opens a direct database connection, bypassing AOS table/field/record security",
                              "Use the typed X++ query API (select / Query / QueryRun) so the AOS enforces table, field, "
                              "record-level (XDS) and company security; reserve a direct Connection for reviewed cases."),
        "XPP-SEC-REFLECT": ("user input selects the class instantiated by reflection ({s})",
                            "a class is instantiated by reflection ({s}) from a dynamically built identifier",
                            "Do not build the class/method identifier for SysDictClass/DictClass from form, dialog, args "
                            "or request values; map the input through a strict allow-list or branch over fixed cases."),
        "XPP-SEC-DESER": ("untrusted data is deserialized with an unsafe .NET formatter ({s})",
                          "{s} deserializes with an unsafe .NET formatter (arbitrary type instantiation / code execution)",
                          "Do not deserialize user-influenced data with BinaryFormatter / NetDataContractSerializer / "
                          "SoapFormatter / LosFormatter / ObjectStateFormatter; use a type-bound deserializer "
                          "(DataContractSerializer / XmlSerializer with a fixed type, or JSON into a known type)."),
        "XPP-SEC-WEAKCRYPTO": ("a weak or broken cryptographic algorithm is used ({s})",
                               "a weak or broken cryptographic algorithm is used ({s})",
                               "Replace MD5/SHA-1/RIPEMD with SHA-256+ (or SHA-3) for integrity, and DES/3DES/RC2/RC4 "
                               "or ECB mode with AES-GCM (or ChaCha20-Poly1305) using random nonces; hash passwords "
                               "with Argon2id / bcrypt / scrypt / PBKDF2."),
        "XPP-SEC-HARDCRED": ("a hard-coded credential is passed to a .NET credential sink ({s})",
                             "a hard-coded credential is passed to a .NET credential sink ({s})",
                             "Do not bake a password into source; read it from a secure store (SysCredentialStore / "
                             "Azure Key Vault), configuration or an environment variable, and rotate it there."),
        "XPP-SEC-WEAKRAND": ("a security value is built from a non-cryptographic PRNG ({s})",
                             "a security value is built from a non-cryptographic PRNG ({s})",
                             "System.Random and RandomGenerate are predictable, clock-seeded generators; generate "
                             "tokens, salts, nonces, OTPs and session ids with a CSPRNG "
                             "(System.Security.Cryptography.RandomNumberGenerator) instead."),
        "XPP-SEC-CRYPTOKEY": ("a hard-coded cryptographic key / IV / salt is handed to {s}",
                              "a hard-coded cryptographic key / IV / salt is handed to {s}",
                              "Do not bake key material into source; load keys from a key vault or secure "
                              "configuration, use a random per-operation salt, and rotate compromised keys."),
        "XPP-SEC-LOGLEAK": ("a secret-looking value is written to the log by {s}()",
                            "a secret-looking value is written to the log by {s}()",
                            "Do not log passwords, tokens, secrets, connection strings or keys; remove the secret "
                            "from the message or mask it, so it is not persisted in logs."),
        "XPP-SEC-PRIVASSERT": ("a Code Access Security permission ({s}) is asserted, elevating code beyond the caller",
                               "a Code Access Security permission ({s}) is asserted, elevating code beyond the caller",
                               "Keep the asserted block minimal and reviewed, revertAssert() immediately after, and "
                               "prefer .demand() where elevation is not required."),
        "XPP-SEC-EXCEXPOSE": ("an exception stack trace / ToString() is written to the user by {s}()",
                              "an exception stack trace / ToString() is written to the user by {s}()",
                              "Log the exception detail server-side only and show the user a generic message, so "
                              "server internals (paths, SQL, call stacks) are not disclosed."),
        "XPP-SEC-ENTRYAUTH": ("a client-callable entry point disables the server authorization check ({s}(false))",
                              "a client-callable entry point disables the server authorization check ({s}(false))",
                              "Use {s}(true) (the default) so the entry point is access-checked, or enforce "
                              "authorization explicitly if the automatic check is genuinely not required."),
        "XPP-SEC-TEMPFILE": ("an insecure temporary file is created ({s})",
                             "an insecure temporary file is created ({s})",
                             "Use System.IO.Path::GetRandomFileName() for a random name in a per-user / configured "
                             "directory and open it exclusively, instead of a predictable name or a fixed temp path."),
    }
    for e, line, hit in xpp_inj_hits:
        rid, sink_name, tainted, basis = hit["rule_id"], hit["sink"], hit["tainted"], hit["basis"]
        vuln_msg, patt_msg, note = _XPP_INJ_MSG[rid]
        sink.add(e, rid, (vuln_msg if tainted else patt_msg).format(s=sink_name), line=line,
                 meta={"tainted": tainted, "sink": sink_name, "cwe": hit["cwe"],
                       "analysis_basis": "dataflow" if basis == "data_flow" else basis,
                       "basis": basis, "note": note})
    org_findings: dict[str, int] = defaultdict(int)
    for row in sink.rows:
        if row["source"] == "org_rule":
            org_findings[row["rule_id"]] += 1
    for r in custom.rules:
        if r.stopped:
            events.append({"level": "warning", "code": "d365_custom_rule_stopped", "path": custom.path, "message":
                           f"custom rule {r.id} was stopped ({r.stop_reason}); its findings are incomplete"})

    # ------------------------------------------------------------- references
    refs = _references(ctx.run_id, elems, by_any, catalog)
    integrations = _integrations(ctx.run_id, elems)
    processes = _business_processes(ctx.run_id, elems, refs, catalog)

    # ------------------------------------------------------------- compiler
    from cia.d365.compiler import detect_d365_tooling, run_compiler

    tooling = detect_d365_tooling(ctx.settings)
    compiler_rows: list[dict[str, Any]] = []
    tool_row: dict[str, Any] = {"run_id": ctx.run_id, "tool": "d365-xppc", "version": tooling.get("version")}
    if not tooling.get("xppc"):
        tool_row.update(status="missing", error=None, details_json=json.dumps({"note": tooling.get("note")}))
        events.append({"level": "info", "code": "d365_compiler_missing", "message":
                       "Microsoft X++ compiler / Best Practice tooling not available: no compiler or BP diagnostics were produced; "
                       "CIA static findings only (no compilation was simulated)."})
    elif not st.allow_compiler_runs:
        tool_row.update(status="disabled", details_json=json.dumps({"note": "found but d365.allow_compiler_runs is false; not executed",
                                                                    "xppc": tooling.get("xppc")}))
        events.append({"level": "info", "code": "d365_compiler_disabled", "message":
                       "X++ compiler found but not executed (d365.allow_compiler_runs: false). No compiler/BP diagnostics produced."})
    else:
        res = run_compiler(ctx, tooling, models)
        compiler_rows = res.get("diagnostics", [])
        tool_row.update(status=res.get("status", "failed"), command=res.get("command"), duration_seconds=res.get("duration"),
                        exit_code=res.get("exit_code"), findings_count=len(compiler_rows), output_path=res.get("output"),
                        error=res.get("error"), details_json=json.dumps({"note": res.get("note")}))
        if tooling.get("version"):
            ctx.record_tool_version("d365-xppc", tooling["version"])

    # ------------------------------------------------------------- persist
    with ctx.session() as s:
        model_ids: dict[tuple[str, str], int] = {}
        counts: dict[tuple[str, str], int] = defaultdict(int)
        for e in elems:
            counts[(e.package, e.model)] += 1
        for m in all_models:
            row = D365Model(run_id=ctx.run_id, project_id=m.get("project_id"), package_name=m["package"], model_name=m["model"],
                            display_name=m.get("display_name"), publisher=m.get("publisher"), layer=m.get("layer"), version=m.get("version"),
                            model_guid=m.get("guid"), description=m.get("description"), descriptor_path=m.get("path"),
                            descriptor_file_id=m.get("file_id"), module_references_json=json.dumps(m.get("references") or []),
                            is_customization=model_custom.get((m["package"], m["model"])),
                            element_count=counts.get((m["package"], m["model"]), 0),
                            metadata_json=json.dumps({"implied_from_folders": bool(m.get("implied")), "customization": m.get("customization"),
                                                      "parse_error": m.get("parse_error")}))
            s.add(row)
            s.flush()
            model_ids[(m["package"], m["model"])] = row.id
        el_rows = []
        for e in elems:
            code_lines = sum(u.code_lines for u in e.units) if e.units else None
            props = dict(e.info.properties)
            details = {k: v for k, v in e.info.details.items() if k not in ("fields",)}
            if "fields" in e.info.details:
                props["field_count"] = len(e.info.details["fields"])
                details["fields"] = e.info.details["fields"][:300]
            el_rows.append({
                "run_id": ctx.run_id, "project_id": e.project_id, "model_id": model_ids.get((e.package, e.model)), "package_name": e.package,
                "model_name": e.model, "element_type": e.etype, "name": e.name, "is_extension": e.info.is_extension,
                "extends_target": e.info.extends_target, "file_id": e.file_id, "path": e.path, "line": e.info.name_line,
                "code_lines": code_lines, "method_count": len(e.methods()) if e.units else None,
                "parse_status": "failed" if (e.info.parse_error and "XML parse error" in e.info.parse_error) or (e.info.parse_error and not e.units and e.etype == "Unknown")
                else ("partial" if e.info.parse_error or any(u.errors for u in e.units) else "parsed"),
                "properties_json": json.dumps({"properties": props, "details": details, "custom": e.custom, "parse_error": e.info.parse_error}, default=str)[:60000],
            })
        for i in range(0, len(el_rows), 1000):
            ctx.bulk_insert(s, D365Element, el_rows[i : i + 1000])
        for i in range(0, len(refs), 2000):
            ctx.bulk_insert(s, D365Reference, refs[i : i + 2000])
        diag_rows = sink.rows + compiler_rows
        for i in range(0, len(diag_rows), 2000):
            ctx.bulk_insert(s, D365Diagnostic, diag_rows[i : i + 2000])
        ctx.bulk_insert(s, D365Integration, integrations)
        ctx.bulk_insert(s, D365BusinessProcess, processes)
        s.add(ToolRun(**tool_row))
        _insights(ctx, s, elems, all_models, ext_rows, graph, dep, ovl, integrations, processes, report_rows, label_stats, projects_vs, tooling)
        ctx.events_bulk(s, events)
    summary = {
        "module_version": MODULE_VERSION,
        "elements": len(elems),
        "models": len(all_models),
        "diagnostics": len(sink.rows),
        "compiler_diagnostics": len(compiler_rows),
        "references": len(refs),
        "integrations": len(integrations),
        "business_process_links": len(processes),
        "labels": label_stats,
        "vs_projects": [{k: v for k, v in p.items() if k != "items"} | {"item_count": len(p.get("items", []))} for p in projects_vs],
        "dependency": {k: v for k, v in dep.items() if k != "incorrect"} | {"incorrect_count": len(dep["incorrect"])},
        "overlayering": ovl,
        "sod": sod_summary,
        "odata_exposure": odata_summary,
        "reports": report_rows,
        "tooling": tooling,
        "custom_rules": custom.summary(org_findings),
        "process_catalog": catalog.summary(Counter(p["process"] for p in processes)),
        "support_files": {"count": len(support_files), "by_type": dict(Counter(r["type"] for r in support_files)), "files": support_files[:500]},
        "bp_suppressions": {"files": sum(1 for r in support_files if r["type"] == "IgnoreDiagnostics"), "count": len(bp_suppressions),
                            "without_justification": sum(1 for r in bp_suppressions if not r.get("justification")),
                            "entries": bp_suppressions[:5000]},
    }
    rules_copy = ctx.outputs_dir / "d365_custom_rules.yaml"  # the rules file exactly as read (also when invalid), for audit
    if custom.text is not None:
        rules_copy.write_text(custom.text, encoding="utf-8")
    elif rules_copy.exists():
        rules_copy.unlink()  # a re-run without rules must not keep an earlier attempt's copy
    catalog_copy = ctx.outputs_dir / "d365_process_catalog.yaml"  # the catalog file exactly as read, for audit
    if catalog.text is not None:
        catalog_copy.write_text(catalog.text, encoding="utf-8")
    elif catalog_copy.exists():
        catalog_copy.unlink()
    (ctx.outputs_dir / "d365_summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    ctx.progress(done=total, total=total, message=f"D365: {len(elems)} elements, {len(all_models)} models, {len(sink.rows) - sum(org_findings.values())} CIA findings, "
                                                    + (f"{sum(org_findings.values())} organisation-rule findings ({len(custom.rules)} rules), " if custom.status != "not_configured" else "")
                                                    + f"{len(integrations)} integrations", force=True)


# ------------------------------------------------------------------------------------ helpers


def _standard_index(st, elems: list[Elem]) -> set[tuple[str, str]] | None:
    """Index (type, name) of standard elements from the configured PackagesLocalDirectory (if any)."""
    root = st.packages_dir or st.reference_packages_dir
    if not root or not Path(root).is_dir():
        return None
    wanted_types = {e.etype for e in elems if not e.info.is_extension}
    std_pk = {p.lower() for p in st.standard_packages}
    idx: set[tuple[str, str]] = set()
    try:
        for pkg in os.scandir(root):
            if not pkg.is_dir() or pkg.name.lower() not in std_pk:
                continue
            for model in os.scandir(pkg.path):
                if not model.is_dir() or model.name == "Descriptor":
                    continue
                for t in wanted_types:
                    d = Path(model.path) / t
                    if d.is_dir():
                        for f in os.scandir(d):
                            if f.name.lower().endswith(".xml"):
                                idx.add((t, f.name[:-4].lower()))
    except OSError:
        return None
    return idx


def _ref(run_id: str, e: Elem, source_type: str, source: str, target_type: str | None, target: str, kind: str, line: int | None,
         basis: str = "observed", confidence: str = "high", meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"run_id": run_id, "project_id": e.project_id, "source_type": source_type, "source_name": source, "target_type": target_type or "Unknown",
            "target_name": target, "kind": kind, "basis": basis, "confidence": confidence, "path": e.path, "line": line,
            "metadata_json": json.dumps(meta, default=str) if meta else None}


def _references(run_id: str, elems: list[Elem], by_any: dict[str, list[Elem]], catalog: ProcessCatalog) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    def add(row: dict[str, Any]) -> None:
        key = (row["source_type"], row["source_name"], row["target_type"], row["target_name"], row["kind"], row["path"])
        if key in seen:
            return
        seen.add(key)
        out.append(row)

    for e in elems:
        src_type, src_name = e.etype, e.name
        if e.info.is_extension and e.etype in ("AxSecurityRoleExtension", "AxSecurityDutyExtension"):
            src_type = e.etype.replace("Extension", "")
            src_name = e.info.extends_target or e.name
        for ttype, target, kind, meta in e.info.refs:
            m = dict(meta)
            if src_name != e.name:
                m["via_extension"] = e.name
            add(_ref(run_id, e, src_type, src_name, ttype, target, kind, e.info.name_line, meta=m or None))
        for c in e.classes():
            if c.extends:
                tt = by_any.get(c.extends.lower())
                add(_ref(run_id, e, "AxClass", c.name, tt[0].etype if tt else "AxClass", c.extends, "class_extends", c.line_start))
            for itf in c.implements:
                add(_ref(run_id, e, "AxClass", c.name, "AxClass", itf, "class_implements", c.line_start))
            ext = extension_target(c.attributes)
            if ext:
                wrappers = [m.name for m in c.methods if m.calls_next]
                add(_ref(run_id, e, "AxClass", c.name, ext[0], ext[1], "coc_extension", c.line_start,
                         meta={"member": ext[2], "wrapped_methods": wrappers, "methods_without_next": [m.name for m in c.methods if not m.calls_next]}))
        for m in e.methods():
            owner = f"{m.owner or e.name}.{m.name}"
            for h in handler_targets(m.attributes):
                if h.get("target"):
                    add(_ref(run_id, e, e.etype, owner, h["target_type"], h["target"], "event_handler", h["line"],
                             meta={"handler": h["handler"], "member": h.get("member"), "event": h.get("event")}))
            for s in m.statements:
                if s.kind in ("select", "update_recordset", "insert_recordset", "delete_from"):
                    t = s.data.get("table")
                    if t and (t.lower() in by_any or catalog.lookup(t)):
                        tgt = by_any.get(t.lower())
                        add(_ref(run_id, e, e.etype, owner, tgt[0].etype if tgt else "AxTable", t, "select_table", s.line, basis="static_analysis",
                                 meta={"statement": s.kind, "while": s.data.get("is_while")}))
                    for j in s.data.get("joins") or []:
                        jt = j.get("table")
                        if jt and (jt.lower() in by_any or catalog.lookup(jt)):
                            add(_ref(run_id, e, e.etype, owner, "AxTable", jt, "select_table", s.line, basis="static_analysis", meta={"join": j.get("type")}))
            for rtype, target, ln in m.references:
                tl = target.split(".")[-1].lower() if "." in target and not target.lower().startswith("system.") else target.lower()
                if tl in by_any and by_any[tl][0] is not e:
                    tgt = by_any[tl][0]
                    add(_ref(run_id, e, e.etype, owner, rtype or tgt.etype, by_any[tl][0].name, "code_reference", ln, basis="static_analysis"))
                elif catalog.lookup(tl):
                    add(_ref(run_id, e, e.etype, owner, rtype or "StandardElement", target, "code_reference", ln, basis="static_analysis"))
    return out


def _integrations(run_id: str, elems: list[Elem]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    group_of: dict[str, str] = {}
    for e in elems:
        if e.etype == "AxServiceGroup":
            for svc in e.info.details.get("services", []):
                group_of[svc.lower()] = e.name

    def row(e: Elem, name: str, kind: str, protocol: str | None, direction: str, destination: str | None, deps: list[str],
            auth: str | None, err: str | None, line: int | None, conf: str = "high", basis: str = "observed") -> dict[str, Any]:
        return {"run_id": run_id, "project_id": e.project_id, "name": name, "kind": kind, "source_component": f"{e.etype} {e.name}",
                "destination": destination, "protocol": protocol, "authentication": auth or "not discoverable from source",
                "direction": direction, "dependencies_json": json.dumps(sorted(set(d for d in deps if d))),
                "error_handling": err, "evidence_json": json.dumps([{"path": e.path, "line": line}]), "confidence": conf, "basis": basis}

    for e in elems:
        p = e.info.properties
        if e.etype in ("AxDataEntityView", "AxCompositeDataEntityView"):
            deps = [d.get("table") for d in e.info.details.get("data_sources", [])]
            mnames = {m.name.lower() for m in e.methods()}
            err = "entity validation methods present (" + ", ".join(sorted(mnames & {"validatewrite", "validatefield", "validatedelete"})) + ")" \
                if mnames & {"validatewrite", "validatefield", "validatedelete"} else "no entity-level validation methods found"
            if (p.get("IsPublic") or "").lower() == "yes":
                coll = p.get("PublicCollectionName") or p.get("PublicEntityName") or e.name
                direction = "outbound (read-only)" if (p.get("IsReadOnly") or "").lower() == "yes" else "bidirectional"
                rows.append(row(e, f"OData entity {coll}", "odata_entity", "OData v4 (REST)", direction, f"/data/{coll}", deps,
                                "platform-managed (not configured in source)", err, e.info.name_line))
            if (p.get("DataManagementEnabled") or "").lower() == "yes":
                rows.append(row(e, f"DMF entity {e.name}", "dmf", "Data management framework (packages / recurring integrations)", "inbound/outbound",
                                p.get("DataManagementStagingTable"), deps + [p.get("DataManagementStagingTable")], None, err, e.info.name_line))
        elif e.etype == "AxService":
            ops = [o.get("name") for o in e.info.details.get("operations", [])]
            grp = group_of.get(e.name.lower())
            rows.append(row(e, f"Custom service {grp + '/' if grp else ''}{e.name}", "custom_service", "SOAP / JSON custom service", "inbound",
                            f"/api/services/{grp}/{e.name}" if grp else None, [p.get("Class")] + ops, "platform-managed (not configured in source)",
                            None, e.info.name_line))
        code_integr: dict[str, dict[str, Any]] = {}
        urls: list[str] = []
        creds = 0
        auth_hdr = False
        catches = 0
        for u in e.units:
            for it in u.integrations:
                code_integr.setdefault(it["kind"], it)
        for m in e.methods():
            for s in m.statements:
                if s.kind == "literal" and s.data.get("kind") == "url":
                    urls.append(s.data["value"])
                if s.kind == "literal" and s.data.get("kind") == "credential":
                    creds += 1
                if s.kind == "catch":
                    catches += 1
                if s.kind == "message" and "bearer" in (s.data.get("text") or "").lower():
                    auth_hdr = True
        for c in e.classes():
            if (c.extends or "").lower() == "businesseventsbase":
                code_integr.setdefault("business_event", {"kind": "business_event", "protocol": "Business events", "label": "Business event",
                                                          "line": c.line_start, "symbol": c.extends})
        hosts = sorted({urlparse(u).netloc for u in urls if urlparse(u).netloc})
        for kind, it in code_integr.items():
            direction = {"rest": "outbound", "soap": "outbound", "service_bus": "outbound", "email": "outbound", "business_event": "outbound",
                         "external_db": "outbound", "odata": "outbound", "file": "unknown (file read/write)", "dmf": "inbound/outbound",
                         "electronic_reporting": "outbound (document generation)", "recurring_integration": "inbound/outbound"}.get(kind, "unknown")
            dest = ", ".join(hosts) if hosts and kind in ("rest", "soap", "odata") else (
                "business event endpoints (configured at runtime)" if kind == "business_event" else None)
            auth = "credential embedded in code (masked; see XPP-SEC-001)" if creds else ("HTTP Authorization header" if auth_hdr else None)
            err = f"try/catch present ({catches})" if catches else "no exception handling found in this element"
            rows.append(row(e, f"{it.get('label', kind)} in {e.name}", kind, it.get("protocol"), direction, dest, [it.get("symbol")],
                            auth, err, it.get("line"), conf="medium", basis="static_analysis"))
    return rows


def _role(kind: str, target: str, src: Elem | None, meta: dict[str, Any]) -> str:
    tl = target.lower()
    member = (meta.get("member") or "").lower()
    wrapped = [w.lower() for w in meta.get("wrapped_methods") or []]
    if "post" in tl or "formletter" in tl:
        return "posting"
    if member.startswith("validate") or any(w.startswith("validate") for w in wrapped):
        return "validation"
    if src is not None:
        if src.etype == "AxWorkflowTemplate":
            return "workflow"
        if any((c.extends or "").lower() == "businesseventsbase" for c in src.classes()):
            return "business_event"
        if src.etype in ("AxDataEntityView", "AxCompositeDataEntityView"):
            return "data_entity"
        if src.etype == "AxReport":
            return "report"
    if kind in ("table_relation", "field_edt", "delete_action", "table_inherits", "extension_of"):
        return "data_model"
    if kind == "form_datasource":
        return "user_interface"
    if kind in ("select_table", "code_reference", "query_datasource", "view_datasource"):
        return "data_access"
    return "customization"


DECLARED_ROLES = {"AxTable": "data_model", "AxView": "data_model", "AxEdt": "data_model", "AxEnum": "data_model", "AxMap": "data_model",
                  "AxForm": "user_interface", "AxMenuItemDisplay": "user_interface", "AxMenu": "user_interface"}


def _business_processes(run_id: str, elems: list[Elem], refs: list[dict[str, Any]], catalog: ProcessCatalog) -> list[dict[str, Any]]:
    by_path: dict[str, Elem] = {e.path: e for e in elems}
    agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in refs:
        proc = catalog.lookup(r["target_name"])
        if not proc or r["kind"] not in STRONG_REF_KINDS | CODE_REF_KINDS:
            continue
        src = by_path.get(r["path"])
        if src is not None and not src.custom:
            continue
        meta = json.loads(r["metadata_json"]) if r.get("metadata_json") else {}
        comp = r["source_name"].split(".")[0]
        key = (proc, r["source_type"], comp)
        rec = agg.setdefault(key, {"run_id": run_id, "project_id": r["project_id"], "process": proc, "component_type": r["source_type"],
                                   "component_name": comp, "role": _role(r["kind"], r["target_name"], src, meta), "evidence": [],
                                   "strong": False, "static": False})
        rec["evidence"].append({"path": r["path"], "line": r["line"], "reference": r["kind"], "target": r["target_name"]})
        rec["static"] = True
        if r["kind"] in STRONG_REF_KINDS:
            rec["strong"] = True
    if catalog.has_declarations:
        # custom elements that the organisation's process catalog names itself (basis: declared, not code evidence)
        for e in elems:
            if not e.custom or e.info.is_extension:
                continue
            hit = catalog.declared(e.name)
            if not hit:
                continue
            proc, entry = hit
            rec = agg.setdefault((proc, e.etype, e.name), {
                "run_id": run_id, "project_id": e.project_id, "process": proc, "component_type": e.etype, "component_name": e.name,
                "role": DECLARED_ROLES.get(e.etype) or _role("process_catalog", e.name, e, {}), "evidence": [], "strong": False, "static": False})
            rec["evidence"].insert(0, {"path": e.path, "line": e.info.name_line, "reference": "process_catalog", "target": entry})
            rec["strong"] = True
    out = []
    for rec in agg.values():
        ev = rec.pop("evidence")
        strong = rec.pop("strong")
        static = rec.pop("static")
        rec["evidence_json"] = json.dumps(ev[:20])
        rec["confidence"] = "high" if strong else "medium"
        rec["basis"] = "static_analysis" if static else "declared"
        out.append(rec)
    return out


def _insights(ctx, s, elems, models, ext_rows, graph, dep, ovl, integrations, processes, report_rows, label_stats, projects_vs, tooling) -> None:
    by_project: dict[int | None, list[Elem]] = defaultdict(list)
    for e in elems:
        by_project[e.project_id].append(e)

    def add(pid, category, statement, basis, confidence="high", evidence=None):
        s.add(Insight(run_id=ctx.run_id, project_id=pid, category=category, statement=statement, basis=basis, confidence=confidence,
                      evidence_json=json.dumps(evidence or []), source=SOURCE))

    for pid, es in by_project.items():
        types: dict[str, int] = defaultdict(int)
        for e in es:
            types[e.etype] += 1
        pk = sorted({e.package for e in es if e.package})
        top = ", ".join(f"{t} {n}" for t, n in sorted(types.items(), key=lambda x: -x[1])[:8])
        add(pid, "d365_inventory", f"D365 F&O metadata: {len(es)} elements in package(s) {', '.join(pk) or '(unknown)'} ({top}).", "observed",
            evidence=[{"path": es[0].path}])
        ext = [r for r in ext_rows if r["element"].project_id == pid]
        kinds: dict[str, int] = defaultdict(int)
        for r in ext:
            kinds[r["kind"]] += 1
        if ext:
            add(pid, "d365_extensions", "Customisation through extensions: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) + ".", "static_analysis")
    ov = ovl.get("overlay_models") or []
    if ov:
        add(None, "d365_overlayering", f"Overlayering configuration found: customer model(s) in standard packages: {', '.join(ov)}.", "observed")
    else:
        add(None, "d365_overlayering",
            "No overlayering evidence in the metadata (no customer model in a standard package"
            + ("; standard metadata comparison performed)." if ovl.get("standard_metadata_available") else
               "). Element-level overlayering cannot be ruled out without the standard metadata (d365.packages_dir not configured)."),
            "static_analysis", confidence="medium")
    roles, duties, privs = graph["roles"], graph["duties"], graph["privileges"]
    if roles or duties or privs:
        add(None, "d365_security", f"Security metadata: {len(roles)} role(s), {len(duties)} duty(ies), {len(privs)} privilege(s). "
            "Segregation-of-duties results are name-based candidates only; a complete SoD assessment requires business SoD rules "
            "and user-role assignment data, which are not part of a source archive.", "observed")
    if integrations:
        kinds = defaultdict(int)
        for i in integrations:
            kinds[i["kind"]] += 1
        add(None, "d365_integrations", "Integration catalog: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) + ".", "static_analysis")
    procs = sorted({p["process"] for p in processes if p["basis"] != "declared"})
    if procs:
        add(None, "d365_business_processes", "Business processes with implementation evidence (extensions, handlers, relations, data access "
            "on process elements): " + ", ".join(procs) + ".", "hypothesis", confidence="medium")
    declared_only = sorted({p["process"] for p in processes if p["basis"] == "declared"} - set(procs))
    if declared_only:
        add(None, "d365_business_processes", "Business processes with components named only in the organisation's process catalog "
            "(d365.process_catalog_file), without implementation evidence in the code: " + ", ".join(declared_only) + ".", "declared")
    add(None, "d365_limitations", "X++ was analysed by a tokenizer and declaration-level parser with statement pattern detection; "
        "this is not compiler-level semantic analysis. " + ("Microsoft compiler/Best Practice diagnostics were not produced (" + (tooling.get("note") or "tooling unavailable") + ")."
                                                            if not tooling.get("xppc") or not ctx.settings.d365.allow_compiler_runs else ""),
        "observed")
