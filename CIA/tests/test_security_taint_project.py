"""Tests for project-level cross-file taint (cia.security.taint_project)."""

from __future__ import annotations

from sqlalchemy import select

from cia.database.models import SecurityFinding
from cia.database.session import session_scope
from cia.security.taint_project import analyze_csharp_project, analyze_java_project, analyze_js_project


def test_cross_file_sql_injection_through_helper():
    files = {
        "app/Handler.java": (
            "public class Handler {\n"
            "  public void doGet(HttpServletRequest request, HttpServletResponse response) throws Exception {\n"
            "    String param = request.getParameter(\"q\");\n"
            "    String sql = \"SELECT * FROM users WHERE name = '\" + param + \"'\";\n"
            "    DatabaseHelper.printResults(statement, sql, response);\n"
            "  }\n}"
        ),
        "app/DatabaseHelper.java": (
            "public class DatabaseHelper {\n"
            "  public static void printResults(Statement st, String sql, HttpServletResponse r) throws Exception {\n"
            "    st.executeQuery(sql);\n"
            "  }\n}"
        ),
    }
    res = analyze_java_project(files)
    assert len(res) == 1
    f = res[0]
    assert f.category == "sql_injection"
    assert f.path == "app/Handler.java"  # reported on the caller side
    assert f.metadata["callee"] == "printResults"
    assert f.metadata["callee_path"] == "app/DatabaseHelper.java"
    assert f.metadata["flow_kind"] == "cross_file_argument_to_sink"


def test_cross_file_multiline_sink():
    # the sink call spans several physical lines in the helper and the caller
    files = {
        "a/Ctrl.java": (
            "public class Ctrl {\n"
            "  public void h(HttpServletRequest request) throws Exception {\n"
            "    String p = request.getParameter(\"x\");\n"
            "    Exec.run(\n"
            "        \"ping -c1 \" + p);\n"
            "  }\n}"
        ),
        "a/Exec.java": (
            "public class Exec {\n"
            "  static void run(String cmd) throws Exception {\n"
            "    Runtime.getRuntime().exec(\n"
            "        cmd);\n"
            "  }\n}"
        ),
    }
    assert "command_injection" in {f.category for f in analyze_java_project(files)}


def test_cross_file_safe_when_helper_parameterizes():
    files = {
        "app/Handler.java": (
            "public class Handler {\n"
            "  public void doGet(HttpServletRequest request) throws Exception {\n"
            "    String id = request.getParameter(\"id\");\n"
            "    Dao.find(id);\n"
            "  }\n}"
        ),
        "app/Dao.java": (
            "public class Dao {\n"
            "  static void find(String id) throws Exception {\n"
            "    PreparedStatement st = conn.prepareStatement(\"SELECT * FROM t WHERE id = ?\");\n"
            "    st.setString(1, id);\n"
            "    st.executeQuery();\n"
            "  }\n}"
        ),
    }
    assert analyze_java_project(files) == []


def test_same_file_flow_is_not_reported_by_project_engine():
    # a purely same-file flow is covered per-file in scan_text; the project engine must not duplicate it
    files = {
        "a/X.java": (
            "public class X {\n"
            "  void q(String sql) throws Exception { stmt.executeQuery(sql); }\n"
            "  void doGet(HttpServletRequest request) throws Exception { q(\"SELECT \" + request.getParameter(\"a\")); }\n"
            "}"
        ),
    }
    assert analyze_java_project(files) == []


def test_ambiguous_name_is_not_resolved():
    # two different same-named helpers in different files -> ambiguous -> skipped (precision over recall)
    files = {
        "a/A.java": (
            "public class A {\n"
            "  void call(String s) throws Exception { log(s); }\n"  # safe helper named 'call'
            "  void h(HttpServletRequest request) throws Exception { call(request.getParameter(\"x\")); }\n}"
        ),
        "b/B.java": (
            "public class B {\n"
            "  void call(String s) throws Exception { stmt.executeQuery(s); }\n}"  # dangerous same name, other file
        ),
    }
    # 'call' is defined in both files; from A the same-file one wins (safe) -> no cross-file finding
    assert analyze_java_project(files) == []


def test_empty_and_broken_safe():
    assert analyze_java_project({}) == []
    assert analyze_java_project({"x.java": "public class { broken {{{ ;;;"}) == []


# ---- JS / TS cross-file --------------------------------------------------------------------------

def test_js_cross_file_command_injection_through_helper():
    files = {
        "routes.js": (
            "const { run } = require('./exec');\n"
            "function handler(req, res) {\n"
            "  const cmd = req.query.cmd;\n"
            "  run(cmd);\n"
            "}\n"
        ),
        "exec.js": (
            "const { exec } = require('child_process');\n"
            "function run(cmd) {\n"
            "  exec(cmd);\n"
            "}\n"
            "module.exports = { run };\n"
        ),
    }
    res = analyze_js_project(files)
    assert len(res) == 1
    f = res[0]
    assert f.category == "command_injection"
    assert f.path == "routes.js"  # reported on the caller side
    assert f.metadata["callee"] == "run"
    assert f.metadata["callee_path"] == "exec.js"
    assert f.rule_id == "CIA-TAINT-JS-XF-CMDI"


