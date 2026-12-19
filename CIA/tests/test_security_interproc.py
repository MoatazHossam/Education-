"""Interprocedural / cross-file Python taint analysis (security roadmap P3-2).

Unit tests exercise the pure analyzer (``analyze_project_taint``); the last test runs a real pipeline
(static analysis + security phase) over a synthetic multi-file project and asserts the ``cia-taint``
finding lands in the database.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from cia.database.models import SecurityFinding
from cia.database.session import session_scope
from cia.security.interproc import analyze_project_taint


def _f(files: dict[str, str]):
    return analyze_project_taint(files)


def _tuples(files: dict[str, str]):
    return sorted((f.rule_id, f.kind, f.confidence, f.path, f.cwe) for f in _f(files))


# ------------------------------------------------------------------ cross-function flows fire
def test_return_flow_same_file():
    files = {"a.py": ('def get(request):\n'
                      '    return request.args["x"]\n'
                      'def v(request):\n'
                      '    y = get(request)\n'
                      '    cur.execute("SELECT " + y)\n')}
    out = _f(files)
    assert len(out) == 1
    f = out[0]
    assert (f.rule_id, f.kind, f.confidence, f.cwe, f.category) == (
        "CIA-TAINT-IP-SQLI", "return_flow", "medium", "CWE-89", "sql_injection")
    assert f.path == "a.py" and f.callee_qual == "a.py::get"


def test_arg_to_sink_same_file():
    files = {"a.py": ('import os\n'
                      'def run_cmd(c):\n'
                      '    os.system(c)\n'
                      'def v(request):\n'
                      '    run_cmd(request.args["x"])\n')}
    out = _f(files)
    assert len(out) == 1
    assert out[0].rule_id == "CIA-TAINT-IP-CMDI" and out[0].kind == "arg_to_sink"
    assert out[0].cwe == "CWE-78" and out[0].confidence == "medium"
    assert out[0].callee_qual == "a.py::run_cmd"


def test_cross_file_two_hops_is_low_confidence():
    files = {
        "src.py": 'def read_input(request):\n    return request.args["x"]\n',
        "sink.py": 'import os\ndef shell(c):\n    os.system(c)\n',
        "view.py": ('from src import read_input\nfrom sink import shell\n'
                    'def handler(request):\n    shell(read_input(request))\n'),
    }
    out = _f(files)
    assert len(out) == 1
    f = out[0]
    assert f.rule_id == "CIA-TAINT-IP-CMDI" and f.kind == "arg_to_sink"
    assert f.path == "view.py" and f.confidence == "low"  # resolution crossed files
    assert f.callee_qual == "sink.py::shell" and f.callee_path == "sink.py"


def test_transitive_arg_to_sink_three_hops():
    files = {"a.py": ('import os\n'
                      'def c_sink(x):\n    os.system(x)\n'
                      'def b_mid(y):\n    c_sink(y)\n'
                      'def a_handler(request):\n    b_mid(request.args["z"])\n')}
    out = _f(files)
    assert len(out) == 1 and out[0].rule_id == "CIA-TAINT-IP-CMDI"
    assert out[0].callee_qual == "a.py::b_mid"  # reported at the first cross-function hop


def test_transitive_return_flow():
    files = {"a.py": ('def raw(request):\n    return request.args["x"]\n'
                      'def wrap(request):\n    return raw(request)\n'
                      'def v(request):\n    q = wrap(request)\n    eval(q)\n')}
    out = _f(files)
    assert len(out) == 1 and out[0].rule_id == "CIA-TAINT-IP-CODE" and out[0].cwe == "CWE-95"
    assert out[0].kind == "return_flow"


def test_method_self_binding():
    files = {"a.py": ('class Repo:\n'
                      '    def run(self, sql):\n        cur.execute(sql)\n'
                      '    def handle(self, request):\n        self.run(request.args["x"])\n')}
    out = _f(files)
    assert len(out) == 1 and out[0].rule_id == "CIA-TAINT-IP-SQLI" and out[0].kind == "arg_to_sink"


def test_keyword_argument_binding():
    files = {"a.py": ('import os\n'
                      'def run_cmd(c):\n    os.system(c)\n'
                      'def v(request):\n    run_cmd(c=request.args["x"])\n')}
    assert [f.rule_id for f in _f(files)] == ["CIA-TAINT-IP-CMDI"]


# ------------------------------------------------------------------ safe / uncertain code is NOT flagged
def test_sanitized_argument_is_safe():
    files = {"a.py": ('import os\n'
                      'def run_cmd(c):\n    os.system(c)\n'
                      'def v(request):\n    run_cmd(int(request.args["x"]))\n')}
    assert _f(files) == []


def test_parameterised_query_through_call_is_safe():
    files = {"a.py": ('def run_query(sql, params):\n    cur.execute(sql, params)\n'
                      'def v(request):\n    run_query("SELECT * FROM t WHERE x=%s", (request.args["x"],))\n')}
    assert _f(files) == []  # taint reaches the params tuple, not the query string (first arg)


def test_ambiguous_cross_file_name_is_skipped():
    files = {
        "a.py": 'import os\ndef run(c):\n    os.system(c)\n',
        "b.py": 'def run(c):\n    return 1\n',          # a second, unrelated run() elsewhere
        "v.py": 'def h(request):\n    run(request.args["x"])\n',
    }
    assert _f(files) == []  # name resolves to >1 definition across files -> not resolved


def test_pure_intraprocedural_is_not_reported_here():
    # The per-function pass (cia.security.taint) owns this; the interprocedural pass must not duplicate it.
    files = {"a.py": 'import os\ndef v(request):\n    os.system(request.args["x"])\n'}
    assert _f(files) == []


def test_unknown_callee_does_not_propagate():
    files = {"a.py": ('import os\n'
                      'def v(request):\n    y = some_external_lib(request.args["x"])\n    os.system(y)\n')}
    assert _f(files) == []  # unknown function: conservatively no taint propagation


def test_reassignment_clears_taint():
    files = {"a.py": ('def get(request):\n    return request.args["x"]\n'
                      'def v(request):\n    y = get(request)\n    y = "safe"\n    cur.execute("SELECT " + y)\n')}
    assert _f(files) == []


# ------------------------------------------------------------------ robustness
def test_syntax_error_and_empty_yield_nothing():
    assert analyze_project_taint({}) == []
    assert analyze_project_taint({"bad.py": "def (:\n  oops"}) == []


def test_recursion_does_not_hang():
    files = {"a.py": ('def ping(request):\n    return pong(request)\n'
                      'def pong(request):\n    return ping(request)\n')}
    assert analyze_project_taint(files) == []  # mutual recursion, no source/sink -> terminates, no findings


def test_findings_are_deduplicated_per_flow():
    files = {"a.py": ('import os\n'
                      'def run_cmd(c):\n    os.system(c)\n'
                      'def v(request):\n    x = request.args["x"]\n    if x:\n        run_cmd(x)\n')}
    # The call sits inside an if-block; the analyzer visits it more than once but reports one finding.
    assert len([f for f in _f(files) if f.rule_id == "CIA-TAINT-IP-CMDI"]) == 1


# ------------------------------------------------------------------ end-to-end through the pipeline
_PROJECT = {
    "myapp/pyproject.toml": '[project]\nname = "myapp"\nversion = "0.1.0"\n',
    "myapp/reader.py": 'def read_user_value(request):\n    return request.args["q"]\n',
    "myapp/db.py": ('def run_query(sql_fragment):\n'
                    '    cursor.execute("SELECT * FROM t WHERE x = " + sql_fragment)\n'),
    "myapp/view.py": ('from myapp.reader import read_user_value\n'
                      'from myapp.db import run_query\n'
                      'def handle(request):\n    run_query(read_user_value(request))\n'),
}


def test_interproc_finding_lands_in_db(cia_home, make_zip, run_pipeline_for):
    zip_path = make_zip(_PROJECT, name="interproc.zip")
    run_id = run_pipeline_for(
        zip_path, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "cia-taint")
        ).scalars().all()
        hits = [r for r in rows if r.rule_id == "CIA-TAINT-IP-SQLI"]
        assert hits, f"expected an interprocedural SQLi finding, got {[r.rule_id for r in rows]}"
        f = hits[0]
        assert f.finding_class == "vulnerability" and f.cwe == "CWE-89"
        assert Path(f.path).name == "view.py"
        assert "db.py::run_query" in (f.description or "")


def test_interproc_can_be_disabled(cia_home, make_zip, run_pipeline_for):
    cia_home.analysis.interprocedural_taint = False
    zip_path = make_zip(_PROJECT, name="interproc_off.zip")
    run_id = run_pipeline_for(
        zip_path, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "cia-taint")
        ).scalars().all()
    assert rows == []
