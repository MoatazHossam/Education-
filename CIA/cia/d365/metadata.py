"""D365 F&O metadata XML parsers.

Tolerant of layout variations between platform versions: namespaces are ignored, every property is
optional, unknown Ax* element types are still inventoried (generic properties only). XML is parsed with
defusedxml (no external entities, no entity expansion bombs).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as DET

MAX_XML_BYTES = 48 * 1024 * 1024
XSI_TYPE = "type"

TEMP_TABLE_TYPES = {"tempdb", "inmemory", "temporary"}
FINANCIAL_HINTS = ("ledger", "journal", "vendtrans", "custtrans", "banktrans", "generaljournal", "invoice", "payment", "tax", "asset", "budget")


def strip_ns(tag: str) -> str:
    if not isinstance(tag, str):
        return ""
    tag = tag.split("}", 1)[-1] if "}" in tag else tag
    return tag.split(":", 1)[-1] if ":" in tag else tag


def child(el, name: str):
    for c in list(el):
        if strip_ns(c.tag) == name:
            return c
    return None


def children(el, name: str) -> list:
    return [c for c in list(el) if strip_ns(c.tag) == name]


def text_of(el, name: str) -> str | None:
    c = child(el, name)
    if c is not None and c.text is not None:
        t = c.text.strip()
        return t or None
    return None


def xsi_type(el) -> str | None:
    for k, v in el.attrib.items():
        if strip_ns(k) == XSI_TYPE:
            return v
    return None


def items(el, container: str) -> list:
    """Child elements of <container> (namespace-agnostic)."""
    c = child(el, container)
    return list(c) if c is not None else []


def _yes(v: str | None) -> bool:
    return (v or "").strip().lower() in ("yes", "true", "1")


@dataclass
class ElementInfo:
    element_type: str
    name: str
    is_extension: bool = False
    extends_target: str | None = None  # base element of an extension; superclass of a class (from code)
    target_type: str | None = None  # type of the extended element
    properties: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    refs: list[tuple[str, str, str, dict[str, Any]]] = field(default_factory=list)  # (target_type, target, kind, meta)
    name_line: int | None = None
    parse_error: str | None = None
    # top-level metadata properties requested by organisational rules (lower-case name -> text); not persisted
    top_properties: dict[str, str] = field(default_factory=dict)


EXTENSION_BASE = {
    "AxTableExtension": "AxTable",
    "AxFormExtension": "AxForm",
    "AxDataEntityViewExtension": "AxDataEntityView",
    "AxEnumExtension": "AxEnum",
    "AxEdtExtension": "AxEdt",
    "AxQuerySimpleExtension": "AxQuery",
    "AxQueryExtension": "AxQuery",
    "AxViewExtension": "AxView",
    "AxMapExtension": "AxMap",
    "AxMenuExtension": "AxMenu",
    "AxMenuItemDisplayExtension": "AxMenuItemDisplay",
    "AxMenuItemActionExtension": "AxMenuItemAction",
    "AxMenuItemOutputExtension": "AxMenuItemOutput",
    "AxSecurityRoleExtension": "AxSecurityRole",
    "AxSecurityDutyExtension": "AxSecurityDuty",
    "AxSecurityPrivilegeExtension": "AxSecurityPrivilege",
    "AxWorkflowTemplateExtension": "AxWorkflowTemplate",
    "AxReportExtension": "AxReport",
    "AxTileExtension": "AxTile",
}
MENU_ITEM_TYPES = {"AxMenuItemDisplay": "Display", "AxMenuItemAction": "Action", "AxMenuItemOutput": "Output"}
DEFAULT_MENUITEM_OBJECT = {"AxMenuItemDisplay": "AxForm", "AxMenuItemAction": "AxClass", "AxMenuItemOutput": "AxReport"}
OBJECT_TYPE_MAP = {"form": "AxForm", "class": "AxClass", "ssrsreport": "AxReport", "query": "AxQuery", "report": "AxReport",
                   "table": "AxTable", "dataentity": "AxDataEntityView"}
ENTRYPOINT_TYPE_MAP = {
    "menuitemdisplay": "AxMenuItemDisplay", "menuitemaction": "AxMenuItemAction", "menuitemoutput": "AxMenuItemOutput",
    "serviceoperation": "AxServiceOperation", "webcontent": "AxWebContent", "dataentity": "AxDataEntityView",
}


def read_xml_text(path: Path) -> str:
    size = path.stat().st_size
    if size > MAX_XML_BYTES:
        raise ValueError(f"metadata file larger than {MAX_XML_BYTES} bytes")
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>")


def _xml_bytes(xml_text: str) -> bytes:
    """UTF-8 bytes without the XML declaration (the text is already decoded, e.g. from UTF-16)."""
    return _XML_DECL_RE.sub("", xml_text.lstrip("\ufeff"), count=1).encode("utf-8")


def _line_of(text: str, needle: str) -> int | None:
    idx = text.find(needle)
    if idx < 0:
        return None
    return text.count("\n", 0, idx) + 1


def parse_element(xml_text: str, folder: str | None = None, wanted_properties: set[str] | None = None) -> ElementInfo:
    """Parse one Ax* element XML. Never raises: errors are reported in ``parse_error``.

    ``wanted_properties`` (lower-case names) are additionally read from the element's top-level children into
    ``info.top_properties`` - used by organisational ``metadata_property`` rules."""
    try:
        root = DET.fromstring(_xml_bytes(xml_text))
    except Exception as exc:  # malformed XML, forbidden constructs
        m = re.search(r"<(Ax\w+)[\s>]", xml_text)
        etype = m.group(1) if m else (folder or "Unknown")
        nm = re.search(r"<Name>([^<]{1,200})</Name>", xml_text)
        info = ElementInfo(element_type=etype, name=nm.group(1).strip() if nm else "(unparsed)")
        info.parse_error = f"XML parse error: {type(exc).__name__}: {str(exc)[:200]}"
        return info
    etype = strip_ns(root.tag)
    name = text_of(root, "Name") or "(unnamed)"
    info = ElementInfo(element_type=etype, name=name)
    info.name_line = _line_of(xml_text, f"<Name>{name}</Name>")
    if wanted_properties:
        for child in root:
            tag = strip_ns(child.tag) if isinstance(child.tag, str) else ""
            if tag.lower() in wanted_properties and len(child) == 0 and child.text and child.text.strip():
                info.top_properties[tag.lower()] = child.text.strip()[:1000]
    label = text_of(root, "Label")
    if label:
        info.properties["Label"] = label
    if etype in EXTENSION_BASE:
        info.is_extension = True
        info.target_type = EXTENSION_BASE[etype]
        info.extends_target = name.split(".", 1)[0]
        info.refs.append((info.target_type, info.extends_target, "extension_of", {}))
    try:
        parser = _PARSERS.get(etype)
        if parser is None and etype.endswith("Extension"):
            parser = _parse_generic_extension
        if parser is not None:
            parser(root, info)
    except Exception as exc:  # defensive: layout variations must not abort the run
        info.parse_error = f"metadata details incomplete: {type(exc).__name__}: {str(exc)[:200]}"
    return info


# ------------------------------------------------------------------------------ parsers


def _parse_class(root, info: ElementInfo) -> None:
    for k in ("IsExtensionOf",):
        v = text_of(root, k)
        if v:
            info.properties[k] = v


def _table_fields(root, info: ElementInfo, container: str = "Fields") -> list[dict[str, Any]]:
    out = []
    for f in items(root, container):
        fname = text_of(f, "Name")
        if not fname:
            continue
        ftype = (xsi_type(f) or "").replace("AxTableField", "") or None
        edt = text_of(f, "ExtendedDataType")
        enum = text_of(f, "EnumType")
        rec = {"name": fname, "type": ftype, "edt": edt, "enum": enum, "mandatory": _yes(text_of(f, "Mandatory")),
               "label": text_of(f, "Label"), "string_size": text_of(f, "StringSize")}
        out.append(rec)
        if edt:
            info.refs.append(("AxEdt", edt, "field_edt", {"field": fname}))
        if enum:
            info.refs.append(("AxEnum", enum, "field_enum", {"field": fname}))
    return out


def _relations(root, info: ElementInfo) -> list[dict[str, Any]]:
    out = []
    for r in items(root, "Relations"):
        rname = text_of(r, "Name")
        related = text_of(r, "RelatedTable") or text_of(r, "Table")
        cons = []
        for c in items(r, "Constraints"):
            cons.append({"field": text_of(c, "Field"), "related_field": text_of(c, "RelatedField"),
                         "type": (xsi_type(c) or "").replace("AxTableRelationConstraint", "") or None,
                         "value": text_of(c, "Value")})
        rec = {"name": rname, "related_table": related, "cardinality": text_of(r, "Cardinality"),
               "related_cardinality": text_of(r, "RelatedTableCardinality"), "relationship_type": text_of(r, "RelationshipType"),
               "kind": (xsi_type(r) or "").replace("AxTableRelation", "") or None, "constraints": cons}
        out.append(rec)
        if related:
            info.refs.append(("AxTable", related, "table_relation", {"relation": rname, "fields": [c["field"] for c in cons if c["field"]]}))
    return out


def _indexes(root) -> list[dict[str, Any]]:
    out = []
    for ix in items(root, "Indexes"):
        iname = text_of(ix, "Name")
        flds = [text_of(f, "DataField") for f in items(ix, "Fields")]
        out.append({"name": iname, "fields": [f for f in flds if f], "alternate_key": _yes(text_of(ix, "AlternateKey")),
                    "allow_duplicates": _yes(text_of(ix, "AllowDuplicates")), "enabled": not (text_of(ix, "Enabled") or "").lower() == "no"})
    return out


def _parse_table(root, info: ElementInfo) -> None:
    props = {}
    for k in ("TableGroup", "CacheLookup", "SaveDataPerCompany", "ClusteredIndex", "PrimaryIndex", "ReplacementKey", "TableType",
              "CreatedBy", "ModifiedDateTime", "TitleField1", "TitleField2", "SupportInheritance", "Extends", "ValidTimeStateFieldType",
              "IsObsolete", "TableContents", "DeveloperDocumentation", "ConfigurationKey", "Visible", "CreateRecIdIndex"):
        v = text_of(root, k)
        if v is not None:
            props[k] = v
    info.properties.update(props)
    info.details["fields"] = _table_fields(root, info)
    info.details["relations"] = _relations(root, info)
    info.details["indexes"] = _indexes(root)
    das = []
    for d in items(root, "DeleteActions"):
        tbl = text_of(d, "Table") or text_of(d, "Name")
        das.append({"table": tbl, "action": text_of(d, "DeleteAction"), "relation": text_of(d, "Relation")})
        if tbl:
            info.refs.append(("AxTable", tbl, "delete_action", {"action": text_of(d, "DeleteAction")}))
    info.details["delete_actions"] = das
    info.details["field_groups"] = [text_of(g, "Name") for g in items(root, "FieldGroups") if text_of(g, "Name")]
    if props.get("Extends"):
        info.refs.append(("AxTable", props["Extends"], "table_inherits", {}))
    if props.get("TableType", "").lower() in TEMP_TABLE_TYPES:
        info.details["is_temporary"] = True


def _parse_table_extension(root, info: ElementInfo) -> None:
    info.details["fields"] = _table_fields(root, info)
    info.details["relations"] = _relations(root, info)
    info.details["indexes"] = _indexes(root)
    mods = []
    for pm in items(root, "PropertyModifications"):
        mods.append({"name": text_of(pm, "Name"), "value": text_of(pm, "Value")})
    info.details["property_modifications"] = mods
    info.details["field_modifications"] = [text_of(f, "Name") for f in items(root, "FieldModifications") if text_of(f, "Name")]


def _walk_controls(el, out: list[dict[str, Any]], info: ElementInfo, depth: int = 0) -> None:
    for c in items(el, "Controls"):
        ctype = text_of(c, "Type") or (xsi_type(c) or "").replace("AxFormControl", "").replace("Control", "")
        rec = {"name": text_of(c, "Name"), "type": ctype, "depth": depth}
        mi = text_of(c, "MenuItemName")
        if mi:
            mtype = (text_of(c, "MenuItemType") or "Display").lower()
            target = {"display": "AxMenuItemDisplay", "action": "AxMenuItemAction", "output": "AxMenuItemOutput"}.get(mtype, "AxMenuItemDisplay")
            rec["menu_item"] = mi
            info.refs.append((target, mi, "form_menuitem", {"control": rec["name"]}))
        ds = text_of(c, "DataSource")
        if ds:
            rec["data_source"] = ds
        out.append(rec)
        if depth < 30:
            _walk_controls(c, out, info, depth + 1)
        fc = child(c, "FormControl")
        if fc is not None and depth < 30:
            _walk_controls(fc, out, info, depth + 1)


def _parse_form(root, info: ElementInfo) -> None:
    dss = []
    for d in items(root, "DataSources"):
        tbl = text_of(d, "Table")
        rec = {"name": text_of(d, "Name"), "table": tbl, "join_source": text_of(d, "JoinSource"), "link_type": text_of(d, "LinkType"),
               "allow_edit": text_of(d, "AllowEdit"), "allow_create": text_of(d, "AllowCreate"), "allow_delete": text_of(d, "AllowDelete")}
        dss.append(rec)
        if tbl:
            info.refs.append(("AxTable", tbl, "form_datasource", {"datasource": rec["name"], "join_source": rec["join_source"]}))
    info.details["data_sources"] = dss
    design = child(root, "Design")
    controls: list[dict[str, Any]] = []
    if design is not None:
        info.properties["Pattern"] = text_of(design, "Pattern")
        info.properties["Caption"] = text_of(design, "Caption")
        _walk_controls(design, controls, info)
    info.details["controls_count"] = len(controls)
    info.details["controls_by_type"] = _count([c.get("type") or "?" for c in controls])
    info.details["menu_items"] = sorted({c["menu_item"] for c in controls if c.get("menu_item")})
    src = child(root, "SourceCode")
    if src is not None:
        methods = [text_of(m, "Name") for m in items(src, "Methods")]
        info.details["form_methods"] = [m for m in methods if m]
        ds_methods = {}
        for d in items(src, "DataSources"):
            dn = text_of(d, "Name")
            ms = [text_of(m, "Name") for m in items(d, "Methods")]
            if dn:
                ds_methods[dn] = [m for m in ms if m]
        info.details["datasource_methods"] = ds_methods


def _parse_form_extension(root, info: ElementInfo) -> None:
    ctrls = []
    for c in items(root, "Controls"):
        ctrls.append({"name": text_of(c, "Name"), "parent": text_of(c, "Parent")})
    info.details["added_controls"] = ctrls
    dss = []
    for d in items(root, "DataSources"):
        tbl = text_of(d, "Table")
        dss.append({"name": text_of(d, "Name"), "table": tbl})
        if tbl:
            info.refs.append(("AxTable", tbl, "form_datasource", {"datasource": text_of(d, "Name")}))
    info.details["added_data_sources"] = dss
    info.details["data_source_references"] = [text_of(d, "Name") for d in items(root, "DataSourceReferences") if text_of(d, "Name")]


def _query_datasources(container, info: ElementInfo, kind: str, out: list[dict[str, Any]], depth: int = 0) -> None:
    for d in list(container):
        tag = strip_ns(d.tag)
        if "DataSource" not in tag:
            continue
        tbl = text_of(d, "Table")
        rec = {"name": text_of(d, "Name"), "table": tbl, "depth": depth, "join_mode": text_of(d, "JoinMode"),
               "fetch_mode": text_of(d, "FetchMode"), "dynamic_fields": text_of(d, "DynamicFields"),
               "ranges": [text_of(r, "Field") or text_of(r, "Name") for r in items(d, "Ranges")],
               "fields": [text_of(f, "Field") or text_of(f, "Name") for f in items(d, "Fields")]}
        out.append(rec)
        if tbl:
            info.refs.append(("AxTable", tbl, kind, {"datasource": rec["name"], "depth": depth}))
        sub = child(d, "DataSources")
        if sub is not None and depth < 20:
            _query_datasources(sub, info, kind, out, depth + 1)


def _parse_query(root, info: ElementInfo) -> None:
    out: list[dict[str, Any]] = []
    ds = child(root, "DataSources")
    if ds is not None:
        _query_datasources(ds, info, "query_datasource", out)
    info.details["data_sources"] = out


def _parse_view(root, info: ElementInfo) -> None:
    out: list[dict[str, Any]] = []
    vm = child(root, "ViewMetadata")
    if vm is not None and child(vm, "DataSources") is not None:
        _query_datasources(child(vm, "DataSources"), info, "view_datasource", out)
    q = text_of(root, "Query")
    if q:
        info.refs.append(("AxQuery", q, "view_query", {}))
    info.details["data_sources"] = out
    info.details["fields"] = [{"name": text_of(f, "Name"), "data_source": text_of(f, "DataSource"), "data_field": text_of(f, "DataField")}
                              for f in items(root, "Fields") if text_of(f, "Name")]


def _parse_entity(root, info: ElementInfo) -> None:
    for k in ("IsPublic", "PublicEntityName", "PublicCollectionName", "DataManagementEnabled", "DataManagementStagingTable",
              "EntityCategory", "PrimaryKey", "IsReadOnly", "SupportsSetBasedSqlOperations", "PrimaryCompanyContext",
              "IsObsolete", "DataManagementEntityName", "Visible"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v
    fields = []
    for f in items(root, "Fields"):
        fields.append({"name": text_of(f, "Name"), "data_source": text_of(f, "DataSource"), "data_field": text_of(f, "DataField"),
                       "mapped": "Mapped" in (xsi_type(f) or "") or bool(text_of(f, "DataField")),
                       "is_computed": "Computed" in (xsi_type(f) or ""), "mandatory": _yes(text_of(f, "Mandatory"))})
    info.details["fields"] = [f for f in fields if f["name"]]
    keys = []
    for k in items(root, "Keys"):
        keys.append({"name": text_of(k, "Name"), "fields": [text_of(f, "DataField") for f in items(k, "Fields") if text_of(f, "DataField")]})
    info.details["keys"] = keys
    out: list[dict[str, Any]] = []
    vm = child(root, "ViewMetadata")
    if vm is not None and child(vm, "DataSources") is not None:
        _query_datasources(child(vm, "DataSources"), info, "entity_datasource", out)
    info.details["data_sources"] = out
    staging = info.properties.get("DataManagementStagingTable")
    if staging:
        info.refs.append(("AxTable", staging, "entity_staging", {}))


def _parse_edt(root, info: ElementInfo) -> None:
    info.properties["BaseType"] = (xsi_type(root) or "").replace("AxEdt", "") or None
    for k in ("Extends", "StringSize", "EnumType", "ReferenceTable", "DisplayLength", "Alignment"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v
    if info.properties.get("Extends"):
        info.refs.append(("AxEdt", info.properties["Extends"], "edt_extends", {}))
    if info.properties.get("EnumType"):
        info.refs.append(("AxEnum", info.properties["EnumType"], "edt_enum", {}))
    if info.properties.get("ReferenceTable"):
        info.refs.append(("AxTable", info.properties["ReferenceTable"], "edt_reference_table", {}))


def _parse_enum(root, info: ElementInfo) -> None:
    vals = [{"name": text_of(v, "Name"), "value": text_of(v, "Value"), "label": text_of(v, "Label")} for v in items(root, "EnumValues")]
    info.details["values"] = [v for v in vals if v["name"]]
    for k in ("IsExtensible", "UseEnumValue", "ConfigurationKey"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v


def _parse_generic_extension(root, info: ElementInfo) -> None:
    if info.element_type == "AxEnumExtension":
        info.details["values"] = [text_of(v, "Name") for v in items(root, "EnumValues") if text_of(v, "Name")]
    if info.element_type in ("AxSecurityRoleExtension", "AxSecurityDutyExtension"):
        _security_children(root, info)
    if info.element_type == "AxDataEntityViewExtension":
        info.details["fields"] = [text_of(f, "Name") for f in items(root, "Fields") if text_of(f, "Name")]
    info.details["property_modifications"] = [{"name": text_of(p, "Name"), "value": text_of(p, "Value")} for p in items(root, "PropertyModifications")]


def _parse_menu_item(root, info: ElementInfo) -> None:
    obj = text_of(root, "Object")
    otype = text_of(root, "ObjectType")
    target_type = OBJECT_TYPE_MAP.get((otype or "").lower()) if otype else DEFAULT_MENUITEM_OBJECT.get(info.element_type)
    info.properties.update({"Object": obj, "ObjectType": otype or ("(default) " + (target_type or "?")), "MenuItemType": MENU_ITEM_TYPES.get(info.element_type)})
    for k in ("LinkedPermissionType", "LinkedPermissionObject", "NeededAccessLevel", "OpenMode", "EnumTypeParameter", "Parameters", "ConfigurationKey"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v
    if obj and target_type:
        info.refs.append((target_type, obj, "menuitem_object", {}))


def _parse_menu(root, info: ElementInfo) -> None:
    found = []

    def walk(el, depth=0):
        for e in items(el, "Elements"):
            mi = text_of(e, "MenuItemName")
            if mi:
                mtype = (text_of(e, "MenuItemType") or "Display").lower()
                target = {"display": "AxMenuItemDisplay", "action": "AxMenuItemAction", "output": "AxMenuItemOutput"}.get(mtype, "AxMenuItemDisplay")
                found.append(mi)
                info.refs.append((target, mi, "menu_menuitem", {}))
            if depth < 20:
                walk(e, depth + 1)

    walk(root)
    info.details["menu_items"] = found


def _grant(el) -> dict[str, str]:
    g = child(el, "Grant")
    if g is None:
        return {}
    return {strip_ns(c.tag): (c.text or "").strip() for c in list(g) if (c.text or "").strip()}


def _security_children(root, info: ElementInfo) -> None:
    duties = [text_of(d, "Name") for d in items(root, "Duties") if text_of(d, "Name")]
    privs = [text_of(p, "Name") for p in items(root, "Privileges") if text_of(p, "Name")]
    subroles = [text_of(r, "Name") for r in items(root, "SubRoles") if text_of(r, "Name")]
    info.details["duties"] = duties
    info.details["privileges"] = privs
    info.details["sub_roles"] = subroles
    src_kind = "role" if "Role" in info.element_type else "duty"
    for d in duties:
        info.refs.append(("AxSecurityDuty", d, f"{src_kind}_duty", {}))
    for p in privs:
        info.refs.append(("AxSecurityPrivilege", p, f"{src_kind}_privilege", {}))
    for r in subroles:
        info.refs.append(("AxSecurityRole", r, "role_subrole", {}))


def _parse_role(root, info: ElementInfo) -> None:
    _security_children(root, info)
    for k in ("Description", "ContextString", "UserLicenseType"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v
    info.details["direct_permissions"] = _permissions(root, info)


def _parse_duty(root, info: ElementInfo) -> None:
    _security_children(root, info)


def _permissions(root, info: ElementInfo) -> list[dict[str, Any]]:
    out = []
    containers = {
        "EntryPoints": "privilege_entrypoint",
        "DataEntityPermissions": "privilege_data_entity",
        "DirectAccessPermissions": "privilege_table",
        "TablePermissions": "privilege_table",
    }
    for cont, kind in containers.items():
        for ep in items(root, cont):
            obj = text_of(ep, "ObjectName") or text_of(ep, "Name") or text_of(ep, "Table")
            otype = text_of(ep, "ObjectType")
            if kind == "privilege_entrypoint":
                ttype = ENTRYPOINT_TYPE_MAP.get((otype or "").lower(), "AxMenuItemDisplay")
            elif kind == "privilege_data_entity":
                ttype = "AxDataEntityView"
            else:
                ttype = "AxTable"
            grant = _grant(ep)
            rec = {"container": cont, "object": obj, "object_type": otype, "target_type": ttype, "grant": grant,
                   "child_name": text_of(ep, "ObjectChildName")}
            out.append(rec)
            if obj:
                info.refs.append((ttype, obj, kind, {"grant": grant, "object_type": otype, "child": rec["child_name"]}))
    return out


def _parse_privilege(root, info: ElementInfo) -> None:
    info.details["permissions"] = _permissions(root, info)
    for k in ("Description", "Label"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v


def _parse_report(root, info: ElementInfo) -> None:
    datasets = []
    for ds in items(root, "DataSets"):
        q = text_of(ds, "Query")
        dtype = text_of(ds, "DataSourceType")
        rec = {"name": text_of(ds, "Name"), "type": dtype, "query": (q or "")[:300],
               "fields": len(items(ds, "Fields"))}
        if q and dtype and "provider" in dtype.lower():
            m = re.search(r"FROM\s+([A-Za-z_]\w*)\.([A-Za-z_]\w*)", q, re.I)
            if m:
                rec["dp_class"], rec["temp_table"] = m.group(1), m.group(2)
                info.refs.append(("AxClass", m.group(1), "report_dp", {"dataset": rec["name"]}))
                info.refs.append(("AxTable", m.group(2), "report_temp_table", {"dataset": rec["name"]}))
        elif q and dtype and dtype.lower() == "query":
            m = re.search(r"FROM\s+([A-Za-z_]\w*)", q, re.I)
            if m:
                rec["query_object"] = m.group(1)
                info.refs.append(("AxQuery", m.group(1), "report_query", {"dataset": rec["name"]}))
        datasets.append(rec)
    info.details["datasets"] = datasets
    params = []
    for grp in [child(root, "DefaultParameterGroup")] + items(root, "ParameterGroups"):
        if grp is None:
            continue
        for p in items(grp, "ReportParameterBases"):
            nm = text_of(p, "Name")
            if nm:
                params.append({"name": nm, "type": text_of(p, "DataType"), "allow_blank": text_of(p, "AllowBlank"),
                               "nullable": text_of(p, "Nullable"), "default": text_of(p, "DefaultValue")})
    info.details["parameters"] = params
    designs = []
    for d in items(root, "Designs"):
        txt = text_of(d, "Text") or ""
        designs.append({"name": text_of(d, "Name"), "type": (xsi_type(d) or "").replace("AxReport", ""), "rdl_bytes": len(txt),
                        "expressions": txt.count("=Fields!") + txt.count("=Parameters!"), "has_rdl": "<Report" in txt})
    info.details["designs"] = designs


def _parse_workflow(root, info: ElementInfo) -> None:
    for k in ("Category", "Document", "DocumentMenuItem", "Module", "AssociationType", "SubmitToWorkflowMenuItem",
              "CancelMenuItem", "ResubmitMenuItem", "DocumentWebMenuItem", "ApprovalOutcomes", "WorkflowTemplate"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v
    if info.properties.get("Document"):
        info.refs.append(("AxClass", info.properties["Document"], "workflow_document", {}))
    if info.properties.get("Category"):
        info.refs.append(("AxWorkflowCategory", info.properties["Category"], "workflow_category", {}))
    els = []
    for e in items(root, "SupportedElements"):
        nm = text_of(e, "ElementName") or text_of(e, "Name")
        if nm:
            els.append(nm)
            info.refs.append(("AxWorkflowApproval", nm, "workflow_element", {}))
    info.details["supported_elements"] = els


def _parse_service(root, info: ElementInfo) -> None:
    cls = text_of(root, "Class")
    info.properties["Class"] = cls
    for k in ("ExternalName", "Namespace"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v
    ops = []
    for op in items(root, "ServiceOperations"):
        ops.append({"name": text_of(op, "Name"), "method": text_of(op, "MethodName") or text_of(op, "Name")})
    info.details["operations"] = ops
    if cls:
        info.refs.append(("AxClass", cls, "service_class", {"operations": [o["method"] for o in ops]}))


def _parse_service_group(root, info: ElementInfo) -> None:
    info.properties["AutoDeploy"] = text_of(root, "AutoDeploy")
    svcs = []
    for s in items(root, "Services"):
        svc = text_of(s, "Service") or text_of(s, "Name")
        if svc:
            svcs.append(svc)
            info.refs.append(("AxService", svc, "servicegroup_service", {}))
    info.details["services"] = svcs


def _parse_label_file(root, info: ElementInfo) -> None:
    for k in ("LabelFileId", "Language", "RelativeUriInModelStore"):
        v = text_of(root, k)
        if v is not None:
            info.properties[k] = v


_PARSERS = {
    "AxClass": _parse_class,
    "AxTable": _parse_table,
    "AxTableExtension": _parse_table_extension,
    "AxForm": _parse_form,
    "AxFormExtension": _parse_form_extension,
    "AxQuery": _parse_query,
    "AxView": _parse_view,
    "AxDataEntityView": _parse_entity,
    "AxCompositeDataEntityView": _parse_entity,
    "AxAggregateDataEntity": _parse_entity,
    "AxEdt": _parse_edt,
    "AxEnum": _parse_enum,
    "AxMenuItemDisplay": _parse_menu_item,
    "AxMenuItemAction": _parse_menu_item,
    "AxMenuItemOutput": _parse_menu_item,
    "AxMenu": _parse_menu,
    "AxMenuExtension": _parse_menu,
    "AxSecurityRole": _parse_role,
    "AxSecurityRoleExtension": _parse_role,
    "AxSecurityDuty": _parse_duty,
    "AxSecurityDutyExtension": _parse_duty,
    "AxSecurityPrivilege": _parse_privilege,
    "AxReport": _parse_report,
    "AxWorkflowTemplate": _parse_workflow,
    "AxWorkflowApproval": _parse_workflow,
    "AxWorkflowTask": _parse_workflow,
    "AxWorkflowCategory": _parse_workflow,
    "AxService": _parse_service,
    "AxServiceGroup": _parse_service_group,
    "AxLabelFile": _parse_label_file,
}


def _count(values: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


# --------------------------------------------------------------------------- descriptors etc.


def parse_descriptor(xml_text: str) -> dict[str, Any] | None:
    """AxModelInfo descriptor. Returns None when the XML is not a model descriptor."""
    if "AxModelInfo" not in xml_text[:5000]:
        return None
    try:
        root = DET.fromstring(_xml_bytes(xml_text))
    except Exception as exc:
        return {"parse_error": str(exc)[:200]}
    info: dict[str, Any] = {}
    for k in ("Name", "DisplayName", "Publisher", "Layer", "VersionMajor", "VersionMinor", "VersionBuild", "VersionRevision",
              "Id", "Description", "ModelModule", "Customization", "Locked"):
        v = text_of(root, k)
        if v is not None:
            info[k] = v
    refs = []
    mr = child(root, "ModuleReferences")
    if mr is not None:
        refs = [c.text.strip() for c in list(mr) if c.text and c.text.strip()]
    info["ModuleReferences"] = refs
    if all(k in info for k in ("VersionMajor", "VersionMinor", "VersionBuild", "VersionRevision")):
        info["Version"] = f"{info['VersionMajor']}.{info['VersionMinor']}.{info['VersionBuild']}.{info['VersionRevision']}"
    return info


MAX_SUPPRESSIONS_PER_FILE = 5000
_SUPPRESSION_FIELDS = {  # output key -> candidate child names (Microsoft documents the file, not every field name)
    "diagnostic_type": ("DiagnosticType", "Type"),
    "severity": ("Severity",),
    "rule": ("Moniker", "Code", "Rule", "RuleId", "Id"),
    "path": ("Path", "ElementPath", "Element", "Location"),
    "justification": ("Justification", "Comment", "Reason"),
}


def is_support_file(info: "ElementInfo") -> bool:
    """XML in an Ax* metadata folder that is not an application element (its root is not Ax*): for example the Best Practice
    suppression list (IgnoreDiagnostics) in AxIgnoreDiagnosticList. Such files are configuration, not elements."""
    return not info.parse_error and not info.element_type.startswith("Ax")


def parse_bp_suppressions(xml_text: str) -> dict[str, Any]:
    """Best Practice suppression list (root IgnoreDiagnostics, entries <Diagnostic> under <Items>).

    The documented structure is root IgnoreDiagnostics with a Name and an Items collection of Diagnostic entries; the field names
    inside an entry are read tolerantly (every leaf child is kept, known names are mapped). Never raises."""
    try:
        root = DET.fromstring(_xml_bytes(xml_text))
    except Exception as exc:
        return {"name": None, "entries": [], "parse_error": str(exc)[:200]}
    entries_el = [el for el in root.iter() if strip_ns(el.tag) == "Diagnostic"]
    if not entries_el:
        entries_el = items(root, "Items")
    entries = []
    for el in entries_el[:MAX_SUPPRESSIONS_PER_FILE]:
        leaves = {strip_ns(c.tag): (c.text or "").strip() for c in el.iter() if c is not el and len(c) == 0 and (c.text or "").strip()}
        row: dict[str, Any] = {k: next((leaves[n][:500] for n in names if leaves.get(n)), None) for k, names in _SUPPRESSION_FIELDS.items()}
        row["fields"] = {k: v[:200] for k, v in list(leaves.items())[:20]}
        entries.append(row)
    return {"name": text_of(root, "Name"), "entries": entries, "truncated": len(entries_el) > MAX_SUPPRESSIONS_PER_FILE, "total": len(entries_el)}


LAYER_NAMES = {"0": "sys", "1": "syp", "2": "gls", "3": "glp", "4": "fpk", "5": "fpp", "6": "sln", "7": "slp", "8": "isv",
               "9": "isp", "10": "var", "11": "vap", "12": "cus", "13": "cup", "14": "usr", "15": "usp"}


def parse_rnrproj(xml_text: str) -> dict[str, Any]:
    out: dict[str, Any] = {"items": [], "project_references": []}
    try:
        root = DET.fromstring(_xml_bytes(xml_text))
    except Exception as exc:
        out["parse_error"] = str(exc)[:200]
        return out
    for el in root.iter():
        tag = strip_ns(el.tag)
        if tag == "Model" and el.text and "model" not in out:
            out["model"] = el.text.strip()
        elif tag == "Name" and el.text and "name" not in out and strip_ns(getattr(el, "tag", "")) == "Name":
            pass
        elif tag == "Content" and el.get("Include"):
            inc = el.get("Include").replace("\\", "/")
            parts = inc.split("/")
            out["items"].append({"type": parts[0] if len(parts) > 1 else None, "name": parts[-1]})
        elif tag == "ProjectReference" and el.get("Include"):
            out["project_references"].append(el.get("Include").replace("\\", "/"))
    for pg in [e for e in root.iter() if strip_ns(e.tag) == "PropertyGroup"]:
        nm = text_of(pg, "Name")
        if nm and "name" not in out:
            out["name"] = nm
    return out


def parse_label_txt(text: str) -> dict[str, Any]:
    ids = 0
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(";"):
            continue
        if "=" in s and not line.startswith((" ", "\t")):
            ids += 1
    return {"label_count": ids}
