"""Unit tests for the D365 package dependency/impact/risk graph builder (cia/d365/graph.py)."""

from __future__ import annotations

from cia.d365.graph import build_d365_graph
from cia.database.models import AnalysisRun
from cia.database.models_d365 import D365Diagnostic, D365Model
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