def test_js_cross_file_sql_injection_through_helper():
    files = {
        "api.js": (
            "const { find } = require('./db');\n"
            "function handler(req) {\n"
            "  const name = req.query.name;\n"
            "  find(name);\n"
            "}\n"
        ),
        "db.js": (
            "function find(name) {\n"
            "  connection.query(\"SELECT * FROM users WHERE name = '\" + name + \"'\");\n"
            "}\n"
            "module.exports = { find };\n"
        ),
    }
    res = analyze_js_project(files)
    assert {f.category for f in res} == {"sql_injection"}
    assert res[0].path == "api.js"


def test_js_cross_file_safe_when_helper_file_has_no_child_process():
    # the helper calls a local function named `exec`, NOT child_process.exec -> not a command sink
    files = {
        "routes.js": (
            "const { run } = require('./util');\n"
            "function handler(req) {\n"
            "  const x = req.query.x;\n"
            "  run(x);\n"
            "}\n"
        ),
        "util.js": (
            "function exec(c) { return c.length; }\n"   # local, unrelated `exec`
            "function run(cmd) {\n"
            "  exec(cmd);\n"
            "}\n"
            "module.exports = { run };\n"
        ),
    }
    assert analyze_js_project(files) == []


def test_js_ts_cross_boundary():
    # a .ts entry point flows into a .js helper (JS and TS share one project namespace)
    files = {
        "handler.ts": (
            "import { run } from './exec';\n"
            "export function handle(req: Request) {\n"
            "  const cmd: string = req.query.cmd;\n"
            "  run(cmd);\n"
            "}\n"
        ),
        "exec.js": (
            "const { execSync } = require('child_process');\n"
            "function run(cmd) {\n"
            "  execSync(cmd);\n"
            "}\n"
        ),
    }
    res = analyze_js_project(files)
    assert "command_injection" in {f.category for f in res}
    assert res[0].path == "handler.ts"


def test_js_same_file_flow_is_not_reported_by_project_engine():
    # a purely same-file flow is covered per-file in scan_text; the project engine must not duplicate it
    files = {
        "x.js": (
            "const { exec } = require('child_process');\n"
            "function q(cmd) { exec(cmd); }\n"
            "function handler(req) { q(req.query.c); }\n"
        ),
    }
    assert analyze_js_project(files) == []


def test_js_empty_and_broken_safe():
    assert analyze_js_project({}) == []
    assert analyze_js_project({"x.js": "function ( { broken {{{ ;;;"}) == []


# ---- C# cross-file --------------------------------------------------------------------------------
def test_csharp_cross_file_sql_injection_through_helper():
    files = {
        "Controller.cs": (
            "public class Ctrl {\n"
            "  public void Get() { var id = Request.QueryString[\"id\"]; Repo.Lookup(id); }\n"
            "}\n"
        ),
        "Repo.cs": (
            "public static class Repo {\n"
            "  public static void Lookup(string q) {\n"
            "    var cmd = new SqlCommand(\"SELECT * FROM t WHERE id=\" + q, conn); cmd.ExecuteReader();\n"
            "  }\n"
            "}\n"
        ),
    }
    res = analyze_csharp_project(files)
    assert res, "expected a cross-file C# SQLi finding"
    f = res[0]
    assert f.rule_id == "CIA-TAINT-CSHARP-XF-SQLI" and f.category == "sql_injection" and f.cwe == "CWE-89"
    assert f.path == "Controller.cs"  # reported on the caller side
    assert f.metadata.get("callee_path") == "Repo.cs"
    assert f.metadata.get("basis") == "cross_file_data_flow"


def test_csharp_cross_file_follows_interpolation_at_the_caller():
    files = {
        "Api.cs": (
            "public class Api {\n"
            "  public void Run() { var name = Request.Form[\"name\"]; Db.Exec($\"X {name}\"); }\n"
            "}\n"
        ),
        "Db.cs": "public static class Db { public static void Exec(string sql) { conn.Execute(sql); } }\n",
    }
    assert any(f.rule_id == "CIA-TAINT-CSHARP-XF-SQLI" for f in analyze_csharp_project(files))


def test_csharp_cross_file_safe_when_caller_sanitizes():
    files = {
        "C.cs": "public class C { public void Get() { var id = int.Parse(Request.QueryString[\"id\"]); Repo.Lookup(id); } }\n",
        "R.cs": "public static class Repo { public static void Lookup(string q) { var cmd = new SqlCommand(\"..\" + q, conn); } }\n",
    }
    assert analyze_csharp_project(files) == []


