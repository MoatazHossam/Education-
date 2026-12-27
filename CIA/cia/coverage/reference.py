"""Static reference data for the coverage matrix: the CWE Top 25 (2023) and the OWASP Top 10 (2021).

This is a frozen snapshot of two public, well-known lists, used only to label CIA's own detectors against a
shared vocabulary. It is not downloaded or updated at runtime, so the matrix is reproducible offline.

Sources (public):
  - CWE Top 25 Most Dangerous Software Weaknesses, 2023 edition (https://cwe.mitre.org/top25/).
  - OWASP Top 10, 2021 edition (https://owasp.org/Top10/).
"""

from __future__ import annotations

from dataclasses import dataclass, field

# --- CWE Top 25 (2023) ------------------------------------------------------


@dataclass(frozen=True)
class Top25Entry:
    rank: int
    cwe: str
    name: str
    # CIA CWEs (besides ``cwe`` itself) that count as FULL coverage of this entry - a more specific child
    # weakness CIA detects. Example: CIA's CWE-95 (eval injection) is a concrete form of CWE-94 (code injection).
    satisfied_by: frozenset[str] = frozenset()
    # CIA CWEs that count only as PARTIAL coverage - related, broader, or a narrow slice of this entry.
    partial_by: frozenset[str] = frozenset()


# Ordered by the 2023 ranking. ``satisfied_by`` / ``partial_by`` encode expert mapping between MITRE's
# weakness and the specific CWEs CIA's detectors carry; the final status is still gated on CIA actually
# having the detector in its live catalogue, so removing a rule removes the coverage.
CWE_TOP25_2023: tuple[Top25Entry, ...] = (
    Top25Entry(1, "CWE-787", "Out-of-bounds Write"),
    Top25Entry(2, "CWE-79", "Cross-site Scripting (XSS)"),
    Top25Entry(3, "CWE-89", "SQL Injection"),
    Top25Entry(4, "CWE-416", "Use After Free"),
    Top25Entry(5, "CWE-78", "OS Command Injection"),
    Top25Entry(6, "CWE-20", "Improper Input Validation",
               partial_by=frozenset({"CWE-89", "CWE-78", "CWE-79", "CWE-95", "CWE-22", "CWE-502", "CWE-611"})),
    Top25Entry(7, "CWE-125", "Out-of-bounds Read"),
    Top25Entry(8, "CWE-22", "Path Traversal"),
    Top25Entry(9, "CWE-352", "Cross-Site Request Forgery (CSRF)"),
    Top25Entry(10, "CWE-434", "Unrestricted Upload of File with Dangerous Type"),
    Top25Entry(11, "CWE-862", "Missing Authorization", partial_by=frozenset({"CWE-284", "CWE-352"})),
    Top25Entry(12, "CWE-476", "NULL Pointer Dereference"),
    Top25Entry(13, "CWE-287", "Improper Authentication", partial_by=frozenset({"CWE-347", "CWE-798"})),
    Top25Entry(14, "CWE-190", "Integer Overflow or Wraparound"),
    Top25Entry(15, "CWE-502", "Deserialization of Untrusted Data"),
    Top25Entry(16, "CWE-77", "Command Injection", satisfied_by=frozenset({"CWE-78"})),
    Top25Entry(17, "CWE-119", "Improper Restriction of Operations within the Bounds of a Memory Buffer"),
    Top25Entry(18, "CWE-798", "Use of Hard-coded Credentials"),
    Top25Entry(19, "CWE-918", "Server-Side Request Forgery (SSRF)"),
    Top25Entry(20, "CWE-306", "Missing Authentication for Critical Function", partial_by=frozenset({"CWE-284"})),
    Top25Entry(21, "CWE-362", "Race Condition"),
    Top25Entry(22, "CWE-269", "Improper Privilege Management", partial_by=frozenset({"CWE-250"})),
    Top25Entry(23, "CWE-94", "Code Injection", satisfied_by=frozenset({"CWE-95"})),
    Top25Entry(24, "CWE-863", "Incorrect Authorization", partial_by=frozenset({"CWE-284"})),
    Top25Entry(25, "CWE-276", "Incorrect Default Permissions", partial_by=frozenset({"CWE-732"})),
)


# --- OWASP Top 10 (2021) ----------------------------------------------------


