"""D365 metadata XML parsing tests (synthetic metadata only)."""

from __future__ import annotations

from pathlib import Path

from cia.d365.metadata import parse_descriptor, parse_element, parse_label_txt, parse_rnrproj
from cia.d365.sample import write_synthetic_d365_repo


def _repo(tmp_path: Path) -> Path:
    return write_synthetic_d365_repo(tmp_path / "repo")


def _el(repo: Path, rel: str):
    return parse_element((repo / "Metadata/CIAXCore/CIAXCore" / rel).read_text(encoding="utf-8"))


def test_table_metadata(tmp_path: Path):
    repo = _repo(tmp_path)
    t = _el(repo, "AxTable/CIAXCustomerRating.xml")
    assert t.element_type == "AxTable" and t.name == "CIAXCustomerRating" and not t.parse_error
    assert t.properties["TableGroup"] == "Main" and t.properties["PrimaryIndex"] == "AccountIdx"
    assert t.properties["ClusteredIndex"] == "AccountIdx" and t.properties["CacheLookup"] == "None"
    fields = {f["name"]: f for f in t.details["fields"]}
    assert fields["AccountNum"]["edt"] == "CustAccount" and fields["Rating"]["enum"] == "CIAXRatingLevel"
    assert fields["AccountNum"]["type"] == "String"
    rel = {r["name"]: r for r in t.details["relations"]}
    assert rel["CustTable"]["related_table"] == "CustTable" and rel["CustTable"]["constraints"][0]["field"] == "AccountNum"
    idx = t.details["indexes"][0]
    assert idx["name"] == "AccountIdx" and idx["alternate_key"] is True and idx["fields"] == ["AccountNum"]
    assert t.details["delete_actions"][0] == {"table": "CIAXRatingLine", "action": "Cascade", "relation": None}
    kinds = {(k, tgt) for (_tt, tgt, k, _m) in t.refs}
    assert ("field_edt", "CustAccount") in kinds and ("table_relation", "CustTable") in kinds and ("delete_action", "CIAXRatingLine") in kinds
    assert t.name_line == 3


def test_temp_table_and_missing_primary_index(tmp_path: Path):
    repo = _repo(tmp_path)
    tmp = _el(repo, "AxTable/CIAXRatingTmp.xml")
    assert tmp.details.get("is_temporary") is True
    line = _el(repo, "AxTable/CIAXRatingLine.xml")
    assert "PrimaryIndex" not in line.properties


def test_extensions_name_target(tmp_path: Path):
    repo = _repo(tmp_path)
    te = _el(repo, "AxTableExtension/CustTable.CIAXCore.xml")
    assert te.is_extension and te.extends_target == "CustTable" and te.target_type == "AxTable"
    assert te.details["fields"][0]["name"] == "CIAXLoyaltyId"
    fe = _el(repo, "AxFormExtension/CustTable.CIAXCore.xml")
    assert fe.is_extension and fe.target_type == "AxForm" and fe.details["added_controls"][0]["parent"] == "TabGeneral"
    ee = _el(repo, "AxEnumExtension/SalesStatus.CIAXCore.xml")
    assert ee.extends_target == "SalesStatus" and ee.details["values"] == ["CIAXOnHold"]
    re_ = _el(repo, "AxSecurityRoleExtension/AccountsReceivableClerk.CIAXCore.xml")
    assert re_.extends_target == "AccountsReceivableClerk" and re_.details["duties"] == ["CIAXRatingMaintainDuty"]


def test_form_entity_query_edt_enum(tmp_path: Path):
    repo = _repo(tmp_path)
    f = _el(repo, "AxForm/CIAXCustomerRating.xml")  # default namespace on the root element
    assert f.details["data_sources"][0]["table"] == "CIAXCustomerRating"
    assert f.details["menu_items"] == ["CIAXRecalcRating"] and f.properties["Pattern"] == "SimpleList"
    assert f.details["datasource_methods"] == {"CIAXCustomerRating": ["active"]}
    e = _el(repo, "AxDataEntityView/CIAXCustomerRatingEntity.xml")
    assert e.properties["IsPublic"] == "Yes" and e.properties["PublicCollectionName"] == "CustomerRatings"
    assert e.properties["DataManagementStagingTable"] == "CIAXRatingStaging" and e.details["keys"][0]["fields"] == ["AccountNum"]
    assert [d["table"] for d in e.details["data_sources"]] == ["CIAXCustomerRating", "CustTable"]
    q = _el(repo, "AxQuery/CIAXRatingQuery.xml")
    assert [d["table"] for d in q.details["data_sources"]] == ["CIAXCustomerRating", "CustTable"] and q.details["data_sources"][1]["join_mode"] == "ExistsJoin"
    edt = _el(repo, "AxEdt/CIAXLoyaltyId.xml")
    assert edt.properties["BaseType"] == "String" and edt.properties["Extends"] == "Num" and edt.properties["StringSize"] == "20"
    en = _el(repo, "AxEnum/CIAXRatingLevel.xml")
    assert [v["name"] for v in en.details["values"]] == ["Low", "Medium", "High"]


