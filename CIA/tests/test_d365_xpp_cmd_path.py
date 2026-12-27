"""X++ command-injection, path-traversal, SSRF, LDAP/AD-injection, XSS, XPath-injection, open-redirect,
e-mail/SMTP-header-injection, log-injection and format-string taint, hard-coded cryptographic keys, sensitive data
in logs, dangerous privilege assertion, exception exposure, missing authorization on an entry point,
insecure temporary file, unsafe-XML (XXE) configuration,
cross-company (legal-entity isolation) access, query range injection, direct-SQL (AOS security bypass), unsafe
reflection, insecure deserialization, weak cryptography, hard-coded credentials, insecure randomness (weak PRNG),
the unified X++ security finder and comment stripping.

See cia/d365/rules.find_dynamic_cmd / find_dynamic_path / find_dynamic_ssrf / find_dynamic_ldap / find_dynamic_xss /
find_dynamic_xpath / find_dynamic_redirect / find_dynamic_mailheader / find_dynamic_loginject / find_dynamic_formatstr /
find_xpp_cryptokey / find_xpp_logleak / find_xpp_privassert / find_xpp_excexpose / find_xpp_xxe / find_xpp_xcompany /
find_xpp_qrange / find_xpp_directsql / find_xpp_reflection /
find_xpp_deserialization / find_xpp_weakcrypto / find_xpp_hardcred / find_xpp_weakrand / find_xpp_security and the
d365 phase (XPP-SEC-CMDI / -PATH / -SSRF / -LDAP / -XSS / -XPATH / -REDIRECT / -MAILHEADER / -LOGINJECT / -FORMATSTR /
-CRYPTOKEY / -LOGLEAK / -PRIVASSERT / -EXCEXPOSE / -XXE / -XCOMPANY / -QRANGE / -DIRECTSQL / -REFLECT / -DESER /
-WEAKCRYPTO / -HARDCRED / -WEAKRAND)."""

from __future__ import annotations

from cia.d365.rules import (
    find_dynamic_cmd,
    find_dynamic_formatstr,
    find_dynamic_ldap,
    find_dynamic_loginject,
    find_dynamic_mailheader,
    find_dynamic_path,
    find_dynamic_redirect,
    find_dynamic_sql,
    find_dynamic_ssrf,
    find_dynamic_xpath,
    find_dynamic_xss,
    find_xpp_cryptokey,
    find_xpp_deserialization,
    find_xpp_directsql,
    find_xpp_entryauth,
    find_xpp_excexpose,
    find_xpp_hardcred,
    find_xpp_injections,
    find_xpp_logleak,
    find_xpp_privassert,
    find_xpp_qrange,
    find_xpp_reflection,
    find_xpp_security,
    find_xpp_tempfile,
    find_xpp_weakcrypto,
    find_xpp_weakrand,
    find_xpp_xcompany,
    find_xpp_xxe,
)


# ----------------------------------------------------------------- command injection (CWE-78)
def test_cmd_injection_tainted_via_args_and_form():
    # command line concatenated from args.parm() -> tainted
    r = find_dynamic_cmd('void r(Args _args){ WinAPI::createProcess("cmd.exe /c " + _args.parm()); }')
    assert r == [{"line": 1, "tainted": True, "sink": "WinAPI::createProcess"}]
    # .NET Process::Start with the *arguments* parameter built from a form control (all args scanned)
    r = find_dynamic_cmd('void r(FormStringControl fsc){ System.Diagnostics.Process::Start("app.exe", "/f " + fsc.valueStr()); }')
    assert r and r[0]["tainted"] is True


def test_cmd_injection_pattern_without_source():
    r = find_dynamic_cmd('void r(){ WinAPIServer::createProcess("tool.exe " + fileName); }')
    assert r == [{"line": 1, "tainted": False, "sink": "WinAPIServer::createProcess"}]


def test_cmd_injection_safe_literal():
    assert find_dynamic_cmd('void r(){ WinAPI::createProcess("notepad.exe"); }') == []
    assert find_dynamic_cmd('void r(){ System.Diagnostics.Process::Start("app.exe"); }') == []


# ----------------------------------------------------------------- path traversal (CWE-22)
def test_path_traversal_tainted_and_safe():
    r = find_dynamic_path('void r(FormStringControl fsc){ new TextIo("uploads/" + fsc.valueStr(), "R"); }')
    assert r == [{"line": 1, "tainted": True, "sink": "TextIo"}]
    # System.IO surface
    assert find_dynamic_path('void r(Args _args){ System.IO.File::ReadAllText("base/" + _args.parm()); }')[0]["tainted"] is True
    # safe: a fixed literal path
    assert find_dynamic_path('void r(){ new TextIo("uploads/fixed.txt", "R"); }') == []
    # dynamic but no known user-input source -> pattern, not tainted
    assert find_dynamic_path('void r(){ new BinaryIo("base/" + fileId, "R"); }') == [{"line": 1, "tainted": False, "sink": "BinaryIo"}]


# ----------------------------------------------------------------- variable scoping (regression)
def test_variable_lookup_is_scoped_to_nearest_preceding_assignment():
    # Two methods in one element both use a local `sql`; the safe method must NOT inherit the other's dynamic build.
    src = (
        "class C {\n"
        "  void vuln(Args _args){ str sql = \"select * from T where k=\" + _args.parm(); stmt.executeQuery(sql); }\n"
        "  void safe(){ str sql = \"select * from T\"; stmt.executeQuery(sql); }\n"
        "}\n"
    )
    hits = [h for h in find_xpp_injections(src) if h["category"] == "sql_injection"]
    assert len(hits) == 1 and hits[0]["tainted"] is True  # only the vuln method's executeQuery


def test_later_safe_reassignment_overrides_earlier_dynamic_build():
    src = 'void r(Args _args){ str s = "x" + _args.parm(); s = "select 1"; stmt.executeQuery(s); }'
    # nearest preceding assignment before the sink is the safe literal -> not flagged
    assert find_xpp_injections(src) == []


# ----------------------------------------------------------------- SSRF (CWE-918)
def test_ssrf_concatenated_url_with_source():
    # a http:// prefix concatenated with user input: the // inside the string must not hide the concatenation
    r = find_dynamic_ssrf('void r(Args _args){ new System.Net.WebClient().DownloadString("http://svc/api?u=" + _args.parm()); }')
    assert r == [{"line": 1, "tainted": True, "sink": "DownloadString"}]


def test_ssrf_direct_input_url_is_tainted():
    # the entire URL is a user-input value, with no concatenation -> the classic SSRF shape
    r = find_dynamic_ssrf('void r(FormStringControl fsc){ System.Net.WebRequest::Create(fsc.valueStr()); }')
    assert r == [{"line": 1, "tainted": True, "sink": "System.Net.WebRequest::Create"}]
    # HttpClient async method
    assert find_dynamic_ssrf('void r(Args _args){ client.GetStringAsync(_args.parm()); }')[0]["tainted"] is True


def test_ssrf_safe_and_pattern():
    # safe: a fixed literal URL (https:// must parse cleanly and not be flagged)
    assert find_dynamic_ssrf('void r(){ new System.Net.WebClient().DownloadString("https://api.example.com/health"); }') == []
    # dynamic URL with no known user-input source -> pattern, not tainted
    assert find_dynamic_ssrf('void r(){ client.GetAsync("http://" + hostVar); }') == [{"line": 1, "tainted": False, "sink": "GetAsync"}]


# ----------------------------------------------------------------- comment stripping is string-aware
def test_double_slash_inside_string_does_not_truncate_analysis():
    # the // of http:// used to be treated as a line comment, hiding the rest of the line (incl. the concat)
    assert find_dynamic_cmd('void r(FormStringControl fsc){ WinAPI::shellExecute("http://" + fsc.valueStr()); }') == [
        {"line": 1, "tainted": True, "sink": "WinAPI::shellExecute"}
    ]
    # a real // comment after the statement is still stripped and must not affect the (clean) finding
    assert find_dynamic_sql('void r(Args _args){ stmt.executeQuery("select * from T where k=" + _args.parm()); // note\n}') == [
        {"line": 1, "tainted": True, "sink": "executeQuery"}
    ]


# ----------------------------------------------------------------- unsafe XML / XXE (CWE-611)
def test_xxe_dtd_processing_parse_is_flagged():
    r = find_xpp_xxe('void r(){ settings.set_DtdProcessing(System.Xml.DtdProcessing::Parse); }')
    assert r == [{"line": 1, "tainted": False, "sink": "DtdProcessing", "category": "xxe", "cwe": "CWE-611",
                  "rule_id": "XPP-SEC-XXE", "basis": "pattern", "detection": True}]
    # property-assignment form is equivalent
    assert find_xpp_xxe('void r(){ settings.DtdProcessing = System.Xml.DtdProcessing::Parse; }')[0]["sink"] == "DtdProcessing"