@dataclass(frozen=True)
class OwaspEntry:
    ident: str
    name: str
    # Representative CWEs for the category. A category is scored by how many of these CIA covers.
    cwes: frozenset[str] = frozenset()
    # Non-CWE detector bases that also serve this category (e.g. software-composition analysis for A06,
    # infrastructure-as-code scanning for A05). These map a whole CIA capability to a category without
    # pretending it carries a single numbered CWE.
    bases: frozenset[str] = frozenset()


OWASP_TOP10_2021: tuple[OwaspEntry, ...] = (
    OwaspEntry("A01", "Broken Access Control",
               cwes=frozenset({"CWE-22", "CWE-352", "CWE-862", "CWE-863", "CWE-284", "CWE-732", "CWE-200"})),
    OwaspEntry("A02", "Cryptographic Failures",
               cwes=frozenset({"CWE-327", "CWE-328", "CWE-319", "CWE-916", "CWE-338", "CWE-295", "CWE-321", "CWE-312"})),
    OwaspEntry("A03", "Injection",
               cwes=frozenset({"CWE-79", "CWE-89", "CWE-78", "CWE-94", "CWE-95", "CWE-98", "CWE-611", "CWE-74"})),
    OwaspEntry("A04", "Insecure Design"),  # design-level; no static pattern CIA claims
    OwaspEntry("A05", "Security Misconfiguration",
               cwes=frozenset({"CWE-611", "CWE-489", "CWE-732", "CWE-942", "CWE-250", "CWE-538", "CWE-530"}),
               bases=frozenset({"iac"})),
    OwaspEntry("A06", "Vulnerable and Outdated Components",
               cwes=frozenset({"CWE-1104", "CWE-1035"}),
               bases=frozenset({"sca"})),
    OwaspEntry("A07", "Identification and Authentication Failures",
               cwes=frozenset({"CWE-287", "CWE-347", "CWE-798", "CWE-306", "CWE-321"})),
    OwaspEntry("A08", "Software and Data Integrity Failures",
               cwes=frozenset({"CWE-502", "CWE-494", "CWE-829", "CWE-347"})),
    OwaspEntry("A09", "Security Logging and Monitoring Failures",
               cwes=frozenset({"CWE-532", "CWE-209", "CWE-538", "CWE-312"})),
    OwaspEntry("A10", "Server-Side Request Forgery (SSRF)", cwes=frozenset({"CWE-918"})),
)


# --- display names for CWEs CIA carries (and the Top 25) --------------------