def test_security_menu_items_report_workflow_service(tmp_path: Path):
    repo = _repo(tmp_path)
    role = _el(repo, "AxSecurityRole/CIAXRatingManager.xml")
    assert role.details["duties"] == ["CIAXRatingMaintainDuty", "CIAXRatingApproveDuty"] and role.details["privileges"] == ["CIAXCustomerRatingView"]
    duty = _el(repo, "AxSecurityDuty/CIAXRatingMaintainDuty.xml")
    assert duty.details["privileges"] == ["CIAXCustomerRatingMaintain"]
    priv = _el(repo, "AxSecurityPrivilege/CIAXCustomerRatingMaintain.xml")
    perms = {(p["target_type"], p["object"]): p for p in priv.details["permissions"]}
    assert perms[("AxMenuItemDisplay", "CIAXCustomerRating")]["grant"]["Delete"] == "Allow"
    assert ("AxDataEntityView", "CIAXCustomerRatingEntity") in perms
    mi = _el(repo, "AxMenuItemAction/CIAXRecalcRating.xml")
    assert ("AxClass", "CIAXRatingCalculator", "menuitem_object", {}) in mi.refs
    md = _el(repo, "AxMenuItemDisplay/CIAXCustomerRating.xml")
    assert md.refs[0][:3] == ("AxForm", "CIAXCustomerRating", "menuitem_object")  # default object type for display items
    rep = _el(repo, "AxReport/CIAXRatingReport.xml")
    ds = rep.details["datasets"][0]
    assert ds["dp_class"] == "CIAXRatingDP" and ds["temp_table"] == "CIAXRatingTmp"
    assert rep.details["parameters"][0]["name"] == "CIAXRatingContract_MinRating" and rep.details["designs"][0]["has_rdl"]
    wf = _el(repo, "AxWorkflowTemplate/CIAXRatingApproval.xml")
    assert ("AxClass", "CIAXRatingWorkflowDocument", "workflow_document", {}) in wf.refs
    svc = _el(repo, "AxService/CIAXRatingService.xml")
    assert svc.details["operations"][0]["method"] == "getRating" and svc.properties["Class"] == "CIAXRatingServiceClass"
    grp = _el(repo, "AxServiceGroup/CIAXRatingServices.xml")
    assert grp.details["services"] == ["CIAXRatingService"]


def test_descriptor_rnrproj_labels(tmp_path: Path):
    repo = _repo(tmp_path)
    d = parse_descriptor((repo / "Metadata/CIAXCore/Descriptor/CIAXCore.xml").read_text(encoding="utf-8"))
    assert d["Name"] == "CIAXCore" and d["ModelModule"] == "CIAXCore" and d["Publisher"] == "CIAX Synthetic Ltd"
    assert "CIAXMissingLib" in d["ModuleReferences"] and d["Version"] == "1.2.0.3" and d["Layer"] == "14"
    assert parse_descriptor("<AxClass><Name>x</Name></AxClass>") is None
    p = parse_rnrproj((repo / "Projects/CIAXCoreProject/CIAXCoreProject.rnrproj").read_text(encoding="utf-8"))
    assert p["model"] == "CIAXCore" and p["name"] == "CIAXCoreProject"
    assert {"type": "AxClass", "name": "CIAXRatingCalculator"} in p["items"]
    lbl = parse_label_txt((repo / "Metadata/CIAXCore/CIAXCore/AxLabelFile/LabelResources/en-US/CIAXLabels.en-US.label.txt").read_text(encoding="utf-8"))
    assert lbl["label_count"] == 7


def test_layout_variation_and_malformed_xml():
    # namespaced root, prefixed child tags and unknown element types are tolerated
    xml = ('<?xml version="1.0"?><ns:AxTable xmlns:ns="urn:x" xmlns:i="http://www.w3.org/2001/XMLSchema-instance">'
           "<ns:Name>CIAXNs</ns:Name><ns:TableGroup>Group</ns:TableGroup><ns:Fields/></ns:AxTable>")
    t = parse_element(xml)
    assert t.element_type == "AxTable" and t.name == "CIAXNs" and t.properties["TableGroup"] == "Group"
    u = parse_element("<AxFutureThing><Name>CIAXNew</Name></AxFutureThing>")
    assert u.element_type == "AxFutureThing" and u.name == "CIAXNew" and not u.parse_error
    bad = parse_element("<AxClass><Name>CIAXBroken</Name><SourceCode>")
    assert bad.parse_error and bad.name == "CIAXBroken" and bad.element_type == "AxClass"
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><AxClass><Name>&b;</Name></AxClass>'
    res = parse_element(bomb)
    assert res.parse_error  # entity declarations are refused by defusedxml


def test_utf16_encoded_metadata_file(tmp_path: Path):
    from cia.d365.metadata import read_xml_text

    p = tmp_path / "CIAXUtf16.xml"
    p.write_text('<?xml version="1.0" encoding="utf-16"?>\n<AxEnum><Name>CIAXUtf16</Name><EnumValues/></AxEnum>\n', encoding="utf-16")
    el = parse_element(read_xml_text(p))
    assert el.name == "CIAXUtf16" and not el.parse_error
