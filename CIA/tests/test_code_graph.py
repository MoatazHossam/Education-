"""Unit tests for the language-agnostic code dependency/impact/risk graph (cia/architecture/graph.py)."""

from __future__ import annotations

import cia.architecture.graph as graph_mod
from cia.architecture.graph import (
    build_code_blast_radius,
    build_code_graph,
    build_code_hotspots,
    build_file_symbols,
)
from cia.database.models import AnalysisRun, FileRecord, ImportRecord, Project, SecurityFinding, Symbol
from cia.database.session import session_scope


def _run(s, rid: str) -> None:
    s.add(AnalysisRun(id=rid, source_path="x", source_kind="zip", workspace_path="w", extraction_path="e"))


def _file(s, rid: str, rel: str, *, language: str = "python", is_test: bool = False,
          is_vendor: bool = False, code_lines: int = 10) -> int:
    f = FileRecord(run_id=rid, rel_path=rel, filename=rel.rsplit("/", 1)[-1], language=language,
                   code_lines=code_lines, is_test=is_test, is_vendor=is_vendor)
    s.add(f)
    s.flush()
    return f.id


def _finding(s, rid: str, file_id: int, severity: str) -> None:
    s.add(SecurityFinding(run_id=rid, file_id=file_id, path="p", rule_id="R", category="c",
                          finding_class="vulnerability", severity=severity, confidence="medium",
                          verification_status="unverified", title="t", scanner="cia"))


def test_graph_is_none_when_no_files(cia_home):
    with session_scope(cia_home.database_path) as s:
        _run(s, "RUN-EMPTY")
        s.flush()
        assert build_code_graph(s, "RUN-EMPTY") is None


def test_graph_empty_nodes_when_no_resolved_edges(cia_home):
    rid = "RUN-NOEDGE"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        a = _file(s, rid, "svc/a.py")
        # only an external import: nothing to draw
        s.add(ImportRecord(run_id=rid, file_id=a, module="os", is_external=True, resolved_file_id=None))
        s.flush()
        g = build_code_graph(s, rid)
    assert g is not None
    assert g["nodes"] == []
    assert g["stats"]["source_files"] == 1
    assert g["stats"]["isolated"] == 1


def test_nodes_edges_degree_external_and_risk(cia_home):
    rid = "RUN-CG1"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        a = _file(s, rid, "svc/a.py")
        b = _file(s, rid, "svc/b.py")
        c = _file(s, rid, "svc/c.py")
        _file(s, rid, "svc/lonely.py")  # no imports -> isolated, not drawn
        # a imports b (resolved) and os (external); b imports c (resolved) and one unresolved-internal
        s.add(ImportRecord(run_id=rid, file_id=a, module="svc.b", is_external=False, resolved_file_id=b, line=1))
        s.add(ImportRecord(run_id=rid, file_id=a, module="os", is_external=True, resolved_file_id=None, line=2))
        s.add(ImportRecord(run_id=rid, file_id=b, module="svc.c", is_external=False, resolved_file_id=c, line=1))
        s.add(ImportRecord(run_id=rid, file_id=b, module="svc.mystery", is_external=False, resolved_file_id=None, line=2))
        _finding(s, rid, c, "high")
        s.flush()
        g = build_code_graph(s, rid)

    assert g is not None
    nodes = {n["data"]["path"]: n["data"] for n in g["nodes"]}
    # the three connected files are drawn; the lonely one is not
    assert set(nodes) == {"svc/a.py", "svc/b.py", "svc/c.py"}
    edges = {(e["data"]["source"], e["data"]["target"]) for e in g["edges"]}
    assert edges == {(str(nodes["svc/a.py"]["id"]), str(nodes["svc/b.py"]["id"])),
                     (str(nodes["svc/b.py"]["id"]), str(nodes["svc/c.py"]["id"]))}

    assert nodes["svc/a.py"]["fan_out"] == 1 and nodes["svc/a.py"]["fan_in"] == 0
    assert nodes["svc/a.py"]["external_imports"] == 1
    assert nodes["svc/b.py"]["fan_in"] == 1 and nodes["svc/b.py"]["fan_out"] == 1
    assert nodes["svc/b.py"]["unresolved_imports"] == 1
    assert nodes["svc/c.py"]["fan_in"] == 1
    assert nodes["svc/c.py"]["findings"] == 1 and nodes["svc/c.py"]["risk_band"] == "high"

    st = g["stats"]
    assert st["source_files"] == 4 and st["isolated"] == 1 and st["edges"] == 2
    assert st["with_findings"] == 1 and st["truncated"] is False
    assert g["legend"].get("python") == 3


