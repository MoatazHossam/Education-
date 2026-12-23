"""OData / data-entity exposure analysis: SEC-D365-008 (unsecured public entity) and SEC-D365-009
(public writable entity). See cia/d365/rules.evaluate_odata_exposure and the d365 phase."""

from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from cia.d365.rules import DiagSink, evaluate_odata_exposure
from cia.d365.sample import write_synthetic_d365_repo
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]


def _entity(name, public=True, readonly=False, dmf=False, custom=True):
    props = {}
    if public:
        props["IsPublic"] = "Yes"
        props["PublicCollectionName"] = name + "s"
    if readonly:
        props["IsReadOnly"] = "Yes"
    if dmf:
        props["DataManagementEnabled"] = "Yes"
    info = SimpleNamespace(name_line=1, properties=props, refs=[], etype="AxDataEntityView")
    return SimpleNamespace(etype="AxDataEntityView", name=name, custom=custom, path=f"AxDataEntityView/{name}.xml",
                           project_id=1, package="Custom", model="Custom", info=info)


def _privilege(name, entity_targets):
    refs = [("AxDataEntityView", t, "privilege_data_entity", {}) for t in entity_targets]
    info = SimpleNamespace(name_line=1, properties={}, refs=refs, etype="AxSecurityPrivilege")
    return SimpleNamespace(etype="AxSecurityPrivilege", name=name, custom=True, path=f"AxSecurityPrivilege/{name}.xml",
                           project_id=1, package="Custom", model="Custom", info=info)


def _codes(sink, code):
    return sorted(r["artifact_name"] for r in sink.rows if r["rule_id"] == code)


def test_unit_unsecured_writable_and_guards():
    elems = [
        _entity("Unsecured", public=True, readonly=False, dmf=True),
        _entity("Secured", public=True, readonly=False),
        _entity("ReadOnlyPub", public=True, readonly=True),
        _entity("StdPub", public=True, custom=False),   # standard model -> ignored
        _privilege("SecuredPriv", ["Secured"]),
    ]
    graph = {"privileges": {"SecuredPriv": {}}, "roles": {}, "duties": {}}
    sink = DiagSink("RUN-X")
    summary = evaluate_odata_exposure(elems, sink, graph)
    # SEC-D365-008: public + custom + not secured by a privilege (Secured is referenced -> excluded)
    assert _codes(sink, "SEC-D365-008") == ["ReadOnlyPub", "Unsecured"]
    # SEC-D365-009: public + custom + writable (ReadOnlyPub is read-only -> excluded)
    assert _codes(sink, "SEC-D365-009") == ["Secured", "Unsecured"]
    assert summary == {"public_entities": 3, "unsecured": 2, "writable": 2, "dmf": 1}


def test_unit_no_privileges_means_no_unsecured_finding():
    # With no security layer in the archive, CIA cannot judge "unsecured" -> SEC-D365-008 is suppressed,
    # but the writable surface (SEC-D365-009) is still reported.
    elems = [_entity("Lonely", public=True, readonly=False)]
    graph = {"privileges": {}, "roles": {}, "duties": {}}
    sink = DiagSink("RUN-X")
    summary = evaluate_odata_exposure(elems, sink, graph)
    assert _codes(sink, "SEC-D365-008") == []
    assert _codes(sink, "SEC-D365-009") == ["Lonely"]
    assert summary["unsecured"] == 0 and summary["writable"] == 1


def _repo_zip(tmp_path: Path) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def test_pipeline_flags_public_entities_in_synthetic_repo(cia_home, run_pipeline_for, tmp_path):
    # The synthetic repo has two public, writable custom entities. CIAXCustomerRatingEntity is secured by a
    # privilege (DataEntityPermissions), CIAXRatingLineEntity is not — so only the latter is "unsecured".
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        diags = s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars().all()
    unsecured = {d.artifact_name for d in diags if d.rule_id == "SEC-D365-008"}
    writable = {d.artifact_name for d in diags if d.rule_id == "SEC-D365-009"}
    assert "CIAXRatingLineEntity" in unsecured           # unsecured public entity
    assert "CIAXCustomerRatingEntity" not in unsecured   # secured by a privilege -> not flagged
    assert {"CIAXCustomerRatingEntity", "CIAXRatingLineEntity"} <= writable  # both public + writable