def test_xxe_nonnull_resolver_is_flagged():
    assert find_xpp_xxe('void r(){ doc.set_XmlResolver(new System.Xml.XmlUrlResolver()); }')[0]["rule_id"] == "XPP-SEC-XXE"


def test_xxe_hardened_config_is_safe():
    # DtdProcessing Prohibit/Ignore and XmlResolver null are the hardened forms -> not flagged
    assert find_xpp_xxe('void r(){ settings.set_DtdProcessing(System.Xml.DtdProcessing::Prohibit); }') == []
    assert find_xpp_xxe('void r(){ doc.set_XmlResolver(null); }') == []
    assert find_xpp_xxe('void r(){ doc.XmlResolver = null; }') == []


def test_xxe_comparison_and_read_are_not_flagged():
    # an == comparison is not an assignment, and a bare property read sets nothing
    assert find_xpp_xxe('void r(){ if (settings.DtdProcessing == System.Xml.DtdProcessing::Parse) {} }') == []
    assert find_xpp_xxe('void r(){ x = settings.DtdProcessing; }') == []


def test_find_xpp_security_merges_injection_and_xxe():
    src = 'void r(Args _args){ stmt.executeQuery("s" + _args.parm()); doc.set_XmlResolver(new System.Xml.XmlUrlResolver()); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-SQLI"]["basis"] == "data_flow" and by_rule["XPP-SEC-SQLI"]["detection"] is True
    assert by_rule["XPP-SEC-XXE"]["basis"] == "pattern" and by_rule["XPP-SEC-XXE"]["tainted"] is False
    assert by_rule["XPP-SEC-XXE"]["detection"] is True  # XXE is a config finding, counted even though not tainted


# ----------------------------------------------------------------- cross-company isolation (CWE-284)
def test_xcompany_unrestricted_select_is_a_pattern_candidate():
    r = find_xpp_xcompany("void r(){ while select crossCompany custTable where custTable.Balance > 0 {} }")
    assert r == [{"line": 1, "tainted": False, "sink": "crossCompany", "category": "cross_company", "cwe": "CWE-284",
                  "rule_id": "XPP-SEC-XCOMPANY", "basis": "pattern", "detection": True}]


def test_xcompany_restricted_select_is_safe():
    # a crossCompany : <container> restriction, or an explicit dataAreaId filter, is the hardened form
    assert find_xpp_xcompany("void r(){ container c; while select crossCompany : c custTable {} }") == []
    assert find_xpp_xcompany('void r(){ while select crossCompany custTable where custTable.DataAreaId == "usmf" {} }') == []


def test_xcompany_changecompany_from_input_is_data_flow():
    direct = find_xpp_xcompany("void r(Args _args){ changeCompany(_args.parm()){} }")
    assert direct[0]["sink"] == "changeCompany" and direct[0]["tainted"] is True and direct[0]["basis"] == "data_flow"
    # input laundered through a local variable is still traced to the getter
    via_var = find_xpp_xcompany("void r(FormStringControl fsc){ str co; co = fsc.valueStr(); changeCompany(co){} }")
    assert via_var and via_var[0]["rule_id"] == "XPP-SEC-XCOMPANY"


def test_xcompany_changecompany_literal_or_noninput_is_not_flagged():
    # a hardcoded company is a BP smell (XPP-BP-004), not a dynamic isolation bypass
    assert find_xpp_xcompany('void r(){ changeCompany("USMF"){} }') == []
    # a dynamic but non-input company (e.g. iterating a record's dataAreaId) is left alone to keep precision high
    assert find_xpp_xcompany("void r(){ changeCompany(custTable.DataAreaId){} }") == []


def test_find_xpp_security_merges_xcompany():
    src = "void r(Args _args){ changeCompany(_args.parm()){} while select crossCompany custTable {} }"
    hits = {(h["rule_id"], h["sink"]): h for h in find_xpp_security(src)}
    assert hits[("XPP-SEC-XCOMPANY", "changeCompany")]["basis"] == "data_flow"
    assert hits[("XPP-SEC-XCOMPANY", "crossCompany")]["basis"] == "pattern"


# ----------------------------------------------------------------- query range injection (CWE-89)
def test_qrange_input_into_range_value_is_flagged():
    r = find_xpp_qrange("void r(Args _args){ qbds.addRange(fieldNum(CustTable,AccountNum)).value(_args.parm()); }")
    assert r == [{"line": 1, "tainted": True, "sink": "QueryBuildRange.value", "category": "query_injection",
                  "cwe": "CWE-89", "rule_id": "XPP-SEC-QRANGE", "basis": "data_flow", "detection": True}]
    # the same through a declared QueryBuildRange variable, and via findOrCreateRange / addQueryFilter
    assert find_xpp_qrange("void r(FormStringControl fsc){ QueryBuildRange qbr; qbr = qbds.addRange(f); qbr.value(fsc.valueStr()); }")
    assert find_xpp_qrange("void r(Args _args){ SysQuery::findOrCreateRange(qbds, f).value(_args.parm()); }")
    assert find_xpp_qrange("void r(Args _args){ query.addQueryFilter(qbds, fs).value(_args.parm()); }")


def test_qrange_escaped_value_is_safe():
    # queryValue() / SysQuery::value() are the escaping sanitizers -- inline or laundered through a variable
    assert find_xpp_qrange("void r(Args _args){ qbds.addRange(f).value(queryValue(_args.parm())); }") == []
    assert find_xpp_qrange("void r(Args _args){ qbds.addRange(f).value(SysQuery::value(_args.parm())); }") == []
    assert find_xpp_qrange(
        "void r(Args _args){ QueryBuildRange qbr; str v; v = queryValue(_args.parm()); qbr = qbds.addRange(f); qbr.value(v); }") == []


def test_qrange_literal_and_non_range_value_not_flagged():
    assert find_xpp_qrange('void r(){ qbds.addRange(f).value("Open"); }') == []  # no user input
    assert find_xpp_qrange("void r(Args _args){ myObj.value(_args.parm()); }") == []  # .value() not on a query range


def test_qrange_http_getter_placed_raw_is_flagged():
    # request.queryValue(...) is an HTTP getter (a source); placed raw into a range it is still injectable, and
    # must not be mistaken for the escaping global queryValue()
    assert find_xpp_qrange('void r(){ qbds.addRange(f).value(request.queryValue("id")); }')[0]["rule_id"] == "XPP-SEC-QRANGE"


def test_qrange_multi_hop_laundered_input_flagged():
    # user input copied through intermediate locals before reaching the range is still caught
    two = find_xpp_qrange(
        "void r(Args _args)\n{\n  str raw = _args.parm();\n  str f = raw;\n"
        "  QueryBuildRange qbr = qbds.addRange(fieldNum(CustTable, AccountNum));\n  qbr.value(f);\n}\n")
    assert len(two) == 1 and two[0]["line"] == 6 and two[0]["cwe"] == "CWE-89" and two[0]["basis"] == "data_flow"
    three = find_xpp_qrange(
        "void r(Args _args)\n{\n  str a = _args.parm();\n  str b = a;\n  str c = b;\n"
        "  QueryBuildRange qbr = qbds.addRange(f);\n  qbr.value(c);\n}\n")
    assert len(three) == 1 and three[0]["line"] == 7


def test_qrange_multi_hop_sanitised_or_literal_or_cycle_not_flagged():
    for src in (
        # escaped partway along the chain
        "void r(Args _args)\n{\n  str raw = _args.parm();\n  str f = SysQuery::value(raw);\n  QueryBuildRange qbr = qbds.addRange(x);\n  qbr.value(f);\n}\n",
        # a literal laundered through locals reaches no source
        'void r()\n{\n  str a = "1001";\n  str b = a;\n  QueryBuildRange qbr = qbds.addRange(x);\n  qbr.value(b);\n}\n',
        # a reference cycle must terminate and reach no source
        "void r()\n{\n  str a = b;\n  str b = a;\n  QueryBuildRange qbr = qbds.addRange(x);\n  qbr.value(b);\n}\n",
    ):
        assert find_xpp_qrange(src) == []


def test_find_xpp_security_merges_qrange():
    src = 'void r(Args _args){ stmt.executeQuery("s" + _args.parm()); qbds.addRange(f).value(_args.parm()); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-SQLI"]["category"] == "sql_injection"
    assert by_rule["XPP-SEC-QRANGE"]["category"] == "query_injection" and by_rule["XPP-SEC-QRANGE"]["basis"] == "data_flow"