CWE_NAMES: dict[str, str] = {
    "CWE-20": "Improper Input Validation",
    "CWE-22": "Path Traversal",
    "CWE-74": "Injection (generic)",
    "CWE-77": "Command Injection",
    "CWE-78": "OS Command Injection",
    "CWE-79": "Cross-site Scripting (XSS)",
    "CWE-89": "SQL Injection",
    "CWE-90": "LDAP Injection",
    "CWE-93": "CRLF Injection (HTTP/SMTP Header Injection)",
    "CWE-94": "Code Injection",
    "CWE-95": "Eval Injection",
    "CWE-98": "PHP Remote/Local File Inclusion",
    "CWE-117": "Improper Output Neutralization for Logs (Log Injection)",
    "CWE-119": "Improper Restriction of Memory Buffer Operations",
    "CWE-125": "Out-of-bounds Read",
    "CWE-134": "Use of Externally-Controlled Format String",
    "CWE-190": "Integer Overflow or Wraparound",
    "CWE-200": "Exposure of Sensitive Information",
    "CWE-209": "Information Exposure Through an Error Message",
    "CWE-250": "Execution with Unnecessary Privileges",
    "CWE-269": "Improper Privilege Management",
    "CWE-276": "Incorrect Default Permissions",
    "CWE-284": "Improper Access Control",
    "CWE-287": "Improper Authentication",
    "CWE-295": "Improper Certificate Validation",
    "CWE-306": "Missing Authentication for Critical Function",
    "CWE-312": "Cleartext Storage of Sensitive Information",
    "CWE-319": "Cleartext Transmission of Sensitive Information",
    "CWE-321": "Use of Hard-coded Cryptographic Key",
    "CWE-327": "Use of a Broken or Risky Cryptographic Algorithm",
    "CWE-328": "Use of Weak Hash",
    "CWE-338": "Use of Cryptographically Weak PRNG",
    "CWE-347": "Improper Verification of Cryptographic Signature",
    "CWE-352": "Cross-Site Request Forgery (CSRF)",
    "CWE-362": "Race Condition",
    "CWE-377": "Insecure Temporary File",
    "CWE-416": "Use After Free",
    "CWE-434": "Unrestricted Upload of File with Dangerous Type",
    "CWE-476": "NULL Pointer Dereference",
    "CWE-489": "Active Debug Code",
    "CWE-494": "Download of Code Without Integrity Check",
    "CWE-502": "Deserialization of Untrusted Data",
    "CWE-530": "Exposure of Backup File to Unauthorized Control Sphere",
    "CWE-532": "Insertion of Sensitive Information into Log File",
    "CWE-538": "Insertion of Sensitive Information into Externally-Accessible File",
    "CWE-601": "URL Redirection to Untrusted Site (Open Redirect)",
    "CWE-611": "Improper Restriction of XML External Entity Reference (XXE)",
    "CWE-643": "XPath Injection",
    "CWE-732": "Incorrect Permission Assignment for Critical Resource",
    "CWE-787": "Out-of-bounds Write",
    "CWE-798": "Use of Hard-coded Credentials",
    "CWE-829": "Inclusion of Functionality from Untrusted Control Sphere",
    "CWE-862": "Missing Authorization",
    "CWE-863": "Incorrect Authorization",
    "CWE-916": "Use of Password Hash With Insufficient Computational Effort",
    "CWE-918": "Server-Side Request Forgery (SSRF)",
    "CWE-926": "Improper Export of Android Application Components",
    "CWE-942": "Permissive Cross-domain Policy with Untrusted Domains",
    "CWE-1035": "Using Components with Known Vulnerabilities (OWASP)",
    "CWE-1104": "Use of Unmaintained Third Party Components",
}


@dataclass(frozen=True)
class ExtraDetector:
    """A CIA detector whose CWE coverage is not expressed in the pattern-rule table.

    ``basis`` is a short label for the detection technique (data-flow taint, filename classification, APK
    manifest analysis, software-composition analysis, infrastructure-as-code scanning). ``scanner`` is the
    phase/scanner that emits it. ``cwes`` are the CWEs it asserts coverage of.
    """

    basis: str
    scanner: str
    cwes: frozenset[str] = frozenset()
    note: str = ""
    languages: frozenset[str] = field(default_factory=frozenset)


