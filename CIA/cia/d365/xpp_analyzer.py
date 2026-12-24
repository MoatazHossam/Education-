"""Per-file analyzer for X++ source and D365 F&O metadata (runs inside the generic static-analysis workers).

* ``*.xpp``                     -> X++ source parsed directly.
* ``*.xpo`` (AX 2012 export)    -> best-effort SOURCE/ENDSOURCE extraction (legacy, marked partial).
* ``Ax*/<Element>.xml`` with code -> every <Declaration>/<Source> CDATA block is parsed; line numbers are
                                    mapped back to the XML file so evidence points at the real line.
* metadata-only XML               -> architecture components (tables, relations, entities, services ...).

Method labels: "mixed" = declarations parsed structurally (tokenizer + bracket matching) and statements
detected by token patterns; "config" = metadata XML parsed. Never compiler-level semantics.
"""

from __future__ import annotations

from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, ImportRec, LanguageAnalyzer, LanguageResult, SymbolRec
from cia.d365 import MODULE_VERSION
from cia.d365.metadata import parse_descriptor, parse_element, parse_rnrproj
from cia.d365.xpp import BATCH_BASES, CodeUnit, XMethod, extension_target, extract_source_blocks, extract_xpo_blocks, handler_targets, parse_code, shift_unit_lines

CODE_ELEMENT_TYPES = {"AxClass", "AxTable", "AxForm", "AxDataEntityView", "AxView", "AxMap", "AxQuery", "AxReport",
                      "AxCompositeDataEntityView", "AxAggregateDataEntity", "AxTableCollection"}


def _d365_key_fields(properties: dict, indexes: list[dict]) -> set[str]:
    """Best-effort primary-key field set for an AxTable, from its metadata (never the DB engine).

    D365 tables have an implicit RecId surrogate; the *business* key is the index named by the
    PrimaryIndex / ReplacementKey property, else the first alternate-key (unique) index. Returns the
    lowercased field names of that index so the ERD can mark them, or an empty set when none is declared.
    """
    by_name = {str(ix.get("name")): ix for ix in indexes if ix.get("name")}
    for prop in ("PrimaryIndex", "ReplacementKey"):
        ix = by_name.get(properties.get(prop) or "")
        if ix and ix.get("fields"):
            return {str(f).lower() for f in ix["fields"] if f}
    for ix in indexes:
        if ix.get("alternate_key") and ix.get("fields"):
            return {str(f).lower() for f in ix["fields"] if f}
    return set()


def parse_xml_code(text: str, element_type: str | None, element_name: str | None) -> tuple[list[CodeUnit], list[str]]:
    """Parse all X++ blocks of an Ax* XML file (lines mapped to the XML file)."""
    units: list[CodeUnit] = []
    notes: list[str] = []
    blocks = extract_source_blocks(text)
    class_fields: dict[str, str] = {}
    decl_class_name = None
    for b in blocks:
        if b.context == "declaration":
            u = parse_code(b.text, owner=element_name, owner_kind=_owner_kind(element_type))
            shift_unit_lines(u, b.base_line - 1)
            for c in u.classes:
                class_fields.update(c.fields)
                decl_class_name = decl_class_name or c.name
            units.append(u)
    for b in blocks:
        if b.context == "declaration":
            continue
        owner = element_name
        owner_kind = _owner_kind(element_type)
        if b.context == "datasource_method" and b.owner:
            owner, owner_kind = f"{element_name}.{b.owner}", "form_datasource"
        elif b.context == "control_method" and b.owner:
            owner, owner_kind = f"{element_name}.{b.owner}", "form_control"
        elif b.context == "datafield_method" and b.owner:
            owner, owner_kind = f"{element_name}.{b.owner}", "data_field"
        u = parse_code(b.text, owner=owner, owner_kind=owner_kind, class_fields=class_fields)
        shift_unit_lines(u, b.base_line - 1)
        # a method block declares exactly one method; attach the XML method name if parsing found none
        if not u.methods and not u.classes and b.method:
            notes.append(f"method '{b.method}' could not be parsed structurally")
        units.append(u)
    # XML stores each method in its own block: attach element-level methods to the declared class so that
    # class-level analyses (CoC wrappers, data providers, contracts) see them.
    decl = next((c for u in units for c in u.classes), None)
    if decl is not None:
        for u in units:
            keep = []
            for m in u.methods:
                if m.owner_kind in ("class", "table", "form", "data_entity", "view", "map", "query", "report"):
                    decl.methods.append(m)
                else:
                    keep.append(m)
            u.methods = keep
    return units, notes