# ----------------------------------------------------------------- direct SQL / AOS security bypass (CWE-285)
def test_directsql_connection_classes_flagged_as_pattern():
    # new Connection() -- a direct ADO connection to the AX database, always a pattern candidate (never taint)
    assert find_xpp_directsql("void r(){ Connection c = new Connection(); }") == [
        {"line": 1, "tainted": False, "sink": "Connection", "category": "direct_sql", "cwe": "CWE-285",
         "rule_id": "XPP-SEC-DIRECTSQL", "basis": "pattern", "detection": True}]
    # new UserConnection(), even nested inside a Statement, and regardless of casing
    assert find_xpp_directsql("void r(){ Statement s = new Statement(new UserConnection()); }")[0]["sink"] == "UserConnection"
    assert find_xpp_directsql("void r(){ new userconnection(); }")  # X++ is case-insensitive


def test_directsql_typed_query_and_external_odbc_not_flagged():
    # the typed query API goes through the AOS (table/record/field security) -- no bypass
    assert find_xpp_directsql("void r(Query q){ QueryRun qr = new QueryRun(q); }") == []
    assert find_xpp_directsql("void r(){ Query q = new Query(); }") == []
    # OdbcConnection targets an *external* database, where the AOS security model does not apply
    assert find_xpp_directsql("void r(LoginProperty lp){ OdbcConnection o = new OdbcConnection(lp); }") == []


def test_directsql_in_comment_not_flagged():
    assert find_xpp_directsql('void r(){ /* avoid new Connection() */ select custTable; }') == []


def test_directsql_cross_line_handed_in_connection_flagged():
    # The kernel connection arrives as a parameter (no `new` in view); only createStatement() reveals the bypass.
    src = (
        "public void run(Connection _conn)\n"
        "{\n"
        "    Statement stmt = _conn.createStatement();\n"
        "    stmt.executeUpdate('UPDATE CustTable SET CreditMax = 0');\n"
        "}\n"
    )
    hits = find_xpp_directsql(src)
    assert len(hits) == 1
    assert hits[0]["line"] == 3 and hits[0]["sink"] == "createStatement"
    assert hits[0]["category"] == "direct_sql" and hits[0]["cwe"] == "CWE-285"
    assert hits[0]["rule_id"] == "XPP-SEC-DIRECTSQL" and hits[0]["basis"] == "pattern"
    # A kernel connection declared as a field, reached from a method body, is caught the same way.
    field_src = "class Foo\n{\n    UserConnection conn;\n    void doWork()\n    {\n        Statement s = conn.createStatement();\n    }\n}\n"
    assert [h["line"] for h in find_xpp_directsql(field_src)] == [6]


def test_directsql_cross_line_dedup_and_safe_createstatement():
    # Built with `new ...Connection()` in scope -> flagged once at the instantiation line; the later
    # createStatement on the same connection is NOT double-counted.
    new_src = (
        "void r()\n{\n    Connection connection = new Connection();\n"
        "    Statement stmt = connection.createStatement();\n"
        "    stmt.executeQuery('SELECT AccountNum FROM CustTable');\n}\n"
    )
    hits = find_xpp_directsql(new_src)
    assert [(h["line"], h["sink"]) for h in hits] == [(3, "Connection")]
    for safe in (
        # OdbcConnection handed in -> external DB, createStatement is not an AOS bypass.
        "void r(OdbcConnection _odbc)\n{\n    Statement s = _odbc.createStatement();\n}\n",
        # createStatement on a name that is not a tracked kernel connection -> no blanket flag.
        "void r()\n{\n    Statement s = qr.createStatement();\n}\n",
        # the X++ query framework (QueryRun) must never be read as kernel SQL.
        "void r(Query q)\n{\n    QueryRun qr = new QueryRun(q);\n    while (qr.next()) {}\n}\n",
    ):
        assert find_xpp_directsql(safe) == []


def test_find_xpp_security_merges_directsql():
    # a direct UserConnection carrying dynamic SQL is BOTH a direct-SQL bypass and a SQL-injection candidate
    src = 'void r(Args _a){ Statement s = new Statement(new UserConnection()); s.executeQuery("x" + _a.parm()); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-DIRECTSQL"]["category"] == "direct_sql"
    assert by_rule["XPP-SEC-DIRECTSQL"]["cwe"] == "CWE-285" and by_rule["XPP-SEC-DIRECTSQL"]["basis"] == "pattern"
    assert "XPP-SEC-SQLI" in by_rule  # the injection dimension is still reported independently


# ----------------------------------------------------------------- unsafe reflection (CWE-470)
def test_reflection_input_chosen_class_is_flagged():
    # the class to instantiate is chosen from args -> an attacker can construct an arbitrary class
    r = find_xpp_reflection("void r(Args _args){ Object o = new SysDictClass(className2Id(_args.parm())).makeObject(); }")
    assert r == [{"line": 1, "tainted": True, "sink": "SysDictClass", "category": "unsafe_reflection",
                  "cwe": "CWE-470", "rule_id": "XPP-SEC-REFLECT", "basis": "data_flow", "detection": True}]
    # input laundered through a variable, and the DictClass kernel class, and an HTTP getter, are all caught
    assert find_xpp_reflection(
        "void r(FormStringControl fsc){ int cid = className2Id(fsc.valueStr()); SysDictClass dc = new SysDictClass(cid); }")
    assert find_xpp_reflection('void r(){ new DictClass(className2Id(request.queryValue("c"))); }')


def test_reflection_literal_and_record_type_class_not_flagged():
    # a compile-time class literal is not input-chosen
    assert find_xpp_reflection("void r(){ new SysDictClass(classNum(CustTable)).makeObject(); }") == []
    assert find_xpp_reflection('void r(){ new SysDictClass(className2Id("CustTable")); }') == []
    # a class id taken from an existing record's type is dynamic but not user input
    assert find_xpp_reflection("void r(Common _common){ new SysDictClass(classIdGet(_common)); }") == []


def test_reflection_multi_hop_laundered_input_flagged():
    # input laundered through an intermediate local before the className2Id wrap -- a multi-hop chain the
    # single-hop resolution missed
    multi = (
        "void r(Args _args)\n{\n"
        "    str className = _args.parm();\n"
        "    int classId = className2Id(className);\n"
        "    Object o = new SysDictClass(classId).makeObject();\n}\n"
    )
    hits = find_xpp_reflection(multi)
    assert len(hits) == 1
    assert hits[0]["line"] == 5 and hits[0]["sink"] == "SysDictClass"
    assert hits[0]["tainted"] is True and hits[0]["basis"] == "data_flow"
    # a longer copy chain (fsc.valueStr() -> a -> b -> className2Id) is still followed
    assert find_xpp_reflection(
        "void r(FormStringControl fsc)\n{\n  str a = fsc.valueStr();\n  str b = a;\n"
        "  int cid = className2Id(b);\n  new SysDictClass(cid);\n}\n")


def test_reflection_multi_hop_literal_and_cycle_not_flagged():
    # a compile-time class literal copied through locals reaches no user input -> stays safe across hops
    assert find_xpp_reflection(
        "void r()\n{\n  int baseId = classNum(CustTable);\n  int classId = baseId;\n"
        "  new SysDictClass(classId).makeObject();\n}\n") == []
    # a reference cycle terminates (visited guard) and, with no source reachable, is not flagged
    assert find_xpp_reflection("void r()\n{\n  int a = b;\n  int b = a;\n  new SysDictClass(a);\n}\n") == []


def test_reflection_in_comment_not_flagged():
    assert find_xpp_reflection('void r(Args _args){ /* new SysDictClass(className2Id(_args.parm())) */ info("x"); }') == []


def test_find_xpp_security_merges_reflection():
    src = 'void r(Args _args){ new SysDictClass(className2Id(_args.parm())).makeObject(); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-REFLECT"]["category"] == "unsafe_reflection"
    assert by_rule["XPP-SEC-REFLECT"]["cwe"] == "CWE-470" and by_rule["XPP-SEC-REFLECT"]["basis"] == "data_flow"


# ----------------------------------------------------------------- insecure deserialization (CWE-502)
def test_deser_unsafe_formatter_flagged_inline_and_via_variable():
    # inline new BinaryFormatter().Deserialize(...) -- a pattern candidate (the formatter is unsafe by design)
    r = find_xpp_deserialization("void r(System.IO.Stream s){ var o = new BinaryFormatter().Deserialize(s); }")
    assert r == [{"line": 1, "tainted": False, "sink": "BinaryFormatter", "category": "deserialization",
                  "cwe": "CWE-502", "rule_id": "XPP-SEC-DESER", "basis": "pattern", "detection": True}]
    # the namespace-qualified form, a NetDataContractSerializer via a variable, and the other native formatters
    assert find_xpp_deserialization(
        "void r(X s){ new System.Runtime.Serialization.Formatters.Binary.BinaryFormatter().Deserialize(s); }")
    assert find_xpp_deserialization("void r(X r){ NetDataContractSerializer ser = new NetDataContractSerializer(); ser.ReadObject(r); }")
    assert find_xpp_deserialization("void r(X s){ new LosFormatter().Deserialize(s); }")


