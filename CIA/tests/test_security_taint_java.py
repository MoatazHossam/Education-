"""Tests for same-file cross-function Java taint (cia.security.taint_java)."""

from __future__ import annotations

from cia.security.taint_java import analyze_java_taint


def _cats(code: str) -> set[str]:
    return {r.category for r in analyze_java_taint(code)}


def _flows(code: str) -> set[str]:
    return {r.metadata.get("flow_kind") for r in analyze_java_taint(code)}


# ------------------------------------------------------------------ true positives
def test_owasp_style_sqli_same_method():
    code = (
        "public class T {\n"
        "  public void doPost(HttpServletRequest request, HttpServletResponse r) throws Exception {\n"
        "    String p = request.getParameter(\"id\");\n"
        "    String sql = \"SELECT * FROM u WHERE id = '\" + p + \"'\";\n"
        "    connection.prepareStatement(sql).executeQuery();\n"
        "  }\n}"
    )
    assert "sql_injection" in _cats(code)


def test_spring_requestparam_command_injection():
    code = (
        "@RestController class C {\n"
        "  @GetMapping(\"/run\") public String run(@RequestParam String host) throws Exception {\n"
        "    String cmd = \"ping -c1 \" + host;\n"
        "    Runtime.getRuntime().exec(cmd);\n"
        "    return \"ok\";\n"
        "  }\n}"
    )
    assert "command_injection" in _cats(code)


def test_cross_function_sqli():
    code = (
        "public class T {\n"
        "  void query(String sql) throws Exception { stmt.executeQuery(sql); }\n"
        "  public void doGet(HttpServletRequest request, HttpServletResponse resp) throws Exception {\n"
        "    String q = \"SELECT * FROM t WHERE a=\" + request.getParameter(\"a\");\n"
        "    query(q);\n"
        "  }\n}"
    )
    assert "sql_injection" in _cats(code)
    assert "argument_to_sink" in _flows(code)


def test_path_traversal_qualified_ctor():
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request, HttpServletResponse r) {\n"
        "    String f = request.getParameter(\"file\");\n"
        "    java.io.File file = new java.io.File(\"/data/\" + f);\n"
        "  }\n}"
    )
    assert "path_traversal" in _cats(code)


def test_reflected_xss_writer():
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request, HttpServletResponse response) throws Exception {\n"
        "    String name = request.getParameter(\"name\");\n"
        "    response.getWriter().println(\"<p>\" + name + \"</p>\");\n"
        "  }\n}"
    )
    assert "xss" in _cats(code)


# ------------------------------------------------------------------ true negatives
def test_safe_prepared_statement():
    code = (
        "public class T {\n"
        "  public void doPost(HttpServletRequest request, HttpServletResponse r) throws Exception {\n"
        "    String p = request.getParameter(\"id\");\n"
        "    PreparedStatement st = connection.prepareStatement(\"SELECT * FROM u WHERE id = ?\");\n"
        "    st.setString(1, p);\n"
        "    st.executeQuery();\n"
        "  }\n}"
    )
    assert analyze_java_taint(code) == []


def test_safe_numeric_sanitizer():
    code = (
        "@RestController class C {\n"
        "  @GetMapping(\"/n\") public void n(@RequestParam String secs) throws Exception {\n"
        "    int s = Integer.parseInt(secs);\n"
        "    Runtime.getRuntime().exec(\"sleep \" + s);\n"
        "  }\n}"
    )
    assert analyze_java_taint(code) == []


def test_safe_cross_function_parameterized():
    code = (
        "public class T {\n"
        "  void q(Connection c, String id) throws Exception {\n"
        "    PreparedStatement st = c.prepareStatement(\"SELECT * FROM t WHERE id = ?\");\n"
        "    st.setString(1, id);\n"
        "    st.executeQuery();\n"
        "  }\n"
        "  public void doGet(HttpServletRequest request, Connection c) throws Exception {\n"
        "    q(c, request.getParameter(\"id\"));\n"
        "  }\n}"
    )
    assert analyze_java_taint(code) == []


def test_safe_no_source():
    code = (
        "public class T {\n"
        "  void query(String sql) throws Exception { stmt.executeQuery(sql); }\n"
        "  public void init() throws Exception { query(\"SELECT 1\"); }\n}"
    )
    assert analyze_java_taint(code) == []


def test_java_param_name_is_last_identifier():
    # a helper whose sink uses its (bare) last-identifier parameter must be resolved cross-function
    code = (
        "public class T {\n"
        "  void run(final String cmd) throws Exception { Runtime.getRuntime().exec(cmd); }\n"
        "  public void h(HttpServletRequest request) throws Exception {\n"
        "    run(\"sh -c \" + request.getParameter(\"c\"));\n"
        "  }\n}"
    )
    assert "command_injection" in _cats(code)


