"""Security-detection benchmark: pure scoring + the harness on the shipped corpus."""

from __future__ import annotations

from cia.benchmark.harness import DEFAULT_CORPUS, parse_markers, run_benchmark, run_file
from cia.benchmark.scoring import Counts, Expectation, Finding, overall, score, summarize
from cia.core.config import CIASettings


# ------------------------------------------------------------------ pure scoring
def test_counts_precision_recall_f1():
    c = Counts(tp=3, fp=1, fn=1, tn=5)
    assert c.precision == 0.75
    assert c.recall == 0.75
    assert round(c.f1, 3) == 0.75
    assert Counts().precision is None and Counts().recall is None  # nothing to score


def test_score_matches_by_category_and_line_window():
    exps = [
        Expectation("a.py", 10, "sql_injection", "vuln", "CWE-89"),   # hit within tolerance
        Expectation("a.py", 20, "command_injection", "vuln"),          # missed -> FN
        Expectation("a.py", 30, "sql_injection", "safe"),              # flagged -> FP
        Expectation("a.py", 40, "sql_injection", "safe"),              # clean  -> TN
    ]
    finds = [
        Finding("a.py", 11, "sql_injection", "CWE-89"),   # matches exp@10 (±2) -> TP
        Finding("a.py", 30, "sql_injection", "CWE-89"),   # lands on a safe case -> FP
    ]
    counts = score(exps, finds, tol=2)
    assert counts["sql_injection"].tp == 1
    assert counts["sql_injection"].fp == 1
    assert counts["sql_injection"].tn == 1
    assert counts["command_injection"].fn == 1
    o = overall(counts)
    assert (o.tp, o.fp, o.fn, o.tn) == (1, 1, 1, 1)


def test_cwe_only_match():
    exps = [Expectation("a.py", 5, "sqli_alias", "vuln", "CWE-89")]
    finds = [Finding("a.py", 5, "sql_injection", "CWE-89")]  # different category, same CWE -> match
    assert score(exps, finds)["sqli_alias"].tp == 1


def test_summarize_shape():
    s = summarize(score([Expectation("a.py", 1, "x", "vuln")], [Finding("a.py", 1, "x")]))
    assert s["by_category"]["x"]["recall"] == 1.0 and "overall" in s


# ------------------------------------------------------------------ marker parsing + real scan
def test_parse_markers():
    text = "a = 1  # BENCH-VULN: sql_injection cwe=CWE-89\nb = 2  # BENCH-SAFE: sql_injection\n"
    marks = parse_markers("x.py", text)
    assert marks[0] == Expectation("x.py", 1, "sql_injection", "vuln", "CWE-89")
    assert marks[1] == Expectation("x.py", 2, "sql_injection", "safe", None)


def test_run_file_detects_command_injection_not_safe():
    src = ("import os, subprocess\n"
           "os.system('ping ' + host)\n"          # should be flagged
           "subprocess.run(['ping', host])\n")    # should not
    finds = run_file("x.py", src, CIASettings())
    cmdi = [f for f in finds if f.category == "command_injection"]
    assert any(f.line == 2 for f in cmdi)
    assert not any(f.line == 3 for f in cmdi)