def test_deser_type_bound_serializers_not_flagged():
    # DataContractSerializer / XmlSerializer are bound to a fixed type -- not an arbitrary-type gadget sink
    assert find_xpp_deserialization("void r(X r){ DataContractSerializer d = new DataContractSerializer(typeof(T)); d.ReadObject(r); }") == []
    assert find_xpp_deserialization("void r(X r){ XmlSerializer xs = new XmlSerializer(typeof(T)); var o = xs.Deserialize(r); }") == []
    assert find_xpp_deserialization("void r(str j){ var o = jsonSerializer.Deserialize(j); }") == []


def test_deser_receiver_type_is_element_local():
    # the same variable name used with an unsafe then a safe type in two methods: only the unsafe call is flagged
    src = ("class C {\n"
           "  void a(X r){ NetDataContractSerializer ser = new NetDataContractSerializer(); ser.ReadObject(r); }\n"
           "  void b(X r){ DataContractSerializer ser = new DataContractSerializer(typeof(T)); ser.ReadObject(r); }\n"
           "}")
    r = find_xpp_deserialization(src)
    assert [h["line"] for h in r] == [2] and r[0]["sink"] == "NetDataContractSerializer"


def test_deser_in_comment_not_flagged():
    assert find_xpp_deserialization('void r(X s){ /* new BinaryFormatter().Deserialize(s) */ info("x"); }') == []


def test_find_xpp_security_merges_deserialization():
    src = "void r(System.IO.Stream s){ new BinaryFormatter().Deserialize(s); }"
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-DESER"]["category"] == "deserialization"
    assert by_rule["XPP-SEC-DESER"]["cwe"] == "CWE-502" and by_rule["XPP-SEC-DESER"]["basis"] == "pattern"


# ----------------------------------------------------------------- weak cryptography (CWE-327 / CWE-328)
def test_weakcrypto_broken_hash_flagged_cwe328():
    # a broken hash via a new provider, a ::Create() factory, or a CreateFromName("...") string
    for src in (
        "void a(){ var h = new System.Security.Cryptography.MD5CryptoServiceProvider(); }",
        "void a(){ var h = System.Security.Cryptography.SHA1::Create(); }",
        "void a(){ var h = System.Security.Cryptography.CryptoConfig::CreateFromName(\"MD5\"); }",
        "void a(){ var h = new System.Security.Cryptography.SHA1Managed(); }",
    ):
        r = find_xpp_weakcrypto(src)
        assert len(r) == 1 and r[0]["cwe"] == "CWE-328"
        assert r[0]["category"] == "insecure_crypto" and r[0]["rule_id"] == "XPP-SEC-WEAKCRYPTO"
        assert r[0]["basis"] == "pattern" and r[0]["tainted"] is False


def test_weakcrypto_weak_cipher_and_ecb_flagged_cwe327():
    for src in (
        "void a(){ var d = new System.Security.Cryptography.DESCryptoServiceProvider(); }",
        "void a(){ var d = System.Security.Cryptography.TripleDES::Create(); }",
        "void a(){ alg.set_Mode(System.Security.Cryptography.CipherMode::ECB); }",
        "void a(){ var c = System.Security.Cryptography.CryptoConfig::CreateFromName(\"RC4\"); }",
    ):
        r = find_xpp_weakcrypto(src)
        assert len(r) == 1 and r[0]["cwe"] == "CWE-327"


def test_weakcrypto_strong_algorithms_not_flagged():
    for src in (
        "void a(){ var h = new System.Security.Cryptography.SHA256Managed(); }",
        "void a(){ var h = System.Security.Cryptography.SHA256::Create(); }",
        "void a(){ var c = System.Security.Cryptography.Aes::Create(); }",
        "void a(){ alg.set_Mode(System.Security.Cryptography.CipherMode::CBC); }",
        "void a(){ var h = CryptoConfig::CreateFromName(\"SHA256\"); }",
    ):
        assert find_xpp_weakcrypto(src) == []


def test_weakcrypto_in_comment_or_plain_string_not_flagged():
    assert find_xpp_weakcrypto("void a(){ /* new MD5CryptoServiceProvider() */ info(\"x\"); }") == []
    # a weak-algo name only mentioned in a log string (no Create/CreateFromName call) is not flagged
    assert find_xpp_weakcrypto('void a(){ info("MD5 is weak, migrate to SHA-256"); }') == []


def test_weakcrypto_one_hit_per_line():
    # a single line naming two weak primitives yields at most one candidate for that line
    src = "void a(){ var d = new System.Security.Cryptography.DESCryptoServiceProvider(); alg.set_Mode(System.Security.Cryptography.CipherMode::ECB); }"
    assert len(find_xpp_weakcrypto(src)) == 1


def test_weakcrypto_cross_line_algorithm_name_in_local_flagged():
    # the algorithm name is chosen into a local, then passed to the factory by variable
    md5 = find_xpp_weakcrypto('System.Object a()\n{\n  str algo = "MD5";\n  return CryptoConfig::CreateFromName(algo);\n}\n')
    assert len(md5) == 1 and md5[0]["line"] == 4 and md5[0]["sink"] == "MD5" and md5[0]["cwe"] == "CWE-328"
    des = find_xpp_weakcrypto('System.Object a()\n{\n  str algo = "DES";\n  return CryptoConfig::CreateFromName(algo);\n}\n')
    assert len(des) == 1 and des[0]["cwe"] == "CWE-327"
    # name normalisation: "sha-1" -> SHA1 (broken hash)
    sha1 = find_xpp_weakcrypto('System.Object a()\n{\n  str algo = "sha-1";\n  return CryptoConfig::CreateFromName(algo);\n}\n')
    assert len(sha1) == 1 and sha1[0]["sink"] == "SHA1" and sha1[0]["cwe"] == "CWE-328"


def test_weakcrypto_cross_line_strong_or_unrelated_name_not_flagged():
    for src in (
        'System.Object a()\n{\n  str algo = "SHA256";\n  return CryptoConfig::CreateFromName(algo);\n}\n',
        'System.Object a()\n{\n  str algo = "AES";\n  return CryptoConfig::CreateFromName(algo);\n}\n',
        'System.Object a()\n{\n  str name = "customer";\n  return SysObj::Create(name);\n}\n',
        'System.Object a(str _algo){ return CryptoConfig::CreateFromName(_algo); }',  # no assignment
    ):
        assert find_xpp_weakcrypto(src) == []


def test_find_xpp_security_merges_weakcrypto():
    src = "void a(){ var h = System.Security.Cryptography.MD5::Create(); }"
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-WEAKCRYPTO"]["category"] == "insecure_crypto"
    assert by_rule["XPP-SEC-WEAKCRYPTO"]["cwe"] == "CWE-328" and by_rule["XPP-SEC-WEAKCRYPTO"]["basis"] == "pattern"


# ----------------------------------------------------------------- hard-coded credentials (CWE-798)
def test_hardcred_literal_password_sinks_flagged():
    # a password string literal passed to set_Password(...) or new NetworkCredential(user, "...")
    r = find_xpp_hardcred('void a(){ conn.set_Password("Hunter2Secret"); }')
    assert r == [{"line": 1, "tainted": False, "sink": "set_Password", "category": "hardcoded_secret",
                  "cwe": "CWE-798", "rule_id": "XPP-SEC-HARDCRED", "basis": "pattern", "detection": True}]
    nc = find_xpp_hardcred('void a(){ var c = new System.Net.NetworkCredential("svc", "P@ssw0rd123"); }')
    assert len(nc) == 1 and nc[0]["sink"] == "NetworkCredential" and nc[0]["cwe"] == "CWE-798"
    # a weak dictionary-word literal is still a hard-coded credential
    assert find_xpp_hardcred('void a(){ conn.set_Password("changeme123"); }')


def test_hardcred_non_literal_or_placeholder_not_flagged():
    for src in (
        'void a(){ conn.set_Password(pwd); }',                                     # a variable
        'void a(){ conn.set_Password(SysCredentialStore::getPassword("svc")); }',  # a store lookup
        'void a(){ conn.set_Password(""); }',                                      # empty
        'void a(){ conn.set_Password("<set-in-deployment>"); }',                   # <...> placeholder
        'void a(){ conn.set_Password("${PWD}"); }',                                # ${...} template
        'void a(){ var c = new System.Net.NetworkCredential("svc", pwd); }',       # variable password
    ):
        assert find_xpp_hardcred(src) == []