# ------------------------------------------------------------------ category-specific sanitizers
def test_xss_safe_when_html_escaped_via_variable():
    # OWASP Benchmark shape: encode the value, store it, then write it (HtmlUtils / ESAPI / commons-lang)
    for enc in (
        "org.springframework.web.util.HtmlUtils.htmlEscape(param)",
        "org.owasp.esapi.ESAPI.encoder().encodeForHTML(param)",
        "org.apache.commons.lang.StringEscapeUtils.escapeHtml(param)",
        "org.apache.commons.lang3.StringEscapeUtils.escapeHtml4(param)",
    ):
        code = (
            "public class T {\n"
            "  public void doPost(HttpServletRequest request, HttpServletResponse response) throws Exception {\n"
            "    String param = request.getParameter(\"q\");\n"
            f"    String bar = {enc};\n"
            "    response.getWriter().print(bar);\n"
            "  }\n}"
        )
        assert "xss" not in _cats(code), enc


def test_xss_safe_when_html_escaped_inline():
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request, HttpServletResponse response) throws Exception {\n"
        "    String param = request.getParameter(\"q\");\n"
        "    response.getWriter().print(org.owasp.esapi.ESAPI.encoder().encodeForHTML(param));\n"
        "  }\n}"
    )
    assert "xss" not in _cats(code)


def test_html_encoder_does_not_sanitize_sqli():
    # category-specific: an HTML encoder stops XSS, NOT SQL injection — the SQLi finding must remain
    code = (
        "public class T {\n"
        "  public void doPost(HttpServletRequest request) throws Exception {\n"
        "    String param = request.getParameter(\"q\");\n"
        "    String bar = org.owasp.esapi.ESAPI.encoder().encodeForHTML(param);\n"
        "    stmt.executeQuery(\"SELECT * FROM users WHERE name = '\" + bar + \"'\");\n"
        "  }\n}"
    )
    assert "sql_injection" in _cats(code)


def test_html_encoder_on_error_message_does_not_hide_command_injection():
    # the sink input is raw; encodeForHTML is only applied to an unrelated error string
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request, HttpServletResponse response) throws Exception {\n"
        "    String param = request.getParameter(\"cmd\");\n"
        "    try {\n"
        "      Runtime.getRuntime().exec(\"ping \" + param);\n"
        "    } catch (Exception e) {\n"
        "      response.getWriter().println(org.owasp.esapi.ESAPI.encoder().encodeForHTML(e.getMessage()));\n"
        "    }\n"
        "  }\n}"
    )
    assert "command_injection" in _cats(code)


# ------------------------------------------------------------------ validator / coercion modelling
def test_enum_coercion_is_safe():
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request) throws Exception {\n"
        "    Status s = Status.valueOf(request.getParameter(\"s\"));\n"
        "    stmt.executeQuery(\"SELECT * FROM t WHERE st = \" + s);\n"
        "  }\n}"
    )
    assert analyze_java_taint(code) == []


def test_numeric_coercion_helpers_are_safe():
    for coerce in ("org.apache.commons.lang3.math.NumberUtils.toInt(request.getParameter(\"n\"))",
                   "Integer.parseUnsignedInt(request.getParameter(\"n\"))",
                   "com.google.common.primitives.Ints.tryParse(request.getParameter(\"n\"))"):
        code = (
            "public class T {\n"
            "  public void doGet(HttpServletRequest request) throws Exception {\n"
            f"    int n = {coerce};\n"
            "    Runtime.getRuntime().exec(\"ping -c \" + n);\n"
            "  }\n}"
        )
        assert analyze_java_taint(code) == [], coerce


def test_allowlist_strip_is_safe():
    # reassignment that strips every character outside an allow-list -> the result is constrained
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request) throws Exception {\n"
        "    String id = request.getParameter(\"id\");\n"
        "    id = id.replaceAll(\"[^0-9]\", \"\");\n"
        "    stmt.executeQuery(\"SELECT * FROM t WHERE id = \" + id);\n"
        "  }\n}"
    )
    assert analyze_java_taint(code) == []


def test_denylist_replace_is_not_treated_as_sanitiser():
    # a deny-list strip ([0-9], no caret) keeps injection metacharacters -> must still be flagged
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request) throws Exception {\n"
        "    String q = request.getParameter(\"q\");\n"
        "    q = q.replaceAll(\"[0-9]\", \"\");\n"
        "    stmt.executeQuery(\"SELECT * FROM t WHERE n = '\" + q + \"'\");\n"
        "  }\n}"
    )
    assert "sql_injection" in _cats(code)


def test_string_valueof_is_not_a_sanitiser():
    # String.valueOf only stringifies; it does not constrain the value, so the flow must still be flagged
    code = (
        "public class T {\n"
        "  public void doGet(HttpServletRequest request) throws Exception {\n"
        "    String q = String.valueOf(request.getParameter(\"q\"));\n"
        "    stmt.executeQuery(\"SELECT * FROM t WHERE n = '\" + q + \"'\");\n"
        "  }\n}"
    )
    assert "sql_injection" in _cats(code)


def test_empty_and_parse_safe():
    assert analyze_java_taint("") == []
    assert analyze_java_taint("public class { broken {{{ ;;;") == []
