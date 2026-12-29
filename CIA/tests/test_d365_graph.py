"""Unit tests for the D365 package dependency/impact/risk graph builder (cia/d365/graph.py)."""

from __future__ import annotations

from cia.d365.graph import (
    build_blast_radius,
    build_d365_graph,
    build_dependency_hotspots,
    build_element_graph,
    build_process_risk,
)
from cia.database.models import AnalysisRun
from cia.database.models_d365 import (
    D365BusinessProcess,
    D365Diagnostic,
    D365Element,
    D365Integration,
    D365Model,
    D365Reference,
)
from cia.database.session import session_scope


def _run(s, rid: str) -> None:
    s.add(AnalysisRun(id=rid, source_path="x", source_kind="zip", workspace_path="w", extraction_path="e"))


def test_graph_is_none_when_no_d365_content(cia_home):
    with session_scope(cia_home.database_path) as s:
        _run(s, "RUN-EMPTY")
        s.flush()
        assert build_d365_graph(s, "RUN-EMPTY") is None


def test_graph_nodes_edges_custom_flag_and_risk(cia_home):
    rid = "RUN-G1"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        # a custom package that references one in-archive standard package and one external package
        s.add(D365Model(run_id=rid, package_name="CustPkg", model_name="CustModel", publisher="Paradise AI",
                        layer="usr", is_customization=True, module_references_json='["AppSuite", "ApplicationPlatform"]'))
        s.add(D365Model(run_id=rid, package_name="AppSuite", model_name="Foundation", publisher="Microsoft Corporation",
                        layer="sys", is_customization=False, module_references_json="[]"))
        for sev in ("critical", "medium"):
            s.add(D365Diagnostic(run_id=rid, package_name="CustPkg", model_name="CustModel", artifact_type="AxClass",
                                 artifact_name="CustClass", rule_id="XPP-SEC-SQLI", category="sql_injection",
                                 severity=sev, source="cia_static", classification="static_risk_indicator", message="x"))
        s.flush()
        g = build_d365_graph(s, rid)

    assert g is not None
    nodes = {n["data"]["id"]: n["data"] for n in g["nodes"]}
    # three packages surface: the custom one, the in-archive standard one, and the external reference
    assert set(nodes) == {"CustPkg", "AppSuite", "ApplicationPlatform"}
    assert nodes["CustPkg"]["kind"] == "custom"
    assert nodes["AppSuite"]["kind"] == "standard"
    assert nodes["ApplicationPlatform"]["kind"] == "external"
    assert nodes["ApplicationPlatform"]["in_archive"] is False

    # risk aggregates onto the package the findings belong to
    assert nodes["CustPkg"]["findings"] == 2
    assert nodes["CustPkg"]["risk_band"] == "high"  # a critical finding dominates
    assert nodes["CustPkg"]["severity"]["critical"] == 1
    assert nodes["AppSuite"]["risk_band"] == "none"

    edges = {(e["data"]["source"], e["data"]["target"]): e["data"] for e in g["edges"]}
    assert ("CustPkg", "AppSuite") in edges
    assert ("CustPkg", "ApplicationPlatform") in edges
    assert edges[("CustPkg", "AppSuite")]["external"] is False
    assert edges[("CustPkg", "ApplicationPlatform")]["external"] is True

    assert g["stats"]["by_kind"]["custom"] == 1
    assert g["stats"]["packages"] == 3
    assert g["limitations"] and g["legend"]["custom"]


def test_process_risk_is_none_when_no_d365_content(cia_home):
    with session_scope(cia_home.database_path) as s:
        _run(s, "RUN-PR-EMPTY")
        s.flush()
        assert build_process_risk(s, "RUN-PR-EMPTY") is None