def test_hardcred_cross_line_local_literal_flagged():
    # password literal stashed in an innocuously-named local first, then passed to the sink on a later line
    setpwd = (
        "void a(System.Net.NetworkCredential _cred)\n{\n"
        "    str v = \"Zr5Tq8Lm2Wx\";\n    _cred.set_Password(v);\n}\n"
    )
    hits = find_xpp_hardcred(setpwd)
    assert len(hits) == 1
    assert hits[0]["line"] == 4 and hits[0]["sink"] == "set_Password"
    assert hits[0]["cwe"] == "CWE-798" and hits[0]["rule_id"] == "XPP-SEC-HARDCRED"
    # same across the NetworkCredential password (2nd) argument
    nc = find_xpp_hardcred(
        "System.Net.NetworkCredential a()\n{\n  str tok = \"Zr5Tq8Lm2Wx\";\n"
        "  return new System.Net.NetworkCredential(\"svc\", tok);\n}\n")
    assert len(nc) == 1 and nc[0]["line"] == 4 and nc[0]["sink"] == "NetworkCredential"


def test_hardcred_cross_line_non_literal_resolution_not_flagged():
    for src in (
        # resolves to a credential-store lookup (non-literal)
        "void a(System.Net.NetworkCredential _cred)\n{\n  str v = SysCredentialStore::getPassword(\"svc\");\n  _cred.set_Password(v);\n}\n",
        # resolves to a template placeholder
        "void a(System.Net.NetworkCredential _cred)\n{\n  str v = \"<set-in-deployment>\";\n  _cred.set_Password(v);\n}\n",
        # resolves to another variable (no literal)
        "void a(System.Net.NetworkCredential _cred, str _pwd)\n{\n  str v = _pwd;\n  _cred.set_Password(v);\n}\n",
        # an empty literal through a local
        "void a(System.Net.NetworkCredential _cred)\n{\n  str v = \"\";\n  _cred.set_Password(v);\n}\n",
    ):
        assert find_xpp_hardcred(src) == []


def test_hardcred_in_comment_not_flagged():
    assert find_xpp_hardcred('void a(){ /* conn.set_Password("Hunter2Secret") */ info("x"); }') == []


def test_hardcred_one_hit_per_line():
    src = 'void a(){ c1.set_Password("aaaa1111"); c2.set_Password("bbbb2222"); }'
    assert len(find_xpp_hardcred(src)) == 1


def test_find_xpp_security_merges_hardcred():
    src = 'void a(){ conn.set_Password("Hunter2Secret"); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-HARDCRED"]["category"] == "hardcoded_secret"
    assert by_rule["XPP-SEC-HARDCRED"]["cwe"] == "CWE-798" and by_rule["XPP-SEC-HARDCRED"]["basis"] == "pattern"


# ----------------------------------------------------------------- insecure randomness / weak PRNG (CWE-338)
def test_weakrand_security_value_from_weak_prng_flagged():
    # a security value built on the same statement as System.Random or the X++ RandomGenerate class
    net = find_xpp_weakrand('str token = int2str(new System.Random().Next(100000, 999999));')
    assert net == [{"line": 1, "tainted": False, "sink": "System.Random", "category": "insecure_crypto",
                    "cwe": "CWE-338", "rule_id": "XPP-SEC-WEAKRAND", "basis": "pattern", "detection": True}]
    rg = find_xpp_weakrand('str otp = int2str(rg.randomInt(100000, 999999));')
    assert len(rg) == 1 and rg[0]["sink"] == "RandomGenerate" and rg[0]["cwe"] == "CWE-338"
    # a plain `new Random(` (no System. prefix) and a same-statement RandomGenerate::construct() are both caught
    assert find_xpp_weakrand('salt = int2str(new Random().Next());')[0]["sink"] == "System.Random"
    assert find_xpp_weakrand('str nonce = int2str(RandomGenerate::construct().randomInt(1, 9));')[0]["sink"] == "RandomGenerate"


def test_weakrand_non_security_or_csprng_not_flagged():
    for src in (
        'int jitterMs = new System.Random().Next(0, 500);',                 # no security keyword -> benign
        'int pick = rg.randomInt(1, itemCount);',                           # business randomness, no keyword
        'str token = Base64(System.Security.Cryptography.RandomNumberGenerator::GetBytes(32));',  # CSPRNG on line
        'int x = new System.Random().Next(); str token = store.get();',     # keyword is after the sink
        'RandomGenerate rg = RandomGenerate::construct();',                 # construct with no security keyword
    ):
        assert find_xpp_weakrand(src) == []


def test_weakrand_in_comment_or_string_not_flagged():
    assert find_xpp_weakrand('// str token = int2str(new System.Random().Next());') == []
    assert find_xpp_weakrand('info("token via new System.Random");') == []


def test_weakrand_one_hit_per_line():
    src = 'str token = int2str(new System.Random().Next()); str otp = int2str(new System.Random().Next());'
    assert len(find_xpp_weakrand(src)) == 1


def test_find_xpp_security_merges_weakrand():
    src = 'void a(){ str token = int2str(new System.Random().Next(1, 9)); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-WEAKRAND"]["category"] == "insecure_crypto"
    assert by_rule["XPP-SEC-WEAKRAND"]["cwe"] == "CWE-338" and by_rule["XPP-SEC-WEAKRAND"]["basis"] == "pattern"


# ----------------------------------------------------------------- LDAP / AD injection (CWE-90)
def test_ldap_user_input_in_filter_is_tainted():
    # a DirectorySearcher filter built from a user-input getter -> data-flow (tainted) hit
    ctor = find_dynamic_ldap('new System.DirectoryServices.DirectorySearcher("(sAMAccountName=" + _ctrl.valueStr() + ")");')
    assert len(ctor) == 1 and ctor[0]["tainted"] is True and ctor[0]["sink"] == "DirectorySearcher"
    setter = find_dynamic_ldap('_searcher.set_Filter("(uid=" + _args.parm() + ")");')
    assert len(setter) == 1 and setter[0]["tainted"] is True and setter[0]["sink"] == "set_Filter"
    # the filter as the second constructor argument is still caught (whole argument list is scanned)
    two = find_dynamic_ldap('new DirectorySearcher(entry, "(cn=" + _ctrl.valueStr() + ")");')
    assert len(two) == 1 and two[0]["tainted"] is True
    # a filter built in a local then passed to the sink resolves back to the tainted assignment
    via_var = find_dynamic_ldap('str f = strFmt("(uid=%1)", _args.parm()); _searcher.set_Filter(f);')
    assert len(via_var) == 1 and via_var[0]["tainted"] is True


def test_ldap_dynamic_without_source_is_pattern_not_detection():
    # dynamically built but not from a known input getter -> flagged, but a pattern (not a scored detection)
    r = find_dynamic_ldap('_searcher.set_Filter("(uid=" + _localName + ")");')
    assert len(r) == 1 and r[0]["tainted"] is False


def test_ldap_static_or_commented_filter_not_flagged():
    for src in (
        'new System.DirectoryServices.DirectorySearcher("(&(objectClass=user)(objectCategory=person))");',
        '_searcher.set_Filter("(objectClass=group)");',
        'new DirectorySearcher(entry);',                                  # no filter argument
        '// _searcher.set_Filter("(uid=" + _args.parm() + ")");',        # commented out
    ):
        assert find_dynamic_ldap(src) == []


def test_find_xpp_security_merges_ldap():
    src = 'void a(){ _searcher.set_Filter("(uid=" + _args.parm() + ")"); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-LDAP"]["category"] == "ldap_injection"
    assert by_rule["XPP-SEC-LDAP"]["cwe"] == "CWE-90"
    assert by_rule["XPP-SEC-LDAP"]["basis"] == "data_flow" and by_rule["XPP-SEC-LDAP"]["detection"] is True


# ----------------------------------------------------------------- XSS / unencoded HTML output (CWE-79)
def test_xss_user_input_in_html_sink_is_tainted():
    # a FormHtmlControl setHtml() fed by concatenated user input -> data-flow (tainted) hit
    set_html = find_dynamic_xss('_htmlControl.setHtml("<b>" + _nameControl.valueStr() + "</b>");')
    assert len(set_html) == 1 and set_html[0]["tainted"] is True and set_html[0]["sink"] == "setHtml"
    # a getter written directly as HTML (no concatenation) is itself reflected XSS (direct_source)
    direct = find_dynamic_xss("_ctrl.set_Html(_args.parm());")
    assert len(direct) == 1 and direct[0]["tainted"] is True and direct[0]["sink"] == "set_Html"
    # a raw write to an HTTP response is caught whatever identifier ends in "Response"
    resp = find_dynamic_xss('httpResponse.Write("<p>" + _request.queryValue("q") + "</p>");')
    assert len(resp) == 1 and resp[0]["tainted"] is True and resp[0]["sink"] == "httpResponse.Write"
    # markup built in a local then written to the DOM resolves back to the tainted assignment
    via_var = find_dynamic_xss('str h = "<i>" + _ctrl.valueStr() + "</i>"; _div.set_InnerHtml(h);')
    assert len(via_var) == 1 and via_var[0]["tainted"] is True