# Detectors not represented in ``cia.security.rules.RULES`` nor ``cia.security.secrets``. Declared here so the
# catalogue stays complete and each entry is auditable. (Pattern rules and hard-coded-secret rules are
# introspected directly in catalog.py - they are NOT duplicated here.)
EXTRA_DETECTORS: tuple[ExtraDetector, ...] = (
    ExtraDetector(
        "data-flow", "cia-taint",
        cwes=frozenset({"CWE-89", "CWE-78", "CWE-95", "CWE-74", "CWE-918", "CWE-79", "CWE-22", "CWE-502"}),
        note="Intra/interprocedural and cross-file taint tracking from request sources to injection sinks "
        "(SQL/command/path/SSRF/code-eval/reflected-XSS/insecure-deserialization).",
        languages=frozenset({"python", "javascript", "typescript", "java", "csharp"}),
    ),
    ExtraDetector(
        "data-flow", "cia-d365-xpp",
        cwes=frozenset({"CWE-89", "CWE-94", "CWE-78", "CWE-22", "CWE-918", "CWE-90", "CWE-79", "CWE-643", "CWE-601",
                        "CWE-93", "CWE-117", "CWE-134", "CWE-611", "CWE-284", "CWE-285", "CWE-470", "CWE-502",
                        "CWE-327", "CWE-328", "CWE-798", "CWE-338", "CWE-321", "CWE-532", "CWE-250", "CWE-209",
                        "CWE-862", "CWE-377"}),
        note="X++ (Dynamics 365 F&O) security candidates: dynamic-code injection reaching "
        "executeQuery/executeUpdate (SQL), runBuf/evalBuf (code), WinAPI::createProcess/Process::Start (command), "
        "TextIo/BinaryIo/System.IO (path), System.Net WebRequest/WebClient/HttpClient (SSRF), a .NET "
        "DirectorySearcher filter (LDAP/AD injection -- new DirectorySearcher(...) / set_Filter(...)), an "
        "unencoded HTML sink (cross-site scripting -- a FormHtmlControl setHtml()/set_Html() setter or a raw "
        "Response.Write), an XPath expression reaching SelectNodes()/SelectSingleNode() (XPath injection), a "
        "redirect target reaching Response.Redirect()/set_RedirectLocation() (open redirect), an e-mail header "
        "(addTo/setSubject/setFrom or a .NET MailMessage header setter -- SMTP header injection) and a log entry "
        "written from input to info()/warning()/error()/infolog.add()/Debug::printDebug() without CR/LF "
        "neutralisation (log injection / forging) and a format string built from input for strFmt()/String::Format() "
        "(uncontrolled format string); query range "
        "injection (user input in a QueryBuildRange/QueryFilter value() without queryValue/SysQuery::value "
        "escaping); direct SQL via Connection/UserConnection that bypasses the AOS data-security layer "
        "(table/field/record/company); unsafe reflection (SysDictClass/DictClass instantiating an input-chosen "
        "class); insecure deserialization (BinaryFormatter / NetDataContractSerializer / SoapFormatter / "
        "LosFormatter / ObjectStateFormatter); weak cryptography (broken hash MD5/SHA-1/RIPEMD, weak cipher "
        "DES/3DES/RC2/RC4, or ECB mode, via the .NET crypto classes); hard-coded credentials passed to a .NET "
        "credential sink (set_Password / NetworkCredential string literal -- connection strings and `password = "
        "\"...\"` are covered by the generic secrets scanner); insecure randomness (a security value -- token / "
        "salt / nonce / OTP / session -- built on the same statement as a non-cryptographic PRNG, .NET System.Random "
        "or the X++ RandomGenerate class); unsafe XML parser configuration (DtdProcessing::Parse / non-null "
        "XmlResolver -> XXE); cross-company access that crosses the legal-entity (DataAreaId) isolation boundary "
        "(unrestricted crossCompany / input-chosen changeCompany); a hard-coded cryptographic key / IV / salt handed "
        "to a .NET cipher key/IV setter or a Rfc2898DeriveBytes/PasswordDeriveBytes KDF (distinct from the "
        "credential and algorithm families); a secret-looking value (password / token / connection string / key) "
        "written to a log sink (sensitive data in logs); a Code Access Security permission asserted with .assert() "
        "(SqlStatementExecutePermission / InteropPermission / FileIOPermission / ...), elevating code beyond the "
        "caller (execution with unnecessary privilege); an exception stack trace / ToString() written to a "
        "user-facing log (information exposure); a client-callable entry point that disables the server-side "
        "authorization check via [SysEntryPointAttribute(false)] (missing authorization); and an insecure "
        "temporary file -- a predictable name via System.IO.Path::GetTempFileName() or a hard-coded temp-directory "
        "path literal (C:\\Temp, /tmp). The generic CWE-321 / "
        "CWE-532 rules are committed-file classifiers, "
        "and the generic CWE-134 / CWE-209 rules are scoped to other languages / config, so these X++ code-level "
        "detectors are additive. Element-scoped, comment/string-aware text "
        "analysis.",
        languages=frozenset({"xpp"}),
    ),
    ExtraDetector(
        "committed-file", "cia-filenames",
        cwes=frozenset({"CWE-312", "CWE-321", "CWE-532", "CWE-538"}),
        note="Flags sensitive files committed to the repository (key stores, dotenv, logs, backups).",
    ),
    ExtraDetector(
        "apk-manifest", "cia-apk",
        cwes=frozenset({"CWE-319", "CWE-489", "CWE-530", "CWE-926", "CWE-1104"}),
        note="Android manifest / packaging weaknesses (exported components, cleartext, debuggable).",
        languages=frozenset({"android"}),
    ),
    ExtraDetector(
        "sca", "osv/trivy/advisories",
        cwes=frozenset({"CWE-1104", "CWE-1035"}),
        note="Software-composition analysis: dependencies with known advisories / unmaintained components.",
    ),
    ExtraDetector(
        "iac", "checkov/trivy",
        cwes=frozenset(),
        note="Infrastructure-as-code misconfiguration scanning (maps to OWASP A05, no single CWE).",
    ),
)