def test_process_risk_projects_findings_onto_processes(cia_home):
    rid = "RUN-PR1"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        # a model so collect() sees D365 content
        s.add(D365Model(run_id=rid, package_name="CustPkg", model_name="CustModel", is_customization=True,
                        module_references_json="[]"))
        # Procure-to-Pay: a posting component that carries findings, and a validation one that does not
        s.add(D365BusinessProcess(run_id=rid, process="Procure-to-Pay", component_type="AxClass",
                                  component_name="PurchTableType", role="posting", confidence="high", basis="static_analysis"))
        s.add(D365BusinessProcess(run_id=rid, process="Procure-to-Pay", component_type="AxForm",
                                  component_name="PurchEditLines", role="validation", confidence="medium", basis="static_analysis"))
        # Order-to-Cash: one clean component
        s.add(D365BusinessProcess(run_id=rid, process="Order-to-Cash", component_type="AxClass",
                                  component_name="SalesLineType", role="posting", confidence="high", basis="static_analysis"))
        # findings on the posting P2P component only (matched by artifact_name)
        for sev in ("critical", "medium"):
            s.add(D365Diagnostic(run_id=rid, package_name="CustPkg", model_name="CustModel", artifact_type="AxClass",
                                 artifact_name="PurchTableType", rule_id="XPP-SEC-DIRECTSQL", category="authz",
                                 severity=sev, source="cia_static", classification="static_risk_indicator", message="x"))
        s.flush()
        pr = build_process_risk(s, rid)

    assert pr is not None
    procs = {p["process"]: p for p in pr["processes"]}
    assert set(procs) == {"Procure-to-Pay", "Order-to-Cash"}
    # the at-risk process sorts first
    assert pr["processes"][0]["process"] == "Procure-to-Pay"

    p2p = procs["Procure-to-Pay"]
    assert p2p["component_count"] == 2
    assert p2p["components_with_findings"] == 1
    assert p2p["findings"] == 2
    assert p2p["risk_band"] == "high"  # a critical finding dominates
    assert p2p["severity"]["critical"] == 1 and p2p["severity"]["medium"] == 1
    assert p2p["roles"]["posting"]["at_risk"] == 1
    # the posting component carries the findings; the validation one is clean
    comp = {c["name"]: c for c in p2p["components"]}
    assert comp["PurchTableType"]["findings"] == 2 and comp["PurchTableType"]["risk_band"] == "high"
    assert "XPP-SEC-DIRECTSQL" in comp["PurchTableType"]["top_rules"]
    assert comp["PurchEditLines"]["findings"] == 0 and comp["PurchEditLines"]["risk_band"] == "none"

    o2c = procs["Order-to-Cash"]
    assert o2c["findings"] == 0 and o2c["risk_band"] == "none"

    assert pr["stats"] == {"processes": 2, "processes_with_risk": 1, "components": 3, "components_with_findings": 1}
    assert pr["limitations"]


def test_element_graph_is_none_when_no_d365_content(cia_home):
    with session_scope(cia_home.database_path) as s:
        _run(s, "RUN-EL-EMPTY")
        s.flush()
        assert build_element_graph(s, "RUN-EL-EMPTY", "AnyPkg") is None


def test_element_graph_scopes_to_package_with_refs_and_risk(cia_home):
    rid = "RUN-EL1"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        s.add(D365Model(run_id=rid, package_name="CustPkg", model_name="CustModel", is_customization=True,
                        module_references_json="[]"))
        # two elements in CustPkg + one element in a different package (must not appear)
        s.add(D365Element(run_id=rid, package_name="CustPkg", model_name="CustModel", element_type="AxTable",
                          name="PurchTable"))
        s.add(D365Element(run_id=rid, package_name="CustPkg", model_name="CustModel", element_type="AxClass",
                          name="PurchPost"))
        s.add(D365Element(run_id=rid, package_name="OtherPkg", model_name="OtherModel", element_type="AxTable",
                          name="SalesTable"))
        # PurchPost references an in-package element and an out-of-package one
        s.add(D365Reference(run_id=rid, source_type="AxClass", source_name="PurchPost", target_type="AxTable",
                            target_name="PurchTable", kind="data_access"))
        s.add(D365Reference(run_id=rid, source_type="AxClass", source_name="PurchPost", target_type="AxTable",
                            target_name="AppSuiteTable", kind="data_access"))
        # a reference whose source is NOT in CustPkg must be ignored
        s.add(D365Reference(run_id=rid, source_type="AxTable", source_name="SalesTable", target_type="AxTable",
                            target_name="PurchTable", kind="data_access"))
        # a finding on PurchTable in CustPkg
        s.add(D365Diagnostic(run_id=rid, package_name="CustPkg", model_name="CustModel", artifact_type="AxTable",
                             artifact_name="PurchTable", rule_id="XPP-SEC-DIRECTSQL", category="authz",
                             severity="critical", source="cia_static", classification="static_risk_indicator", message="x"))
        s.flush()
        g = build_element_graph(s, rid, "CustPkg")

    assert g is not None and g["package"] == "CustPkg"
    nodes = {n["data"]["id"]: n["data"] for n in g["nodes"]}
    # in-package elements + the referenced out-of-package element; the other package's element stays out
    assert set(nodes) == {"PurchTable", "PurchPost", "AppSuiteTable"}
    assert "SalesTable" not in nodes
    assert nodes["AppSuiteTable"]["in_package"] is False
    assert nodes["PurchTable"]["in_package"] is True

    # risk lands on the element it belongs to
    assert nodes["PurchTable"]["findings"] == 1 and nodes["PurchTable"]["risk_band"] == "high"
    assert "XPP-SEC-DIRECTSQL" in nodes["PurchTable"]["top_rules"]
    assert nodes["PurchPost"]["findings"] == 0

    edges = {(e["data"]["source"], e["data"]["target"]): e["data"] for e in g["edges"]}
    assert ("PurchPost", "PurchTable") in edges and edges[("PurchPost", "PurchTable")]["external"] is False
    assert ("PurchPost", "AppSuiteTable") in edges and edges[("PurchPost", "AppSuiteTable")]["external"] is True
    # the ref whose source is outside the package was dropped
    assert ("SalesTable", "PurchTable") not in edges

    assert g["stats"]["elements"] == 3 and g["stats"]["with_findings"] == 1 and g["limitations"]