def test_xss_dynamic_without_source_is_pattern_not_detection():
    # dynamically built markup not derived from an input getter -> flagged, but a pattern (not a scored detection)
    r = find_dynamic_xss('_htmlControl.setHtml("<b>" + _localLabel + "</b>");')
    assert len(r) == 1 and r[0]["tainted"] is False


def test_xss_static_or_non_response_sink_not_flagged():
    for src in (
        '_htmlControl.setHtml("<div>Welcome</div>");',                 # static literal HTML
        'httpResponse.Write("<p>ok</p>");',                            # static literal response
        '_textIo.write("<b>" + _args.parm() + "</b>");',              # a file/stream write, not an HTML sink
        '// _htmlControl.setHtml("<b>" + _args.parm() + "</b>");',    # commented out
    ):
        assert find_dynamic_xss(src) == []


def test_find_xpp_security_merges_xss():
    src = 'void a(){ _htmlControl.setHtml("<b>" + _args.parm() + "</b>"); }'
    by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
    assert by_rule["XPP-SEC-XSS"]["category"] == "xss"
    assert by_rule["XPP-SEC-XSS"]["cwe"] == "CWE-79"
    assert by_rule["XPP-SEC-XSS"]["basis"] == "data_flow" and by_rule["XPP-SEC-XSS"]["detection"] is True


# ----------------------------------------------------------------- XPath injection (CWE-643)
def test_xpath_user_input_in_query_is_tainted():
    concat = find_dynamic_xpath('_doc.SelectNodes("//user[@name=\'" + _nameControl.valueStr() + "\']");')
    assert len(concat) == 1 and concat[0]["tainted"] is True and concat[0]["sink"] == "SelectNodes"
    # an XPath taken wholly from an input getter (no concatenation) is itself injection (direct_source)
    direct = find_dynamic_xpath("_doc.SelectSingleNode(_args.parm());")
    assert len(direct) == 1 and direct[0]["tainted"] is True and direct[0]["sink"] == "SelectSingleNode"
    via_var = find_dynamic_xpath('str xp = strFmt("//o[@r=\'%1\']", _args.parm()); _doc.SelectNodes(xp);')
    assert len(via_var) == 1 and via_var[0]["tainted"] is True


def test_xpath_dynamic_without_source_is_pattern_not_detection():
    r = find_dynamic_xpath('_doc.SelectNodes("//u[@id=\'" + _localId + "\']");')
    assert len(r) == 1 and r[0]["tainted"] is False


def test_xpath_static_or_commented_not_flagged():
    for src in (
        '_doc.SelectNodes("//user[@active=\'true\']");',
        '_doc.SelectSingleNode("/config/server");',
        '// _doc.SelectNodes("//u[@n=\'" + _args.parm() + "\']");',
    ):
        assert find_dynamic_xpath(src) == []


# ----------------------------------------------------------------- open redirect (CWE-601)
def test_redirect_user_input_target_is_tainted():
    direct = find_dynamic_redirect("httpResponse.Redirect(_args.parm());")
    assert len(direct) == 1 and direct[0]["tainted"] is True and direct[0]["sink"] == "httpResponse.Redirect"
    concat = find_dynamic_redirect('_resp.set_RedirectLocation("/go?u=" + _request.queryValue("u"));')
    assert len(concat) == 1 and concat[0]["tainted"] is True and concat[0]["sink"] == "set_RedirectLocation"
    via_var = find_dynamic_redirect('str t = this.webRequest().queryValue("r"); httpResponse.Redirect(t);')
    assert len(via_var) == 1 and via_var[0]["tainted"] is True


def test_redirect_dynamic_without_source_is_pattern_not_detection():
    r = find_dynamic_redirect('webResponse.Redirect("/go?u=" + _localUrl);')
    assert len(r) == 1 and r[0]["tainted"] is False


def test_redirect_static_or_non_response_not_flagged():
    for src in (
        'httpResponse.Redirect("/Default.aspx");',   # static literal target
        "_router.Redirect(_args.parm());",            # .Redirect on a non-Response receiver
    ):
        assert find_dynamic_redirect(src) == []


# ----------------------------------------------------------------- e-mail / SMTP header injection (CWE-93)
def test_mailheader_user_input_is_tainted():
    direct = find_dynamic_mailheader("_builder.addTo(_args.parm());")
    assert len(direct) == 1 and direct[0]["tainted"] is True and direct[0]["sink"] == "addTo"
    concat = find_dynamic_mailheader('_builder.setSubject("Order " + _ctrl.valueStr());')
    assert len(concat) == 1 and concat[0]["tainted"] is True and concat[0]["sink"] == "setSubject"
    dotnet = find_dynamic_mailheader('_mail.set_Subject(this.webRequest().queryValue("s"));')
    assert len(dotnet) == 1 and dotnet[0]["tainted"] is True and dotnet[0]["sink"] == "set_Subject"


def test_mailheader_dynamic_without_source_is_pattern_not_detection():
    r = find_dynamic_mailheader('_builder.addTo("a@x.com;" + _localName);')
    assert len(r) == 1 and r[0]["tainted"] is False


def test_mailheader_static_not_flagged():
    for src in (
        '_builder.setSubject("Your order has shipped");',
        '_builder.addTo("admin@contoso.com");',
    ):
        assert find_dynamic_mailheader(src) == []


def test_find_xpp_security_merges_xpath_redirect_mailheader():
    cases = {
        '_doc.SelectNodes("//u[@n=\'" + _args.parm() + "\']");': ("XPP-SEC-XPATH", "xpath_injection", "CWE-643"),
        "httpResponse.Redirect(_args.parm());": ("XPP-SEC-REDIRECT", "open_redirect", "CWE-601"),
        "_builder.addTo(_args.parm());": ("XPP-SEC-MAILHEADER", "email_injection", "CWE-93"),
    }
    for body, (rid, category, cwe) in cases.items():
        by_rule = {h["rule_id"]: h for h in find_xpp_security("void a(){ " + body + " }")}
        assert by_rule[rid]["category"] == category
        assert by_rule[rid]["cwe"] == cwe
        assert by_rule[rid]["basis"] == "data_flow" and by_rule[rid]["detection"] is True


# ----------------------------------------------------------------- log injection / forging (CWE-117)
def test_loginject_user_input_is_tainted():
    direct = find_dynamic_loginject("info(_args.parm());")
    assert len(direct) == 1 and direct[0]["tainted"] is True and direct[0]["sink"] == "info"
    concat = find_dynamic_loginject('error("search " + _ctrl.valueStr());')
    assert len(concat) == 1 and concat[0]["tainted"] is True and concat[0]["sink"] == "error"
    # the logged message is the SECOND argument of infolog.add(enum, msg): all_args must reach it
    infolog = find_dynamic_loginject('infolog.add(SysInfologEnum::Info, this.webRequest().queryValue("f"));')
    assert len(infolog) == 1 and infolog[0]["tainted"] is True and infolog[0]["sink"] == "infolog.add"
    dbg = find_dynamic_loginject("Debug::printDebug(_args.parm());")
    assert len(dbg) == 1 and dbg[0]["tainted"] is True and dbg[0]["sink"] == "Debug::printDebug"


def test_loginject_dynamic_without_source_is_pattern_not_detection():
    r = find_dynamic_loginject('info(strFmt("processed %1 rows", _localCount));')
    assert len(r) == 1 and r[0]["tainted"] is False


def test_loginject_static_not_flagged():
    for src in (
        'info("batch job finished");',
        'infolog.add(SysInfologEnum::Info, this.statusMessage());',  # value from a helper, not input
    ):
        assert find_dynamic_loginject(src) == []


# ----------------------------------------------------------------- hard-coded cryptographic key (CWE-321)
def test_cryptokey_literal_key_iv_salt_flagged():
    key = find_xpp_cryptokey('void a(){ aes.set_Key(Encoding::get_UTF8().GetBytes("HardCodedAesKey1")); }')
    assert len(key) == 1 and key[0]["sink"] == "set_Key" and key[0]["cwe"] == "CWE-321"
    iv = find_xpp_cryptokey('void a(){ aes.set_IV(Encoding::get_ASCII().GetBytes("1234567890123456")); }')
    assert len(iv) == 1 and iv[0]["sink"] == "set_IV"
    salt = find_xpp_cryptokey('void a(){ var k = new System.Security.Cryptography.Rfc2898DeriveBytes(p, Encoding::get_UTF8().GetBytes("StaticSalt1")); }')
    assert len(salt) == 1 and salt[0]["sink"] == "Rfc2898DeriveBytes"