# ------------------------------------------------------------------ harness on the shipped corpus
def test_run_benchmark_on_default_corpus():
    report = run_benchmark(DEFAULT_CORPUS, CIASettings(), tol=2)
    assert report.cases > 10 and report.files >= 5
    m = report.metrics
    # Stable detections: eval/exec and os.system/subprocess-shell are reliably caught.
    assert m["by_category"]["code_injection"]["recall"] == 1.0
    assert m["by_category"]["command_injection"]["recall"] == 1.0
    # SSRF (CWE-918) cases are detected across languages with no safe look-alike mis-flagged.
    assert m["by_category"]["ssrf"]["recall"] == 1.0
    assert m["by_category"]["ssrf"]["precision"] == 1.0
    # Broken authentication / authorization (CWE-287/306/862/863).
    assert m["by_category"]["weak_authentication"]["recall"] == 1.0
    assert m["by_category"]["weak_authentication"]["precision"] == 1.0
    assert m["by_category"]["weak_authorization"]["recall"] == 1.0
    assert m["by_category"]["weak_authorization"]["precision"] == 1.0
    # Privilege management (CWE-269) and incorrect default permissions (CWE-276).
    assert m["by_category"]["privilege_management"]["recall"] == 1.0
    assert m["by_category"]["privilege_management"]["precision"] == 1.0
    assert m["by_category"]["insecure_permissions"]["recall"] == 1.0
    assert m["by_category"]["insecure_permissions"]["precision"] == 1.0
    # XSS (CWE-79): generic JS/PHP/Python reflected + DOM sinks, plus X++ input written as HTML without encoding
    # (a FormHtmlControl setHtml()/set_Html()/set_InnerHtml() setter or a raw Response.Write), from the D365 engine.
    assert m["by_category"]["xss"]["recall"] == 1.0
    assert m["by_category"]["xss"]["precision"] == 1.0
    assert m["by_category"]["xxe"]["recall"] == 1.0
    assert m["by_category"]["debug_exposure"]["recall"] == 1.0
    # C/C++ format string and dangerous-function (banned-API) lints.
    assert m["by_category"]["format_string"]["recall"] == 1.0
    assert m["by_category"]["format_string"]["precision"] == 1.0
    assert m["by_category"]["dangerous_function"]["recall"] == 1.0
    # Insecure deserialization (CWE-502): native .NET formatters flagged, type-bound deserializers not -- across
    # C# and X++ (BinaryFormatter / NetDataContractSerializer flagged; DataContractSerializer / XmlSerializer not).
    assert m["by_category"]["deserialization"]["recall"] == 1.0
    assert m["by_category"]["deserialization"]["precision"] == 1.0
    # X++ / D365 injection (SQL/code/command/path/SSRF/LDAP/XSS/XPath/open-redirect/e-mail-header/log/format-string)
    # + unsafe-XML (XXE) + hard-coded crypto keys + sensitive-data-in-logs + dangerous privilege assertion +
    # exception exposure + missing authorization + insecure temporary file are scored from the shipping D365
    # detectors. ssrf, ldap, xss, xpath, open_redirect, email,
    # log_injection, format_string, hardcoded_crypto_key, sensitive_log, unnecessary_privilege, error_exposure,
    # missing_authorization, insecure_temp_file and xxe precision additionally exercises the X++ safe look-alikes.
    assert m["by_category"]["code_injection"]["precision"] == 1.0
    assert m["by_category"]["path_traversal"]["recall"] == 1.0
    assert m["by_category"]["path_traversal"]["precision"] == 1.0
    assert m["by_category"]["ssrf"]["recall"] == 1.0
    assert m["by_category"]["ssrf"]["precision"] == 1.0
    # LDAP/AD injection (CWE-90): a DirectorySearcher filter built from a user-input getter flagged (data-flow),
    # a static / non-input filter not.
    assert m["by_category"]["ldap_injection"]["recall"] == 1.0
    assert m["by_category"]["ldap_injection"]["precision"] == 1.0
    # XPath injection (CWE-643): an XPath for SelectNodes/SelectSingleNode built from a user-input getter flagged,
    # a static / non-input XPath not.
    assert m["by_category"]["xpath_injection"]["recall"] == 1.0
    assert m["by_category"]["xpath_injection"]["precision"] == 1.0
    # Open redirect (CWE-601): a Response.Redirect / set_RedirectLocation target from a user-input getter flagged,
    # a static / allow-listed target not.
    assert m["by_category"]["open_redirect"]["recall"] == 1.0
    assert m["by_category"]["open_redirect"]["precision"] == 1.0
    # E-mail / SMTP header injection (CWE-93): an addTo/setSubject/set_Subject value from a user-input getter
    # flagged, a static / non-input header not.
    assert m["by_category"]["email_injection"]["recall"] == 1.0
    assert m["by_category"]["email_injection"]["precision"] == 1.0
    # Log injection / forging (CWE-117): a log entry (info/error/infolog.add) built from a user-input getter
    # flagged, a static / internal-counter log not.
    assert m["by_category"]["log_injection"]["recall"] == 1.0
    assert m["by_category"]["log_injection"]["precision"] == 1.0
    # Hard-coded cryptographic key (CWE-321): a literal key/IV/salt handed to a .NET cipher / KDF flagged, a
    # vault / placeholder / variable key not.
    assert m["by_category"]["hardcoded_crypto_key"]["recall"] == 1.0
    assert m["by_category"]["hardcoded_crypto_key"]["precision"] == 1.0
    # Sensitive data in logs (CWE-532): a secret-looking value logged flagged, a keyword only in the message /
    # a non-secret variable not.
    assert m["by_category"]["sensitive_log"]["recall"] == 1.0
    assert m["by_category"]["sensitive_log"]["precision"] == 1.0
    # X++ format string (CWE-134): user input used as the strFmt()/String::Format() format string flagged, a static
    # format / input passed as a format argument not. (The format_string category is shared with the generic
    # C/C++ printf-family rule, so recall/precision cover both languages.)
    assert m["by_category"]["format_string"]["recall"] == 1.0
    assert m["by_category"]["format_string"]["precision"] == 1.0
    # X++ dangerous privilege assertion (CWE-250): a CAS permission .assert() flagged, revertAssert() / .demand() /
    # a non-permission assert not.
    assert m["by_category"]["unnecessary_privilege"]["recall"] == 1.0
    assert m["by_category"]["unnecessary_privilege"]["precision"] == 1.0
    # X++ exception exposure (CWE-209): an exception stack trace / ToString() reaching a user-facing log flagged,
    # a message-only / static / developer-only-sink log not.
    assert m["by_category"]["error_exposure"]["recall"] == 1.0
    assert m["by_category"]["error_exposure"]["precision"] == 1.0
    # X++ missing authorization on an entry point (CWE-862): [SysEntryPointAttribute(false)] flagged, the
    # true / default (no attribute) / commented forms not.
    assert m["by_category"]["missing_authorization"]["recall"] == 1.0
    assert m["by_category"]["missing_authorization"]["precision"] == 1.0
    # X++ insecure temporary file (CWE-377): Path::GetTempFileName() / a hard-coded temp path flagged, a random
    # name (GetRandomFileName) / a configured directory / a commented path not.
    assert m["by_category"]["insecure_temp_file"]["recall"] == 1.0
    assert m["by_category"]["insecure_temp_file"]["precision"] == 1.0
    assert m["by_category"]["xxe"]["precision"] == 1.0
    # X++ cross-company / legal-entity isolation (CWE-284): unrestricted crossCompany + input-chosen changeCompany
    # flagged, company-restricted / literal-company look-alikes not.
    assert m["by_category"]["cross_company"]["recall"] == 1.0
    assert m["by_category"]["cross_company"]["precision"] == 1.0
    # X++ query range injection (CWE-89): user input in a QueryBuildRange .value() flagged, queryValue /
    # SysQuery::value escaped look-alikes not.
    assert m["by_category"]["query_injection"]["recall"] == 1.0
    assert m["by_category"]["query_injection"]["precision"] == 1.0
    # X++ direct SQL / AOS security bypass (CWE-285): a direct Connection / UserConnection flagged (even a
    # parameterised statement still bypasses AOS security), the typed query API and an external OdbcConnection not.
    assert m["by_category"]["direct_sql"]["recall"] == 1.0
    assert m["by_category"]["direct_sql"]["precision"] == 1.0
    # X++ unsafe reflection (CWE-470): a SysDictClass/DictClass whose class id comes from input flagged, a literal
    # classNum / a record-typed classIdGet not.
    assert m["by_category"]["unsafe_reflection"]["recall"] == 1.0
    assert m["by_category"]["unsafe_reflection"]["precision"] == 1.0
    # Weak cryptography (CWE-327 / CWE-328): broken hashes (MD5/SHA-1/RIPEMD), weak ciphers (DES/3DES/RC2/RC4) and
    # ECB mode flagged across Python/Java and X++; strong algorithms (SHA-256+, AES, CBC/GCM) not. Also insecure
    # randomness (CWE-338): a security value built from a non-cryptographic PRNG (X++ System.Random / RandomGenerate)
    # flagged, a CSPRNG or non-security randomness not.
    assert m["by_category"]["insecure_crypto"]["recall"] == 1.0
    assert m["by_category"]["insecure_crypto"]["precision"] == 1.0
    # Hard-coded credentials (CWE-798): a password literal reaching a .NET credential sink (set_Password /
    # NetworkCredential) flagged by the X++ engine; a variable / credential-store / placeholder value not.
    assert m["by_category"]["hardcoded_secret"]["recall"] == 1.0
    assert m["by_category"]["hardcoded_secret"]["precision"] == 1.0
    o = m["overall"]
    # Overall counts are internally consistent and no safe case is mis-flagged in these stable categories.
    assert o["tp"] + o["fn"] >= 10            # at least the labelled vulnerabilities
    assert isinstance(o["precision"], float) and isinstance(o["recall"], float)
    assert report.to_json().startswith("{") and report.to_markdown().startswith("# CIA")