def _owner_kind(element_type: str | None) -> str:
    return {"AxTable": "table", "AxForm": "form", "AxDataEntityView": "data_entity", "AxView": "view", "AxMap": "map",
            "AxQuery": "query", "AxReport": "report"}.get(element_type or "", "class")


class XppAnalyzer(LanguageAnalyzer):
    name = "cia-xpp"
    version = MODULE_VERSION
    languages = {"X++", "D365 Metadata"}
    default_method = "mixed"
    method_by_language = {"X++": "mixed (structural declarations + statement patterns)", "D365 Metadata": "config (metadata XML)"}

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        fname = task.filename.lower()
        res = LanguageResult(method="mixed")
        if fname.endswith(".xpp"):
            unit = parse_code(text)
            self._from_units(res, [unit], None, None)
            res.metrics["xpp_format"] = "xpp"
            return res
        if fname.endswith(".xpo"):
            etype, ename, blocks = extract_xpo_blocks(text)
            units = []
            for b in blocks:
                u = parse_code(b.text, owner=ename)
                shift_unit_lines(u, b.base_line - 1)
                units.append(u)
            self._from_units(res, units, etype, ename)
            res.partial = True
            res.notes.append("AX 2012 XPO export: legacy format, best-effort extraction")
            res.metrics["xpp_format"] = "xpo"
            return res
        if fname.endswith(".rnrproj"):
            res.method = "config"
            info = parse_rnrproj(text)
            res.metrics.update({"d365_artifact": "VisualStudioProject", "d365_model": info.get("model"), "project_items": len(info.get("items", []))})
            if info.get("parse_error"):
                res.partial = True
                res.notes.append("rnrproj XML could not be parsed: " + info["parse_error"])
            return res
        if "AxModelInfo" in text[:5000]:
            res.method = "config"
            desc = parse_descriptor(text) or {}
            res.metrics.update({"d365_artifact": "ModelDescriptor", "d365_model": desc.get("Name"), "d365_package": desc.get("ModelModule"),
                                "module_references": len(desc.get("ModuleReferences") or [])})
            if desc.get("parse_error"):
                res.partial = True
                res.notes.append("descriptor XML could not be parsed")
            return res
        info = parse_element(text)
        res.metrics["d365_element_type"] = info.element_type
        res.metrics["d365_element"] = info.name
        if info.parse_error:
            res.partial = True
            res.notes.append(info.parse_error)
        self._metadata_components(res, info)
        if info.element_type in CODE_ELEMENT_TYPES and "<![CDATA[" in text:
            units, notes = parse_xml_code(text, info.element_type, info.name)
            res.notes.extend(notes)
            self._from_units(res, units, info.element_type, info.name)
        else:
            res.method = "config"
        return res

    # ------------------------------------------------------------------ helpers
    def _from_units(self, res: LanguageResult, units: list[CodeUnit], etype: str | None, ename: str | None) -> None:
        code = comment = 0
        todo = 0
        errors: list[str] = []
        complexities: list[int] = []
        db_ops: dict[tuple[str, str], dict[str, Any]] = {}
        tts = {"ttsbegin": 0, "ttscommit": 0, "ttsabort": 0}
        catches = empty_catches = 0
        for u in units:
            code += u.code_lines
            comment += u.comment_lines
            todo += u.todo_count
            errors.extend(u.errors)
            for c in u.classes:
                ext = extension_target(c.attributes)
                meta: dict[str, Any] = {"extraction": "structural-tokenizer", "attributes": [a.name for a in c.attributes]}
                if c.extends:
                    meta["extends"] = c.extends
                    res.imports.append(ImportRec(module=c.extends, line=c.line_start, kind="extends"))
                if c.implements:
                    meta["implements"] = c.implements
                if ext:
                    meta["extension_of"] = {"type": ext[0], "name": ext[1], "member": ext[2]}
                    meta["chain_of_command"] = True
                    res.imports.append(ImportRec(module=ext[1], line=c.line_start, kind="extension_of"))
                if any(m.is_delegate for m in c.methods):
                    meta["delegates"] = [m.name for m in c.methods if m.is_delegate]
                res.symbols.append(SymbolRec(kind=c.kind if c.kind == "interface" else "class", name=c.name, line_start=c.line_start,
                                             line_end=c.line_end, qualified_name=c.name, metadata=meta,
                                             length=c.line_end - c.line_start + 1))
                if (c.extends or "").lower() in BATCH_BASES:
                    res.components.append(ComponentRec(kind="background_job", name=c.name, line=c.line_start, detail=f"extends {c.extends}",
                                                       confidence="high", metadata={"framework": "D365 batch / SysOperation"}))
                for m in c.methods:
                    self._method_symbol(res, m, c.name, complexities)
            for m in u.methods:
                self._method_symbol(res, m, m.owner or ename, complexities)
            for m in u.all_methods():
                for s in m.statements:
                    if s.kind in ("select", "update_recordset", "insert_recordset", "delete_from"):
                        table = s.data.get("table") or s.data.get("buffer") or "?"
                        op = ("while select" if s.data.get("is_while") else s.kind)
                        key = (table, op)
                        rec = db_ops.setdefault(key, {"line": s.line, "count": 0, "in_loop": 0})
                        rec["count"] += 1
                        if s.data.get("in_loop"):
                            rec["in_loop"] += 1
                    elif s.kind == "tts":
                        tts[s.data["op"]] += 1
                    elif s.kind == "catch":
                        catches += 1
                        if s.data.get("empty"):
                            empty_catches += 1
            for it in u.integrations:
                kind = "queue" if it["kind"] == "service_bus" else "integration"
                res.components.append(ComponentRec(kind=kind, name=it["label"], line=it["line"], detail=it["symbol"], confidence="medium",
                                                   metadata={"protocol": it["protocol"], "d365_integration_kind": it["kind"], "occurrences": it["count"]}))
        for (table, op), rec in sorted(db_ops.items(), key=lambda x: x[1]["line"]):
            res.components.append(ComponentRec(kind="db_access", name=table, line=rec["line"], detail=op, confidence="high",
                                               metadata={"orm": "X++ data access", "operation": op, "count": rec["count"], "in_loop": rec["in_loop"]}))
        if any(tts.values()):
            res.components.append(ComponentRec(kind="db_access", name="X++ transaction scope", detail="ttsbegin/ttscommit", confidence="high",
                                               metadata=dict(tts)))
        if catches:
            res.components.append(ComponentRec(kind="error_handling", name="X++ exception handling", confidence="high",
                                               metadata={"catch_count": catches, "empty_catch": empty_catches}))
        res.code_lines = code
        res.comment_lines = comment
        res.metrics.update({
            "xpp_classes": sum(len(u.classes) for u in units),
            "xpp_methods": sum(len(u.all_methods()) for u in units),
            "xpp_code_lines": code,
            "todo_count": todo,
            "max_complexity": max(complexities) if complexities else 0,
            "avg_complexity": round(sum(complexities) / len(complexities), 2) if complexities else 0,
            "complexity_method": "keyword_estimate",
        })
        if errors:
            res.partial = True
            res.notes.append("X++ structure issues: " + "; ".join(errors[:5]))

    def _method_symbol(self, res: LanguageResult, m: XMethod, parent: str | None, complexities: list[int]) -> None:
        meta: dict[str, Any] = {"extraction": "structural-tokenizer", "complexity_method": "keyword_estimate"}
        if m.modifiers:
            meta["modifiers"] = m.modifiers
        if m.attributes:
            meta["attributes"] = [a.name for a in m.attributes]
        if m.is_delegate:
            meta["delegate"] = True
        if m.calls_next:
            meta["calls_next"] = True
        handlers = handler_targets(m.attributes)
        if handlers:
            meta["event_handler"] = handlers
        if m.owner_kind != "class":
            meta["owner_kind"] = m.owner_kind
        if m.name.lower() in ("new", "construct"):
            meta["constructor"] = True
        if m.has_body:
            complexities.append(m.complexity)
        res.symbols.append(SymbolRec(kind="method", name=m.name, line_start=m.line_start, line_end=m.line_end,
                                     qualified_name=f"{parent}.{m.name}" if parent else m.name, parent=parent,
                                     complexity=m.complexity if m.has_body else None, length=m.length,
                                     nesting=m.max_nesting if m.has_body else None, params=m.params, metadata=meta))
        if m.is_static and m.name.lower() == "main":
            res.components.append(ComponentRec(kind="entry_point", name=f"{parent}::main", line=m.line_start, confidence="high",
                                               metadata={"framework": "X++ class main (menu item / batch entry)"}))

    def _metadata_components(self, res: LanguageResult, info) -> None:
        et = info.element_type
        line = info.name_line
        if et in ("AxTable",):
            fields = info.details.get("fields", []) or []
            indexes = info.details.get("indexes", []) or []
            res.symbols.append(SymbolRec(kind="table", name=info.name, line_start=line, metadata={"table_group": info.properties.get("TableGroup"),
                                                                                                 "table_type": info.properties.get("TableType")}))
            pk_fields = _d365_key_fields(info.properties, indexes)
            columns = []
            for f in fields[:100]:
                nm = (f.get("name") or "").strip()
                if not nm:
                    continue
                # EDT is the most meaningful X++ type (e.g. CustAccount, AmountMST); fall back to enum then base kind.
                ty = (f.get("edt") or f.get("enum") or f.get("type") or "").strip()
                tag = " (PK)" if nm.lower() in pk_fields else ""
                columns.append(f"{nm} : {ty}{tag}" if ty else f"{nm}{tag}")
            res.components.append(ComponentRec(kind="db_table", name=info.name, line=line, confidence="high",
                                               metadata={"columns": columns, "primary_key": sorted(pk_fields), "fields": len(fields),
                                                         "indexes": len(indexes), "table_group": info.properties.get("TableGroup"),
                                                         "source": "D365 AxTable metadata"}))
            for r in info.details.get("relations", []):
                if r.get("related_table"):
                    res.components.append(ComponentRec(kind="db_relation", name=f"{info.name}->{r['related_table']}", line=line, confidence="high",
                                                       metadata={"from_table": info.name, "to_table": r["related_table"], "relation": r.get("name"),
                                                                 "columns": [c.get("field") for c in r.get("constraints", [])]}))
        elif et in ("AxView",):
            res.symbols.append(SymbolRec(kind="view", name=info.name, line_start=line))
        elif et == "AxEnum":
            res.symbols.append(SymbolRec(kind="enum", name=info.name, line_start=line, metadata={"values": len(info.details.get("values", []))}))
        elif et in ("AxDataEntityView", "AxCompositeDataEntityView", "AxAggregateDataEntity"):
            p = info.properties
            if (p.get("IsPublic") or "").lower() == "yes":
                coll = p.get("PublicCollectionName") or p.get("PublicEntityName") or info.name
                res.components.append(ComponentRec(kind="endpoint", name=f"OData /data/{coll}", line=line, confidence="high",
                                                   metadata={"framework": "D365 OData (public data entity)", "entity": info.name, "path": f"/data/{coll}"}))
            if (p.get("DataManagementEnabled") or "").lower() == "yes":
                res.components.append(ComponentRec(kind="integration", name=f"DMF entity {info.name}", line=line, confidence="high",
                                                   metadata={"protocol": "DMF", "staging_table": p.get("DataManagementStagingTable")}))
        elif et == "AxService":
            for op in info.details.get("operations", []):
                res.components.append(ComponentRec(kind="endpoint", name=f"custom service {info.name}.{op.get('name')}", line=line, confidence="high",
                                                   metadata={"framework": "D365 custom service (SOAP/JSON)", "class": info.properties.get("Class"),
                                                             "operation": op.get("method")}))
        elif et in ("AxSecurityRole", "AxSecurityDuty", "AxSecurityPrivilege"):
            res.components.append(ComponentRec(kind="auth", name=f"{et.replace('AxSecurity', 'Security ')} {info.name}", line=line, confidence="high",
                                               metadata={"framework": "D365 role-based security"}))
        elif et in ("AxForm",):
            res.components.append(ComponentRec(kind="ui_view", name=info.name, line=line, confidence="high",
                                               metadata={"framework": "D365 form", "pattern": info.properties.get("Pattern"),
                                                         "data_sources": [d.get("table") for d in info.details.get("data_sources", [])]}))
        elif et == "AxReport":
            res.components.append(ComponentRec(kind="ui_view", name=f"SSRS report {info.name}", line=line, confidence="high",
                                               metadata={"framework": "D365 SSRS", "datasets": len(info.details.get("datasets", []))}))
        if info.is_extension:
            res.symbols.append(SymbolRec(kind="module", name=info.name, line_start=line,
                                         metadata={"extension_of": {"type": info.target_type, "name": info.extends_target}, "element_type": et}))
