"""Tests for the same-file (intra + cross-function) C# / .NET taint engine (``cia.security.taint_csharp``).

Mirrors ``test_security_taint_java``: each sink family has a tainted (flagged) and a sanitised/literal
(not flagged) case, plus the C#-specific concerns — interpolated and verbatim strings, ``[FromQuery]``
sources, EF Core raw vs the safe parameterising APIs, and category-specific XSS encoders.
"""

from __future__ import annotations

from cia.security.taint_csharp import analyze_csharp_taint


def _ids(src: str) -> list[str]:
    return [r.rule_id for r in analyze_csharp_taint(src)]


def _rules(src: str):
    return analyze_csharp_taint(src)


# --------------------------------------------------------------------------- SQL injection
def test_sqli_string_concatenation_is_flagged():
    src = """
class R { public void Get() {
  var id = Request.QueryString["id"];
  using var cmd = new SqlCommand("SELECT * FROM t WHERE id=" + id, conn);
  cmd.ExecuteReader();
}}"""
    assert "CIA-TAINT-CSHARP-SQLI" in _ids(src)


def test_sqli_string_interpolation_is_flagged():
    # The dominant C# SQLi shape: the tainted value sits INSIDE the $"..." string.
    src = """
class R { public void Get() {
  var id = Request.QueryString["id"];
  var sql = $"SELECT * FROM t WHERE id = {id}";
  var cmd = new SqlCommand(sql, conn);
}}"""
    assert "CIA-TAINT-CSHARP-SQLI" in _ids(src)


def test_sqli_command_text_assignment_is_flagged():
    src = """
class R { public void Get() {
  string name = Request.Form["name"];
  cmd.CommandText = "SELECT * FROM u WHERE n='" + name + "'";
}}"""
    assert "CIA-TAINT-CSHARP-SQLI" in _ids(src)


def test_sqli_dapper_query_is_flagged():
    src = """
class R { public void Get() {
  var q = Request.QueryString["q"];
  var rows = conn.Query<User>($"SELECT * FROM u WHERE name = {q}");
}}"""
    assert "CIA-TAINT-CSHARP-SQLI" in _ids(src)


def test_ef_core_from_sql_raw_is_flagged():
    src = """
class R { public void Get() {
  var id = Request.QueryString["id"];
  var u = ctx.Users.FromSqlRaw("SELECT * FROM Users WHERE Id=" + id);
}}"""
    assert "CIA-TAINT-CSHARP-SQLI" in _ids(src)


def test_ef_core_from_sql_interpolated_is_not_flagged():
    # FromSqlInterpolated / FromSql parameterise safely -> deliberately NOT a sink.
    src = """
class R { public void Get() {
  var id = Request.QueryString["id"];
  var u = ctx.Users.FromSqlInterpolated($"SELECT * FROM Users WHERE Id={id}");
}}"""
    assert _ids(src) == []


def test_sqli_sanitised_by_int_parse_is_not_flagged():
    src = """
class R { public void Get() {
  var id = int.Parse(Request.QueryString["id"]);
  var cmd = new SqlCommand("SELECT * FROM t WHERE id=" + id, conn);
}}"""
    assert _ids(src) == []


def test_sqli_constant_query_is_not_flagged():
    src = """
class R { public void Get() {
  var cmd = new SqlCommand("SELECT * FROM t WHERE id=1", conn);
}}"""
    assert _ids(src) == []


# --------------------------------------------------------------------------- OS command injection
def test_command_injection_process_start_is_flagged():
    src = """
class R { public void Get() {
  var c = Request.QueryString["c"];
  Process.Start("cmd.exe", c);
}}"""
    assert "CIA-TAINT-CSHARP-CMDI" in _ids(src)


def test_command_injection_psi_arguments_is_flagged():
    src = """
class R { public void Get() {
  var c = Request.QueryString["c"];
  var psi = new ProcessStartInfo();
  psi.Arguments = c;
}}"""
    assert "CIA-TAINT-CSHARP-CMDI" in _ids(src)


# --------------------------------------------------------------------------- path traversal
def test_path_traversal_file_read_is_flagged():
    src = """
class R { public void Get() {
  var f = Request.QueryString["f"];
  var txt = File.ReadAllText(f);
}}"""
    assert "CIA-TAINT-CSHARP-PATH" in _ids(src)


def test_path_traversal_verbatim_literal_is_not_flagged():
    src = r"""
class R { public void Get() {
  var txt = File.ReadAllText(@"C:\logs\app.txt");
}}"""
    assert _ids(src) == []


# --------------------------------------------------------------------------- SSRF
def test_ssrf_httpclient_is_flagged():
    src = """
class R { public async Task Get() {
  var u = Request.QueryString["u"];
  var body = await new HttpClient().GetStringAsync(u);
}}"""
    assert "CIA-TAINT-CSHARP-SSRF" in _ids(src)


# --------------------------------------------------------------------------- reflected XSS
def test_xss_response_write_is_flagged():
    src = """
class R { public void Get() {
  Response.Write(Request.QueryString["x"]);
}}"""
    assert "CIA-TAINT-CSHARP-XSS" in _ids(src)