def test_element_graph_capped_drops_dangling_edges(cia_home, monkeypatch):
    """A package larger than the node cap must not emit an edge whose source was capped out (such an
    edge made the whole browser graph render blank). The kept nodes are the most-connected / risky."""
    import cia.d365.graph as graph_mod
    monkeypatch.setattr(graph_mod, "_EL_MAX_NODES", 2)
    rid = "RUN-ELCAP"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        s.add(D365Model(run_id=rid, package_name="BigPkg", model_name="M", is_customization=True,
                        module_references_json="[]"))
        # three elements, cap is 2: Hub is referenced by both others, Lonely by nobody
        for nm in ("Hub", "Caller", "Lonely"):
            s.add(D365Element(run_id=rid, package_name="BigPkg", model_name="M", element_type="AxClass", name=nm))
        # Caller and Lonely both reference Hub; whichever element is capped out must not leave a dangling edge
        s.add(D365Reference(run_id=rid, source_type="AxClass", source_name="Caller", target_type="AxClass",
                            target_name="Hub", kind="invoke"))
        s.add(D365Reference(run_id=rid, source_type="AxClass", source_name="Lonely", target_type="AxClass",
                            target_name="Hub", kind="invoke"))
        s.flush()
        g = graph_mod.build_element_graph(s, rid, "BigPkg")

    assert g is not None
    node_ids = {n["data"]["id"] for n in g["nodes"]}
    assert len(node_ids) <= 2
    # Hub has the highest degree, so it is kept when capping
    assert "Hub" in node_ids
    # every emitted edge connects two real nodes (no dangling source/target)
    for e in g["edges"]:
        assert e["data"]["source"] in node_ids and e["data"]["target"] in node_ids
    assert g["stats"]["truncated"] is True and g["stats"]["total_in_package"] == 3


def _seed_cross_package(s, rid: str) -> None:
    """A small cross-package graph: BasePkg.PurchTable is referenced by two CustPkg artifacts, one of
    which (PurchPost) is itself referenced by CustPkg2.ReportX — so changing PurchTable reaches three
    artifacts across two custom packages (two direct, one transitive)."""
    _run(s, rid)
    s.add(D365Model(run_id=rid, package_name="BasePkg", model_name="Base", is_customization=False,
                    module_references_json="[]"))
    s.add(D365Model(run_id=rid, package_name="CustPkg", model_name="CustModel", is_customization=True,
                    module_references_json='["BasePkg"]'))
    s.add(D365Model(run_id=rid, package_name="CustPkg2", model_name="CustModel2", is_customization=True,
                    module_references_json='["CustPkg"]'))
    s.add(D365Element(run_id=rid, package_name="BasePkg", model_name="Base", element_type="AxTable", name="PurchTable"))
    s.add(D365Element(run_id=rid, package_name="CustPkg", model_name="CustModel", element_type="AxClass", name="PurchPost"))
    s.add(D365Element(run_id=rid, package_name="CustPkg", model_name="CustModel", element_type="AxTableExtension",
                      name="PurchTableExt", is_extension=True, extends_target="PurchTable"))
    s.add(D365Element(run_id=rid, package_name="CustPkg2", model_name="CustModel2", element_type="AxClass", name="ReportX"))
    s.add(D365Element(run_id=rid, package_name="CustPkg", model_name="CustModel", element_type="AxClass", name="LonelyElem"))
    # edges (source references target): two depend on PurchTable; ReportX depends on PurchPost; PurchPost
    # also references a name with no element in the archive (external).
    for src, tgt in (("PurchPost", "PurchTable"), ("PurchTableExt", "PurchTable"),
                     ("ReportX", "PurchPost"), ("PurchPost", "VendTable")):
        s.add(D365Reference(run_id=rid, source_type="AxClass", source_name=src, target_type="AxTable", target_name=tgt,
                            kind="data_access"))
    # a finding on a dependent (PurchPost) and on the target itself (PurchTable)
    s.add(D365Diagnostic(run_id=rid, package_name="CustPkg", model_name="CustModel", artifact_type="AxClass",
                         artifact_name="PurchPost", rule_id="XPP-SEC-DIRECTSQL", category="authz", severity="critical",
                         source="cia_static", classification="static_risk_indicator", message="x"))
    s.add(D365Diagnostic(run_id=rid, package_name="BasePkg", model_name="Base", artifact_type="AxTable",
                         artifact_name="PurchTable", rule_id="XPP-SEC-XDS", category="data", severity="medium",
                         source="cia_static", classification="static_risk_indicator", message="x"))
    s.add(D365BusinessProcess(run_id=rid, process="Procure-to-Pay", component_type="AxClass", component_name="PurchPost",
                              role="posting", confidence="high", basis="extension"))
    s.add(D365Integration(run_id=rid, name="VendorSync", kind="OData", source_component="PurchPost",
                          direction="outbound", protocol="HTTPS", authentication="OAuth"))