def test_project_scope_filters_nodes(cia_home):
    rid = "RUN-CGPROJ"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        p1 = Project(run_id=rid, uid="p1", name="p1", root_path="p1", kind="application")
        p2 = Project(run_id=rid, uid="p2", name="p2", root_path="p2", kind="application")
        s.add_all([p1, p2])
        s.flush()
        a = FileRecord(run_id=rid, project_id=p1.id, rel_path="p1/a.py", filename="a.py", language="python")
        b = FileRecord(run_id=rid, project_id=p1.id, rel_path="p1/b.py", filename="b.py", language="python")
        x = FileRecord(run_id=rid, project_id=p2.id, rel_path="p2/x.py", filename="x.py", language="python")
        y = FileRecord(run_id=rid, project_id=p2.id, rel_path="p2/y.py", filename="y.py", language="python")
        s.add_all([a, b, x, y])
        s.flush()
        s.add(ImportRecord(run_id=rid, project_id=p1.id, file_id=a.id, module="p1.b", is_external=False, resolved_file_id=b.id))
        s.add(ImportRecord(run_id=rid, project_id=p2.id, file_id=x.id, module="p2.y", is_external=False, resolved_file_id=y.id))
        s.flush()
        g = build_code_graph(s, rid, project_id=p1.id)
    paths = {n["data"]["path"] for n in g["nodes"]}
    assert paths == {"p1/a.py", "p1/b.py"}


def test_cap_keeps_connected_and_drops_dangling_edges(cia_home, monkeypatch):
    """Over the node cap, keep the most-connected files and never emit an edge to a dropped file."""
    monkeypatch.setattr(graph_mod, "_CODE_MAX_NODES", 2)
    rid = "RUN-CGCAP"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        hub = _file(s, rid, "svc/hub.py")
        caller = _file(s, rid, "svc/caller.py")
        lonely = _file(s, rid, "svc/leaf.py")
        # both caller and lonely import hub -> hub has the highest degree and must be kept
        s.add(ImportRecord(run_id=rid, file_id=caller, module="svc.hub", is_external=False, resolved_file_id=hub))
        s.add(ImportRecord(run_id=rid, file_id=lonely, module="svc.hub", is_external=False, resolved_file_id=hub))
        s.flush()
        g = build_code_graph(s, rid)

    ids = {n["data"]["id"] for n in g["nodes"]}
    assert len(ids) <= 2
    assert str(hub) in ids  # highest-degree node kept
    for e in g["edges"]:
        assert e["data"]["source"] in ids and e["data"]["target"] in ids  # no dangling edge
    assert g["stats"]["truncated"] is True
    assert g["stats"]["total_nodes"] == 3


def _chain(s, rid: str) -> dict[str, int]:
    """handlers -> app -> {db, utils} and db -> utils; so utils is the hub (fan-in 2)."""
    a = _file(s, rid, "pkg/app.py")
    b = _file(s, rid, "pkg/db.py")
    u = _file(s, rid, "pkg/utils.py")
    h = _file(s, rid, "pkg/handlers.py")
    for src, tgt, mod in [(h, a, "pkg.app"), (a, b, "pkg.db"), (a, u, "pkg.utils"), (b, u, "pkg.utils")]:
        s.add(ImportRecord(run_id=rid, file_id=src, module=mod, is_external=False, resolved_file_id=tgt))
    return {"app": a, "db": b, "utils": u, "handlers": h}


def test_hotspots_none_when_no_files(cia_home):
    with session_scope(cia_home.database_path) as s:
        _run(s, "RUN-HNONE")
        s.flush()
        assert build_code_hotspots(s, "RUN-HNONE") is None


def test_hotspots_rank_by_fan_in(cia_home):
    rid = "RUN-HOT"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        _chain(s, rid)
        s.flush()
        d = build_code_hotspots(s, rid)
    hs = d["hotspots"]
    # utils (imported by app and db) ranks first by fan-in
    assert hs[0]["file"] == "pkg/utils.py" and hs[0]["fan_in"] == 2
    # app and db each have one dependent; handlers has none, so it is not a hotspot
    paths = {h["file"] for h in hs}
    assert paths == {"pkg/utils.py", "pkg/app.py", "pkg/db.py"}
    assert "pkg/handlers.py" not in paths
    assert d["stats"]["max_fan_in"] == 2 and d["stats"]["ranked"] == 3