def test_csharp_same_file_flow_is_not_reported_by_project_engine():
    files = {
        "One.cs": (
            "public class One {\n"
            "  void Sink(string s) { var cmd = new SqlCommand(s, conn); }\n"
            "  public void Get() { var id = Request.QueryString[\"id\"]; Sink(id); }\n"
            "}\n"
        ),
    }
    assert analyze_csharp_project(files) == []  # same-file flow is covered per-file in scan_text


def test_csharp_empty_and_broken_safe():
    assert analyze_csharp_project({}) == []
    assert analyze_csharp_project({"x.cs": "public class { broken {{{ ;;; $\"{"}) == []


def test_csharp_cross_file_insecure_deserialization():
    files = {
        "Ctrl.cs": (
            "public class C {\n"
            "  public object Get(HttpRequest Request) { var b = Request.Form[\"blob\"]; return Helper.Load(b); }\n"
            "}\n"
        ),
        "Helper.cs": (
            "public static class Helper {\n"
            "  public static object Load(byte[] data) {\n"
            "    return new BinaryFormatter().Deserialize(new MemoryStream(data));\n"
            "  }\n"
            "}\n"
        ),
    }
    res = analyze_csharp_project(files)
    assert any(f.rule_id == "CIA-TAINT-CSHARP-XF-DESER" and f.cwe == "CWE-502" for f in res)


# ---- end-to-end through the pipeline (proves it reaches the DB that the dashboard reads) ----------

_JS_PROJECT = {
    "webapp/package.json": '{"name": "webapp", "version": "1.0.0"}\n',
    "webapp/routes.js": (
        "const { runCommand } = require('./exec');\n"
        "function handler(req, res) {\n"
        "  const cmd = req.query.cmd;\n"
        "  runCommand(cmd);\n"
        "}\n"
        "module.exports = { handler };\n"
    ),
    "webapp/exec.js": (
        "const { exec } = require('child_process');\n"
        "function runCommand(cmd) {\n"
        "  exec(cmd);\n"
        "}\n"
        "module.exports = { runCommand };\n"
    ),
}


def test_js_cross_file_finding_lands_in_db(cia_home, make_zip, run_pipeline_for):
    zip_path = make_zip(_JS_PROJECT, name="js_xf.zip")
    run_id = run_pipeline_for(
        zip_path, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "cia-taint")
        ).scalars().all()
    hits = [r for r in rows if r.rule_id == "CIA-TAINT-JS-XF-CMDI"]
    assert hits, f"expected a cross-file JS command-injection finding, got {[r.rule_id for r in rows]}"
    f = hits[0]
    assert f.finding_class == "vulnerability" and f.cwe == "CWE-78"
    assert f.path == "webapp/routes.js"  # reported on the caller side (what the dashboard shows)


def test_js_cross_file_respects_interproc_toggle(cia_home, make_zip, run_pipeline_for):
    cia_home.analysis.interprocedural_taint = False
    zip_path = make_zip(_JS_PROJECT, name="js_xf_off.zip")
    run_id = run_pipeline_for(
        zip_path, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(
            select(SecurityFinding).where(
                SecurityFinding.run_id == run_id, SecurityFinding.rule_id == "CIA-TAINT-JS-XF-CMDI")
        ).scalars().all()
    assert rows == []


_CSHARP_PROJECT = {
    "app/App.csproj": "<Project Sdk=\"Microsoft.NET.Sdk.Web\"></Project>\n",
    "app/Controller.cs": (
        "public class Ctrl {\n"
        "  public void Get() {\n"
        "    var id = Request.QueryString[\"id\"];\n"
        "    Repo.Lookup(id);\n"
        "  }\n"
        "}\n"
    ),
    "app/Repo.cs": (
        "public static class Repo {\n"
        "  public static void Lookup(string q) {\n"
        "    var cmd = new SqlCommand(\"SELECT * FROM t WHERE id=\" + q, conn);\n"
        "    cmd.ExecuteReader();\n"
        "  }\n"
        "}\n"
    ),
}


def test_csharp_cross_file_finding_lands_in_db(cia_home, make_zip, run_pipeline_for):
    zip_path = make_zip(_CSHARP_PROJECT, name="cs_xf.zip")
    run_id = run_pipeline_for(
        zip_path, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "cia-taint")
        ).scalars().all()
    hits = [r for r in rows if r.rule_id == "CIA-TAINT-CSHARP-XF-SQLI"]
    assert hits, f"expected a cross-file C# SQLi finding, got {[r.rule_id for r in rows]}"
    f = hits[0]
    assert f.finding_class == "vulnerability" and f.cwe == "CWE-89"
    assert f.path == "app/Controller.cs"  # reported on the caller side (what the dashboard shows)