def test_cryptokey_vault_placeholder_or_variable_not_flagged():
    for src in (
        'void a(){ aes.set_Key(this.keyBytesFromKeyVault()); }',           # no literal, vault helper
        'void a(){ aes.set_Key(Encoding::get_UTF8().GetBytes("${AES_KEY}")); }',  # placeholder literal
        'void a(){ var k = new Rfc2898DeriveBytes(pwd, saltBytes); }',     # salt from a variable
        '// aes.set_Key(Encoding::get_UTF8().GetBytes("HardCodedAesKey1"));',    # commented out
    ):
        assert find_xpp_cryptokey(src) == []


def test_cryptokey_cross_line_key_built_in_local_flagged():
    # key bytes built from a literal in a local, then handed to the cipher on a later line
    key = find_xpp_cryptokey(
        'void a(System.Security.Cryptography.Aes _aes)\n{\n'
        '  var key = System.Text.Encoding::get_UTF8().GetBytes("HardCodedAesKey1");\n  _aes.set_Key(key);\n}\n')
    assert len(key) == 1 and key[0]["line"] == 4 and key[0]["sink"] == "set_Key" and key[0]["cwe"] == "CWE-321"
    iv = find_xpp_cryptokey(
        'void a(System.Security.Cryptography.Aes _aes)\n{\n'
        '  var iv = System.Text.Encoding::get_ASCII().GetBytes("1234567890123456");\n  _aes.set_IV(iv);\n}\n')
    assert len(iv) == 1 and iv[0]["line"] == 4 and iv[0]["sink"] == "set_IV"


def test_cryptokey_cross_line_vault_rng_or_placeholder_local_not_flagged():
    for src in (
        # local filled from the key vault -> resolves to no literal
        'void a(System.Security.Cryptography.Aes _aes)\n{\n  var key = this.keyBytesFromKeyVault();\n  _aes.set_Key(key);\n}\n',
        # local filled from a secure RNG
        'void a(System.Security.Cryptography.Aes _aes)\n{\n  var key = System.Security.Cryptography.RandomNumberGenerator::GetBytes(32);\n  _aes.set_Key(key);\n}\n',
        # local holds a placeholder literal
        'void a(System.Security.Cryptography.Aes _aes)\n{\n  var key = System.Text.Encoding::get_UTF8().GetBytes("${AES_KEY}");\n  _aes.set_Key(key);\n}\n',
        # no assignment for the key variable (a parameter)
        'void a(System.Security.Cryptography.Aes _aes, System.Byte[] _key){ _aes.set_Key(_key); }',
    ):
        assert find_xpp_cryptokey(src) == []


# ----------------------------------------------------------------- sensitive data in logs (CWE-532)
def test_logleak_secret_value_logged_flagged():
    pwd = find_xpp_logleak('void a(){ error(strFmt("auth failed %1", _password)); }')
    assert len(pwd) == 1 and pwd[0]["cwe"] == "CWE-532" and pwd[0]["sink"] == "error"
    tok = find_xpp_logleak('void a(){ infolog.add(SysInfologEnum::Info, strFmt("bearer %1", authToken)); }')
    assert len(tok) == 1 and tok[0]["sink"] == "infolog.add"
    cs = find_xpp_logleak('void a(){ info(strFmt("db %1", conn.get_ConnectionString())); }')
    assert len(cs) == 1 and cs[0]["sink"] == "info"


def test_logleak_keyword_in_message_or_non_secret_not_flagged():
    for src in (
        'void a(){ info("Password successfully changed"); }',            # keyword only inside the message string
        'void a(){ info(strFmt("user %1 opened %2", userId, recId)); }',  # no secret identifier
    ):
        assert find_xpp_logleak(src) == []


def test_find_xpp_security_merges_loginject_cryptokey_logleak():
    cases = {
        "info(_args.parm());": ("XPP-SEC-LOGINJECT", "log_injection", "CWE-117", "data_flow"),
        'aes.set_Key(Encoding::get_UTF8().GetBytes("HardCodedAesKey1"));':
            ("XPP-SEC-CRYPTOKEY", "hardcoded_crypto_key", "CWE-321", "pattern"),
        'error(strFmt("auth failed %1", _password));': ("XPP-SEC-LOGLEAK", "sensitive_log", "CWE-532", "pattern"),
    }
    for body, (rid, category, cwe, basis) in cases.items():
        by_rule = {h["rule_id"]: h for h in find_xpp_security("void a(){ " + body + " }")}
        assert by_rule[rid]["category"] == category
        assert by_rule[rid]["cwe"] == cwe
        assert by_rule[rid]["basis"] == basis and by_rule[rid]["detection"] is True


# ----------------------------------------------------------------- format string injection (CWE-134)
def test_formatstr_user_input_as_format_is_tainted():
    # format string supplied directly from args -> tainted
    direct = find_dynamic_formatstr("str m(Args _args){ return strFmt(_args.parm(), recId); }")
    assert direct == [{"line": 1, "tainted": True, "sink": "strFmt"}]
    # input concatenated into the format string -> tainted
    concat = find_dynamic_formatstr('str m(FormStringControl c){ return strFmt("row " + c.valueStr(), recId); }')
    assert concat and concat[0]["tainted"] is True
    # .NET String::Format with a request-derived format string -> tainted
    dotnet = find_dynamic_formatstr('str m(){ return System.String::Format(this.webRequest().queryValue("t"), x); }')
    assert dotnet == [{"line": 1, "tainted": True, "sink": "String::Format"}]


def test_formatstr_dynamic_without_source_is_pattern_not_detection():
    # a non-literal format string with no user-input source -> pattern (flagged, not a scored detection)
    r = find_dynamic_formatstr('str m(){ return strFmt("prefix " + localVar, x); }')
    assert r == [{"line": 1, "tainted": False, "sink": "strFmt"}]


def test_formatstr_static_format_or_input_as_argument_not_flagged():
    for src in (
        'str m(int a, int b){ return strFmt("Total %1 of %2", a, b); }',   # static format
        'str m(Args _args){ return strFmt("%1", _args.parm()); }',          # input is a format *argument*
        "str m(str _name){ return strFmt(this.template(), _name); }",       # format from a helper
    ):
        assert find_dynamic_formatstr(src) == []


# ----------------------------------------------------------------- dangerous privilege assertion (CWE-250)
def test_privassert_permission_assert_flagged():
    sql = find_xpp_privassert("void a(str _s){ new SqlStatementExecutePermission(_s, 1).assert(); }")
    assert sql == [{"line": 1, "tainted": False, "sink": "SqlStatementExecutePermission",
                    "category": "unnecessary_privilege", "cwe": "CWE-250", "rule_id": "XPP-SEC-PRIVASSERT",
                    "basis": "pattern", "detection": True}]
    interop = find_xpp_privassert("void a(){ new InteropPermission(InteropKind::ClrInterop).assert(); }")
    assert interop and interop[0]["sink"] == "InteropPermission"


def test_privassert_revert_demand_or_no_permission_not_flagged():
    for src in (
        "void a(){ CodeAccessPermission::revertAssert(); }",               # revert, not assert
        "void a(){ new InteropPermission(InteropKind::ClrInterop).demand(); }",  # demand only checks
        "void a(){ validator.assert(); }",                                 # assert on a non-permission object
        "void a(str _s){ // new SqlStatementExecutePermission(_s, 1).assert();\n return; }",  # commented
    ):
        assert find_xpp_privassert(src) == []


def test_privassert_cross_line_local_assert_flagged():
    # The permission is built into a local, then asserted on a later line (cross-line candidate).
    src = (
        "void a(str _s){\n"
        "    SqlStatementExecutePermission perm = new SqlStatementExecutePermission(_s, 1);\n"
        "    perm.assert();\n"
        "}\n"
    )
    hits = find_xpp_privassert(src)
    assert len(hits) == 1
    assert hits[0]["line"] == 3 and hits[0]["sink"] == "SqlStatementExecutePermission"
    assert hits[0]["rule_id"] == "XPP-SEC-PRIVASSERT"


