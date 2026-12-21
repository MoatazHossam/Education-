"""Tests for project-level cross-file taint (cia.security.taint_project)."""

from __future__ import annotations

from cia.security.taint_project import analyze_java_project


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