def test_blast_radius_reverse_transitive(cia_home):
    rid = "RUN-BLAST"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        ids = _chain(s, rid)
        _finding(s, rid, ids["handlers"], "high")
        s.flush()
        d = build_code_blast_radius(s, rid, "pkg/utils.py")
    assert d["known"] is True
    t = d["target"]
    assert t["file"] == "pkg/utils.py"
    # app + db import utils directly (hops 1); handlers reaches it through app (hops 2)
    assert t["direct_dependents"] == 2 and t["total_dependents"] == 3
    rows = {r["file"]: r for r in d["files"]}
    assert set(rows) == {"pkg/app.py", "pkg/db.py", "pkg/handlers.py"}
    assert rows["pkg/app.py"]["depth"] == 1 and rows["pkg/handlers.py"]["depth"] == 2
    assert rows["pkg/handlers.py"]["risk_band"] == "high"
    assert d["risk"]["affected_with_findings"] == 1


def test_blast_radius_accepts_unique_suffix(cia_home):
    rid = "RUN-BLAST2"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        _chain(s, rid)
        s.flush()
        d = build_code_blast_radius(s, rid, "utils.py")  # unique suffix match
    assert d["known"] is True and d["target"]["file"] == "pkg/utils.py"


def test_blast_radius_unknown_file(cia_home):
    rid = "RUN-BLASTX"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        _file(s, rid, "pkg/a.py")
        s.flush()
        d = build_code_blast_radius(s, rid, "nope/missing.py")
    assert d["known"] is False


def _sym(s, rid: str, file_id: int, kind: str, name: str, start: int, end: int, *,
         parent: str | None = None, complexity: int | None = None, params: int | None = None) -> int:
    sym = Symbol(run_id=rid, file_id=file_id, kind=kind, name=name, qualified_name=name,
                 parent_name=parent, line_start=start, line_end=end, language="python",
                 complexity=complexity, length=end - start + 1, params=params)
    s.add(sym)
    s.flush()
    return sym.id


def _finding_at(s, rid: str, file_id: int, severity: str, line: int | None) -> None:
    s.add(SecurityFinding(run_id=rid, file_id=file_id, path="p", line=line, rule_id="R", category="c",
                          finding_class="vulnerability", severity=severity, confidence="medium",
                          verification_status="unverified", title="t", scanner="cia"))


def test_file_symbols_none_when_file_missing(cia_home):
    rid = "RUN-FSNONE"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        s.flush()
        assert build_file_symbols(s, rid, 9999) is None


def test_file_symbols_empty_when_no_symbols(cia_home):
    rid = "RUN-FSEMPTY"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        fid = _file(s, rid, "pkg/data.json", language="json")
        s.flush()
        d = build_file_symbols(s, rid, fid)
    assert d is not None and d["symbols"] == [] and d["file"]["symbols"] == 0


def test_file_symbols_containment_and_finding_attribution(cia_home):
    rid = "RUN-FS1"
    with session_scope(cia_home.database_path) as s:
        _run(s, rid)
        fid = _file(s, rid, "pkg/svc.py")
        _sym(s, rid, fid, "class", "Service", 1, 30)
        _sym(s, rid, fid, "method", "handle", 5, 12, parent="Service", complexity=12, params=2)
        _sym(s, rid, fid, "method", "save", 14, 20, parent="Service", complexity=3)
        _sym(s, rid, fid, "function", "helper", 32, 40, complexity=5)
        _finding_at(s, rid, fid, "high", 8)    # inside handle (innermost, within Service)
        _finding_at(s, rid, fid, "low", 2)     # inside Service body but no method
        _finding_at(s, rid, fid, "medium", 36)  # inside helper
        _finding_at(s, rid, fid, "critical", 50)  # outside every symbol -> module-level
        s.flush()
        d = build_file_symbols(s, rid, fid)

    f = d["file"]
    assert f["symbols"] == 4 and f["containers"] == 1 and f["functions"] == 1 and f["methods"] == 2
    assert f["max_complexity"] == 12 and f["findings_total"] == 4
    by = {x["name"]: x for x in d["symbols"]}
    # source order: Service, handle, save, helper
    assert [x["name"] for x in d["symbols"]] == ["Service", "handle", "save", "helper"]
    # methods nest under their class
    assert by["handle"]["depth"] == 1 and by["save"]["depth"] == 1
    assert by["Service"]["depth"] == 0 and by["Service"]["is_container"] is True
    assert by["helper"]["depth"] == 0 and by["helper"]["is_container"] is False
    # finding attributed to the innermost containing symbol
    assert by["handle"]["findings"] == 1 and by["handle"]["risk_band"] == "high"
    assert by["Service"]["findings"] == 1 and by["Service"]["severity"] == "low"
    assert by["helper"]["findings"] == 1 and by["helper"]["risk_band"] == "medium"
    assert by["save"]["findings"] == 0
    # the line-50 finding belongs to no symbol
    assert d["module_findings"] == 1 and d["module_risk_band"] == "high"