def test_privassert_cross_line_scope_and_safe_use_not_flagged():
    # A permission local demanded (not asserted), and a same-named local reused in another method, stay clean.
    for src in (
        "void a(){\n  InteropPermission perm = new InteropPermission(InteropKind::ClrInterop);\n  perm.demand();\n}\n",
        ("void a(){\n  SqlStatementExecutePermission perm = new SqlStatementExecutePermission();\n}\n"
         "void b(){\n  perm.assert();\n}\n"),   # perm is out of scope in b() -> not matched
    ):
        assert find_xpp_privassert(src) == []


# ----------------------------------------------------------------- exception exposure (CWE-209)
def test_excexpose_stack_trace_or_tostring_flagged():
    tostr = find_xpp_excexpose("void a(System.Exception _ex){ error(_ex.ToString()); }")
    assert tostr == [{"line": 1, "tainted": False, "sink": "error", "category": "error_exposure",
                      "cwe": "CWE-209", "rule_id": "XPP-SEC-EXCEXPOSE", "basis": "pattern", "detection": True}]
    stack = find_xpp_excexpose("void a(System.Exception _ex){ info(_ex.get_StackTrace()); }")
    assert stack and stack[0]["sink"] == "info"
    infolog = find_xpp_excexpose("void a(System.Exception _ex){ infolog.add(SysInfologEnum::Error, _ex.getStackTrace()); }")
    assert infolog and infolog[0]["sink"] == "infolog.add"


def test_excexpose_message_only_static_or_debug_sink_not_flagged():
    for src in (
        'void a(){ error("Operation failed. Contact support."); }',        # static message
        "void a(System.Exception _ex){ error(_ex.get_Message()); }",       # message only, not the trace
        "void a(System.Exception _ex){ Debug::printDebug(_ex.getStackTrace()); }",  # developer-only sink
    ):
        assert find_xpp_excexpose(src) == []


def test_excexpose_cross_line_local_detail_flagged():
    # The stack trace is captured into a local, then written to a user-facing log on a later line.
    src = (
        "void a(System.Exception _ex){\n"
        "    str detail = _ex.getStackTrace();\n"
        "    error(detail);\n"
        "}\n"
    )
    hits = find_xpp_excexpose(src)
    assert len(hits) == 1
    assert hits[0]["line"] == 3 and hits[0]["sink"] == "error"
    assert hits[0]["rule_id"] == "XPP-SEC-EXCEXPOSE"


def test_excexpose_cross_line_message_or_scope_not_flagged():
    for src in (
        # Only the message is captured, so logging the local later discloses no internals.
        "void a(System.Exception _ex){\n  str msg = _ex.get_Message();\n  error(msg);\n}\n",
        # A same-named local reused in another method is out of scope -> not matched.
        ("void a(System.Exception _ex){\n  str detail = _ex.getStackTrace();\n}\n"
         "void b(){\n  error(detail);\n}\n"),
    ):
        assert find_xpp_excexpose(src) == []


def test_find_xpp_security_merges_formatstr_privassert_excexpose():
    cases = {
        "str m(Args _args){ return strFmt(_args.parm(), recId); }":
            ("XPP-SEC-FORMATSTR", "format_string", "CWE-134", "data_flow"),
        "void a(str _s){ new SqlStatementExecutePermission(_s, 1).assert(); }":
            ("XPP-SEC-PRIVASSERT", "unnecessary_privilege", "CWE-250", "pattern"),
        "void a(System.Exception _ex){ error(_ex.ToString()); }":
            ("XPP-SEC-EXCEXPOSE", "error_exposure", "CWE-209", "pattern"),
    }
    for src, (rid, category, cwe, basis) in cases.items():
        by_rule = {h["rule_id"]: h for h in find_xpp_security(src)}
        assert by_rule[rid]["category"] == category
        assert by_rule[rid]["cwe"] == cwe
        assert by_rule[rid]["basis"] == basis and by_rule[rid]["detection"] is True


# ----------------------------------------------------------------- missing authorization on entry point (CWE-862)
def test_entryauth_disabled_check_flagged():
    pos = find_xpp_entryauth("[SysEntryPointAttribute(false)]\npublic void svc(str _id){}")
    assert pos == [{"line": 1, "tainted": False, "sink": "SysEntryPointAttribute",
                    "category": "missing_authorization", "cwe": "CWE-862", "rule_id": "XPP-SEC-ENTRYAUTH",
                    "basis": "pattern", "detection": True}]
    named = find_xpp_entryauth("[SysEntryPointAttribute(_checkCustomizedPermissions = false)]\npublic void svc(){}")
    assert named and named[0]["rule_id"] == "XPP-SEC-ENTRYAUTH"


def test_entryauth_enabled_default_or_commented_not_flagged():
    for src in (
        "[SysEntryPointAttribute(true)]\npublic void svc(str _id){}",        # check enabled
        "[SysEntryPointAttribute]\npublic void svc(str _id){}",              # default (no arg) -> check on
        "// [SysEntryPointAttribute(false)]\npublic void svc(str _id){}",    # commented out
        'info("SysEntryPointAttribute(false)");',                           # only inside a string
    ):
        assert find_xpp_entryauth(src) == []


def test_find_xpp_security_merges_entryauth():
    by_rule = {h["rule_id"]: h for h in find_xpp_security("[SysEntryPointAttribute(false)]\npublic void svc(){}")}
    h = by_rule["XPP-SEC-ENTRYAUTH"]
    assert h["category"] == "missing_authorization" and h["cwe"] == "CWE-862"
    assert h["basis"] == "pattern" and h["detection"] is True


# ----------------------------------------------------------------- insecure temporary file (CWE-377)
def test_tempfile_predictable_name_flagged():
    pos = find_xpp_tempfile("str f = System.IO.Path::GetTempFileName();")
    assert pos == [{"line": 1, "tainted": False, "sink": "Path::GetTempFileName",
                    "category": "insecure_temp_file", "cwe": "CWE-377", "rule_id": "XPP-SEC-TEMPFILE",
                    "basis": "pattern", "detection": True}]
    short = find_xpp_tempfile("str f = Path::GetTempFileName();")
    assert short and short[0]["rule_id"] == "XPP-SEC-TEMPFILE"


def test_tempfile_hardcoded_temp_path_flagged():
    for src in (
        r'str p = @"C:\Temp\export.xml";',          # fixed Windows temp dir
        r'str p = "C:\Windows\Temp\report.csv";',   # fixed Windows temp dir (system)
        r'str p = "/tmp/cia_scratch.dat";',         # fixed Unix temp dir
        r'str p = "/var/tmp/cache.dat";',           # fixed Unix temp dir
    ):
        hits = find_xpp_tempfile(src)
        assert hits and hits[0]["rule_id"] == "XPP-SEC-TEMPFILE" and hits[0]["sink"] == "a hard-coded temp path"


def test_tempfile_random_name_or_configured_dir_or_comment_not_flagged():
    for src in (
        "str f = System.IO.Path::GetRandomFileName();",        # cryptographically random name
        "str d = WinAPI::getTempPath();",                      # dynamic temp dir, no fixed literal
        "str p = parameters.ExportDirectory() + name;",        # configured directory
        r'// str p = @"C:\Temp\legacy.xml";',                  # commented out
        r'str label = "Temperature reading";',                 # a "temp" substring, not a temp path
        r'str ok = "C:\Program Files\App\data.xml";',          # a non-temp absolute path
    ):
        assert find_xpp_tempfile(src) == []


def test_find_xpp_security_merges_tempfile():
    by_rule = {h["rule_id"]: h for h in find_xpp_security("str f = System.IO.Path::GetTempFileName();")}
    h = by_rule["XPP-SEC-TEMPFILE"]
    assert h["category"] == "insecure_temp_file" and h["cwe"] == "CWE-377"
    assert h["basis"] == "pattern" and h["detection"] is True


# ----------------------------------------------------------------- unified finder
def test_find_xpp_injections_tags_category_cwe_and_rule():
    src = (
        'void r(Args _args){\n'
        '  WinAPI::createProcess("cmd /c " + _args.parm());\n'
        '  new TextIo("d/" + _args.parm(), "R");\n'
        '  client.GetAsync("http://h/" + _args.parm());\n'
        '}\n'
    )
    by_rule = {h["rule_id"]: h for h in find_xpp_injections(src)}
    assert by_rule["XPP-SEC-CMDI"]["category"] == "command_injection" and by_rule["XPP-SEC-CMDI"]["cwe"] == "CWE-78"
    assert by_rule["XPP-SEC-PATH"]["category"] == "path_traversal" and by_rule["XPP-SEC-PATH"]["cwe"] == "CWE-22"
    assert by_rule["XPP-SEC-SSRF"]["category"] == "ssrf" and by_rule["XPP-SEC-SSRF"]["cwe"] == "CWE-918"
    assert all(h["tainted"] for h in by_rule.values())