def test_hotspots_is_none_without_content(cia_home):
    with session_scope(cia_home.database_path) as s:
        _run(s, "RUN-H0")
        s.flush()
        assert build_dependency_hotspots(s, "RUN-H0") is None
        assert build_blast_radius(s, "RUN-H0", "Anything") is None


def test_hotspots_rank_by_fanin_cross_package(cia_home):
    rid = "RUN-H1"
    with session_scope(cia_home.database_path) as s:
        _seed_cross_package(s, rid)
        s.flush()
        h = build_dependency_hotspots(s, rid)

    assert h is not None
    rows = {r["name"]: r for r in h["hotspots"]}
    # only in-archive elements with at least one dependent are ranked; VendTable (no element) and
    # LonelyElem (no dependents) are excluded.
    assert set(rows) == {"PurchTable", "PurchPost"}
    assert h["hotspots"][0]["name"] == "PurchTable"  # widest fan-in first
    assert rows["PurchTable"]["fan_in"] == 2 and rows["PurchTable"]["packages"] == ["BasePkg"]
    assert rows["PurchTable"]["fan_out"] == 0 and rows["PurchTable"]["risk_band"] == "medium"
    assert rows["PurchPost"]["fan_in"] == 1 and rows["PurchPost"]["fan_out"] == 2
    assert rows["PurchPost"]["risk_band"] == "high"  # carries the critical finding
    assert h["stats"]["ranked"] == 2 and h["stats"]["elements"] == 5 and h["stats"]["max_fan_in"] == 2
    assert h["limitations"]


def test_blast_radius_cross_package_transitive(cia_home):
    rid = "RUN-B1"
    with session_scope(cia_home.database_path) as s:
        _seed_cross_package(s, rid)
        s.flush()
        b = build_blast_radius(s, rid, "PurchTable")

    assert b is not None and b["known"] is True
    t = b["target"]
    assert t["name"] == "PurchTable" and t["package"] == "BasePkg"
    assert t["findings"] == 1 and t["risk_band"] == "medium"
    assert t["direct_dependents"] == 2 and t["total_dependents"] == 3  # PurchPost, PurchTableExt (direct) + ReportX

    affected = {e["name"]: e for e in b["elements"]}
    assert set(affected) == {"PurchPost", "PurchTableExt", "ReportX"}
    assert affected["PurchPost"]["depth"] == 1 and affected["ReportX"]["depth"] == 2
    assert affected["PurchPost"]["package"] == "CustPkg" and affected["ReportX"]["package"] == "CustPkg2"

    by_pkg = {r["package"]: r for r in b["by_package"]}
    assert by_pkg["CustPkg"]["count"] == 2 and by_pkg["CustPkg2"]["count"] == 1
    assert by_pkg["CustPkg"]["with_findings"] == 1  # PurchPost carries a finding

    # risk rollup spans the impact set plus the target's own finding; only dependents count as at-risk
    assert b["risk"]["affected_with_findings"] == 1
    assert b["risk"]["severity"].get("critical") == 1 and b["risk"]["severity"].get("medium") == 1
    assert b["risk"]["risk_band"] == "high"

    # touched business process and integration are surfaced by name intersection with the impact set
    assert b["processes"] == [{"process": "Procure-to-Pay", "components": ["PurchPost"]}]
    assert [i["name"] for i in b["integrations"]] == ["VendorSync"]
    assert b["truncated"] is False and b["limitations"]


def test_blast_radius_known_element_with_no_dependents(cia_home):
    rid = "RUN-B2"
    with session_scope(cia_home.database_path) as s:
        _seed_cross_package(s, rid)
        s.flush()
        b = build_blast_radius(s, rid, "LonelyElem")
    # a real element nothing depends on: a valid answer (known, zero blast radius), not 'not found'
    assert b is not None and b["known"] is True
    assert b["target"]["total_dependents"] == 0 and b["elements"] == []
    assert b["by_package"] == [] and b["processes"] == [] and b["integrations"] == []