def test_xss_html_encoded_is_not_flagged():
    # Category-specific: HtmlEncode neutralises the XSS sink only.
    src = """
class R { public void Get() {
  var x = Request.QueryString["x"];
  Response.Write(System.Web.HttpUtility.HtmlEncode(x));
}}"""
    assert _ids(src) == []


def test_html_encoder_safe_for_xss_but_not_for_sql():
    # The same HTML-encoded value is safe for XSS yet still dangerous in a SQL sink.
    src = """
class R { public void Get() {
  var x = Request.QueryString["x"];
  var e = System.Web.HttpUtility.HtmlEncode(x);
  Response.Write(e);
  var cmd = new SqlCommand("SELECT * FROM t WHERE n='" + e + "'", conn);
}}"""
    ids = _ids(src)
    assert "CIA-TAINT-CSHARP-XSS" not in ids
    assert "CIA-TAINT-CSHARP-SQLI" in ids


# --------------------------------------------------------------------------- sources
def test_fromquery_parameter_source_is_flagged():
    src = """
class R { public void Get([FromQuery] string q) {
  var cmd = new SqlCommand("SELECT * FROM t WHERE n='" + q + "'", conn);
}}"""
    assert "CIA-TAINT-CSHARP-SQLI" in _ids(src)


def test_plain_parameter_is_not_a_source():
    # An un-annotated parameter is NOT treated as a source (conservative model-binding stance).
    src = """
class R { public void Get(string q) {
  var cmd = new SqlCommand("SELECT * FROM t WHERE n='" + q + "'", conn);
}}"""
    assert _ids(src) == []


# --------------------------------------------------------------------------- cross-function
def test_cross_function_flow_is_flagged_as_ip():
    src = """
class R {
  void Run(string s) { var cmd = new SqlCommand(s, conn); cmd.ExecuteReader(); }
  public void Get() { var id = Request.QueryString["id"]; Run("x" + id); }
}"""
    ids = _ids(src)
    assert any(r.startswith("CIA-TAINT-CSHARP-IP-") for r in ids)


# --------------------------------------------------------------------------- metadata / robustness
def test_findings_carry_dataflow_basis_and_cia_scanner():
    src = """
class R { public void Get() {
  var id = Request.QueryString["id"];
  var cmd = new SqlCommand("SELECT * FROM t WHERE id=" + id, conn);
}}"""
    recs = _rules(src)
    assert recs
    rec = recs[0]
    assert rec.scanner == "cia"
    assert rec.metadata.get("basis") == "data_flow"
    assert rec.cwe == "CWE-89"


def test_never_raises_on_garbage():
    for junk in ("", "class {{{ ))) $\"{{{", "public void f( {", '@"unterminated', '$"{'):
        assert analyze_csharp_taint(junk) == []


# --------------------------------------------------------------------------- insecure deserialization (CWE-502)
def test_deserialization_binaryformatter_on_request_data_is_flagged():
    src = """
class R { public object Get(HttpRequest Request) {
  var ms = new MemoryStream(Convert.FromBase64String(Request.Form["blob"]));
  return new BinaryFormatter().Deserialize(ms);
}}"""
    recs = _rules(src)
    assert any(r.rule_id == "CIA-TAINT-CSHARP-DESER" and r.cwe == "CWE-502" for r in recs)


def test_deserialization_flagged_even_when_method_returns_object():
    # Regression: a C# method returning `object` was parsed as a type, not a function, so its body was skipped.
    src = """
class R { public object Load(HttpRequest Request) {
  return new BinaryFormatter().Deserialize((Stream)Request.Form["blob"]);
}}"""
    assert any(r.rule_id == "CIA-TAINT-CSHARP-DESER" for r in _rules(src))


def test_deserialization_typed_json_and_xml_are_not_flagged():
    # Type-bound deserializers cannot be coerced into arbitrary gadget types => not a taint sink here.
    for safe in (
        'return JsonConvert.DeserializeObject<Foo>(Request.Form["blob"]);',
        'return new JavaScriptSerializer().Deserialize<Foo>(Request.Form["blob"]);',
        'var ser = new XmlSerializer(typeof(Foo)); return (Foo)ser.Deserialize(input);',
    ):
        src = "class R { public object Get(HttpRequest Request, Stream input) { %s }}" % safe
        assert not any(r.category == "deserialization" for r in _rules(src)), safe


def test_deserialization_constant_payload_is_not_flagged():
    src = """
class R { public object Get() {
  var ms = new MemoryStream(File.ReadAllBytes("/etc/app/trusted.bin"));
  return new BinaryFormatter().Deserialize(ms);
}}"""
    # No request-derived data reaches the deserializer, so the data-flow engine stays quiet
    # (the mere use of BinaryFormatter is the pattern rule's job, not this engine's).
    assert not any(r.rule_id == "CIA-TAINT-CSHARP-DESER" for r in _rules(src))
