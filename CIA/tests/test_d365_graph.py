"""Unit tests for the D365 package dependency/impact/risk graph builder (cia/d365/graph.py)."""

from __future__ import annotations

from cia.d365.graph import build_d365_graph, build_process_risk
from cia.database.models import AnalysisRun
from cia.database.models_d365 import D365BusinessProcess, D365Diagnostic, D365Model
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
