# Security-detection benchmark

CIA must never claim an accuracy number it can't back up. This benchmark exists so that any precision/recall
figure CIA quotes is **measured, reproducible and scoped** — "P/R on *this* corpus, *this* version, *this*
date", never a blanket "X% accurate".

## What it measures

The harness runs CIA's **real** per-file security scan (`cia.security.scanner.scan_text` — the same pattern
rules, secret detection and same-file data-flow taint (Python, JavaScript/TypeScript, Java and C#) the analysis
worker uses) over a corpus of files whose vulnerabilities are labelled, matches the findings to the labels, and
computes, per category and overall. For `.xpp` files it additionally runs the X++/D365 dynamic-code injection
detectors (`cia.d365.rules.find_xpp_injections`) that the `d365` phase uses, scoring only the data-flow (tainted)
hits — so the X++ corpus measures the shipping detector too.

- **Precision** = TP / (TP + FP) — of the things flagged, how many were real. Measured on *safe look-alike* cases.
- **Recall** = TP / (TP + FN) — of the real vulnerabilities, how many were caught. Measured on *vulnerable* cases.
- **F1** = harmonic mean of the two.

Scoring model (the standard SAST-benchmark approach, e.g. the OWASP Benchmark):

- a **vuln** case is a *true positive* if CIA reports that category within a small line window, else a *false negative*;
- a **safe** case is a *false positive* if CIA reports that category there, else a *true negative*.

## Ground truth: inline markers

Labels live **in the corpus files themselves**, so line numbers never drift:

```python
cur.execute(f"SELECT * FROM users WHERE name = '{name}'")  # BENCH-VULN: sql_injection cwe=CWE-89
cur.execute("SELECT * FROM users WHERE name = %s", (name,))  # BENCH-SAFE: sql_injection
```

- `BENCH-VULN: <category>[ cwe=CWE-nn]` — this line holds a real vulnerability of `<category>`.
- `BENCH-SAFE: <category>[ cwe=CWE-nn]` — this line is a benign look-alike that must **not** be flagged.

`<category>` is CIA's own category id (`sql_injection`, `command_injection`, `code_injection`,
`deserialization`, `insecure_crypto`, `xss`, …). A file may carry many markers. A finding matches a marker when
it is the same file, the same category (or the same CWE) and within the line tolerance (default ±2).

## Running it

```bash
cia benchmark                      # run the shipped corpus, print a per-category table
cia benchmark --json out.json      # also write the full JSON report
cia benchmark --md report.md       # also write the Markdown report
cia benchmark --corpus path/to/dir # run your own labelled corpus
```

## Adding cases

Drop a source file under `cia/benchmark/corpus/<language>/`, write normal code, and annotate the vulnerable and
the safe lines with the markers above. Prefer realistic code (e.g. SQL that actually contains quotes), and always
pair each vulnerable pattern with a safe look-alike so the number reflects both recall *and* precision. Keep the
corpus honest: never tune a case just to make the score look better.

## Scope and honesty (read before quoting a number)

- The result describes **only this corpus**, for **only the categories it labels**, with a specific CIA version
  on a specific date. Benchmark performance is **not** a guarantee for any particular real-world codebase.
- Only the **per-file static detectors** are measured here (pattern rules + secrets + same-file taint for
  Python, JavaScript/TypeScript, Java and C#). Live SCA,
  external tools (Semgrep/Trivy/…), filename and IaC checks are out of this harness's scope and are evaluated
  separately.
- **Absence of findings is never evidence of security**, on the benchmark or on real code.
- A high benchmark score is a floor, not a ceiling: real code has constructs the corpus doesn't.

## Current results

On the current corpus (389 labelled cases across 85 files; 33 categories; Python, JavaScript, TypeScript, PHP,
Java, C#, X++, Shell, Go, Ruby, Kotlin, Rust, C, C++, Swift, Scala, Dart, Perl, Elixir, Haskell, Lua, PowerShell,
Groovy) CIA scores **precision 100%, recall 100%** (F1 100%).

That took several find → fix → re-measure loops, which is exactly what this harness is for:

1. The very first run scored recall ~77% and surfaced a concrete gap — CIA's **Python SQL-injection pattern
   rules missed queries whose SQL string contained a quote** (recall 25% for `sql_injection`), because the
   regexes stopped at the first quote. The rules were fixed to match a full string literal first; `sql_injection`
   recall rose to 100% with precision unchanged.
2. Growing the corpus to more languages surfaced a second, smaller gap — the **C# SQL-injection rule matched
   `new SqlCommand(...)` but not a namespace-qualified `new System.Data.SqlClient.SqlCommand(...)`**. The rule now
   allows an optional `<namespace>.` before the command type, and the case flips to a true positive.
3. Adding corpus for the categories that had never been measured (`xss`, `xxe`, `debug_exposure`) dropped `xss`
   recall to 67% and surfaced a third gap — CIA flagged `innerHTML`/`dangerouslySetInnerHTML`/`document.write`
   but **not PHP reflected XSS** (`echo $_GET[...]` / `print $_POST[...]`), the most common reflected case. A
   rule was added for request input echoed without an encoder (`htmlspecialchars`/`htmlentities`/…); `xss`
   recall returned to 100% with no safe look-alike (`echo htmlspecialchars($_GET[...])`) mis-flagged.

4. Adding **Go and Ruby** corpus surfaced the biggest batch of gaps at once — CIA had no command-injection,
   code-injection or SSRF rules for those languages, so recall dropped to 50–85% across those categories. Five
   rules were added: Go `os/exec` shell/concatenated commands and `net/http` request-to-built-URL; Ruby
   command execution via interpolation/backticks/`%x`, ActiveRecord `where("… #{…}")` SQL interpolation, and
   `eval`/`instance_eval` of non-literal input. All returned to 100% with safe look-alikes (argument-list
   `exec.Command(...)`, a parameterised `User.where("… ?", x)`, a static URL) not flagged.
5. Adding **Kotlin and Rust** surfaced the same shape of gap one language layer up: Kotlin inherited the Java
   rules but those match `+`/`String.format`, not **Kotlin string templates** (`exec("ping $host")`,
   `executeQuery("… $id")`), and Rust was not wired at all. Rust was added to the language set and five rules
   closed the gaps — Kotlin template command-injection and SQL-injection, and Rust `Command`/`format!`
   command-injection, `format!` SQL-injection and `reqwest` SSRF — all back to 100% with argument-list /
   parameterised / static-URL look-alikes not flagged.

6. Adding **C and C++** wired in two pattern-level categories that don't require memory analysis: command
   injection (`system`/`popen` with a non-literal argument), uncontrolled **format string** (`printf`-family
   with a non-literal format, CWE-134) and a **dangerous-function** banned-API lint (`gets`/`strcpy`/`strcat`/
   `sprintf`/`scanf("%s")`, CWE-676). These are deliberately *not* buffer-bounds analysis — CIA performs none —
   so out-of-bounds read/write (CWE-125/787), use-after-free (CWE-416) and the rest of memory safety stay out of
   scope. Safe look-alikes (`system("…")`, `printf("%s", x)`, `strncpy`/`snprintf`) are not flagged.

7. **Swift and Scala** repeated the interpolation-template lesson: Swift command/SQL/SSRF built with `\(…)`
   interpolation, and Scala `s"…$…"` command/SQL injection (Scala inherited the Java rules, which match `+`,
   not `s"…"`). Five rules closed the gaps, with argument-list / parameterised / static-URL look-alikes not
   flagged.

8. **Dart and Perl** completed the sweep: Dart command/SQL/SSRF built with `$…`/`${…}` interpolation, and
   Perl command/SQL injection via `"… $var"` interpolation and backticks. Five rules closed the gaps, with
   argument-list / parameterised / static-URL look-alikes not flagged.

9. **Elixir and Haskell** extended the sweep to the functional side: Elixir command/SQL/SSRF built with `#{…}`
   interpolation, and Haskell command/SQL injection built by `++` concatenation of a shell/SQL string. Five
   rules closed the gaps, with list-argument / parameterised / static-URL look-alikes not flagged.

10. **Lua and PowerShell** rounded out the scripting side: Lua command/SQL/SSRF built with `..` concatenation,
    and PowerShell command injection via `Invoke-Expression`/`iex`, plus SQL/SSRF built with `$var`
    interpolation. Five rules closed the gaps, with literal-command / parameterised / static-URL look-alikes
    not flagged.

11. **TypeScript and Groovy** finished the mainstream set. TypeScript needed **no new rule** — the JavaScript
    rules already fire on `.ts`/`.tsx` (template-literal injection), and a corpus file now proves it. Groovy
    did surface gaps — GString `"...${}".execute()` / Jenkins `sh "...${}"` command injection, `groovy.sql`
    `${}` query injection and `new URL("...${}")` SSRF — closed with three rules, safe look-alikes
    (argument-list `.execute()`, a parameterised query, a static URL) not flagged.

12. **C# data-flow and insecure deserialization** extended the corpus to exercise CIA's new C# taint engine, not
    just its pattern rules. Cases were added for C# **string-interpolation** SQL injection (`$"… {id}"`), **EF
    Core** raw vs parameterising APIs (`FromSqlRaw` flagged, `FromSqlInterpolated` *not* flagged — a distinction
    only data-flow makes), path traversal, and a new **`deserialization`** (CWE-502) category with native .NET
    formatters (`BinaryFormatter`/`ObjectStateFormatter`, and Json.NET `TypeNameHandling.All`) as the vulnerable
    cases and type-bound deserializers (`JsonConvert.DeserializeObject<T>`, `XmlSerializer(typeof(T))`,
    `JavaScriptSerializer().Deserialize<T>`) as the safe look-alikes. Building these surfaced a real parser gap —
    a C# method whose **return type is `object`** (common for deserializers) was misclassified by the shared block
    parser as a *type* rather than a *function*, so its body was never scanned; `object` was removed from the
    type-declaration keywords for these languages (it is a type *reference*, not a declaration keyword, in
    C#/Java/JS/Python), and the cases flip to true positives. All back to 100% with the safe look-alikes not
    flagged.

13. **X++ / Dynamics 365 F&O** brought a language mainstream SAST tools don't parse — a gap CIA fills rather than
    a field it competes in. The `d365` phase
    already detected dynamically built SQL (`executeQuery`/`executeUpdate`) and code (`runBuf`/`evalBuf`); this
    added **command injection** (`WinAPI::createProcess` / `Process::Start`, CWE-78) and **path traversal**
    (`TextIo`/`BinaryIo`/`System.IO`, CWE-22) sinks and more D365 user-input sources, and wired the harness to
    score `.xpp` files against those same detectors. Building the corpus surfaced a real bug: the variable-tracking
    resolved a bare sink argument against *any* same-named assignment in the element, so a safe `executeQuery(sql)`
    in one method inherited a dynamic `sql` built in another method of the same class. It now uses the assignment
    **nearest before the sink** (flow order), which also models a later safe reassignment overriding an earlier
    build. X++ scores precision 100% / recall 100% across sql/code/command/path, each with a parameterised or
    literal safe look-alike not flagged.

14. **X++ SSRF (CWE-918)** extended the X++ injection engine with a fifth sink family: a URL built from, or
    passed directly as, user input reaching `System.Net.WebRequest::Create`, a `WebClient` download/upload
    method or an `HttpClient` async method. It needed two engine changes. First, the "direct-source" shape —
    the *whole* URL being an input value (`WebRequest::Create(fsc.valueStr())`), not a concatenation — is the
    classic SSRF, so the taint check now also fires on a getter passed straight into the sink. Second, SSRF URLs
    almost always contain `http://`, and the line-based comment stripping treated the `//` inside the string
    literal as the start of a comment, truncating the rest of the line (and hiding the concatenation). Comment
    stripping is now string-aware, which also closed the same blind spot for `shellExecute` command URLs. X++
    scores precision 100% / recall 100% across sql/code/command/path/ssrf.

15. **X++ unsafe-XML / XXE (CWE-611)** moved beyond the taint model. XXE is a *configuration* weakness, not a
    data-flow: an XML reader/document that resolves DTDs or external entities (`DtdProcessing::Parse`, or a
    non-null `XmlResolver`) will expand external entities in any XML it loads. The detector flags those explicit
    unsafe settings and treats the hardened forms (`DtdProcessing::Prohibit`/`Ignore`, `XmlResolver = null`) as
    safe look-alikes. Because it is not taint, the hit carries `basis = pattern` (honest about the method) but is
    still scored, so the benchmark counts it; the `tainted`/`detection` split in the X++ finder keeps that
    distinction explicit. An `==` comparison and a bare property read are deliberately not flagged. X++ scores
    precision 100% / recall 100% across sql/code/command/path/ssrf/xxe.

16. **X++ cross-company / legal-entity isolation (CWE-284)** reframed a *performance* note as a *security*
    dimension. In D365 F&O each legal entity is isolated by `DataAreaId`; a `crossCompany` select that is not
    restricted to a specific company set reads across every legal entity the running user can see, and a
    `changeCompany(x)` switches the data partition — when `x` derives from a user-input getter the caller chooses
    whose company data is read/written. The detector flags an unrestricted `crossCompany` (pattern candidate) and
    an input-chosen `changeCompany` (data-flow), while treating a `crossCompany : <container>` / `dataAreaId`
    restriction and a literal `changeCompany("USMF")` (a hardcoded-company smell, already `XPP-BP-004`) as safe.
    A dynamic-but-not-input `changeCompany` is deliberately left unflagged to keep precision high, since
    cross-company iteration is common and often authorised. The existing performance note (`XPP-BP-008`) is
    unchanged; this adds the confidentiality lens alongside it. X++ now scores precision 100% / recall 100%
    across sql/code/command/path/ssrf/xxe/cross_company.

17. **X++ query range injection (CWE-89)** closed the "but I used the safe typed query API" gap. In D365 F&O the
    `Query` / `QueryBuildRange` / `QueryFilter` API is the recommended alternative to dynamic SQL, but a range is
    only safe when its value is escaped: user input placed straight into `queryBuildRange.value(...)` (or a
    `.value()` on an `addRange` / `findOrCreateRange` / `addQueryFilter` result) lets the attacker inject range
    operators, wildcards and `((...))` expression syntax that widen or rewrite the filter. The detector models
    `queryValue()` / `SysQuery::value()` as the escaping sanitizers (inline or laundered through a variable) and
    `SysQuery::valueUnlimited()` as *not* one; it flags only an input-derived, unescaped range value (pure
    data-flow, high precision), and leaves literal and escaped values alone. It also keeps the X++ escaping global
    `queryValue()` distinct from the HTTP getter `request.queryValue()` (a source). X++ now scores precision 100%
    / recall 100% across sql/query/code/command/path/ssrf/xxe/cross_company.
18. **X++ direct SQL / AOS security bypass (CWE-285)** closed a different gap: data access that never goes through
    the X++ query framework at all. The kernel `Connection` / `UserConnection` classes open a direct ADO
    connection to the AX database, so table and field permissions, record-level / extensible data security
    (XDS/RLS) and company (`DataAreaId`) partitioning — all enforced by the AOS — are skipped. This is a *pattern*
    candidate, not taint: even a parameterised, injection-safe statement still bypasses the security layer, which
    is the point. The labelled `safeSqlLiteral` case proves it — its SQL is safe from injection yet it is still a
    `direct_sql` candidate. The detector leaves the typed query API (`new Query` / `QueryRun`) alone and does not
    flag `OdbcConnection` (an *external* database, where the AOS model does not apply). X++ now scores precision
    100% / recall 100% across sql/query/code/command/path/ssrf/xxe/cross_company/direct_sql.
19. **X++ unsafe reflection (CWE-470)** added the "arbitrary class instantiated by name" dimension. X++ reflects
    through `SysDictClass` / `DictClass`: `new SysDictClass(classId).makeObject()` constructs and runs the logic
    of whatever class `classId` names. When that id comes from user input — directly, via `className2Id` /
    `classIdGet` wrapping input, or a variable assigned from input — the caller chooses which class runs, which is
    object injection / code execution. The detector flags only the input-derived case (pure data-flow): a literal
    `classNum(MyClass)` and a class id taken from an existing record's type (`classIdGet(record)`) are left alone,
    so a safe dynamic dispatch over known types is not mis-flagged. X++ now scores precision 100% / recall 100%
    across sql/query/code/command/path/ssrf/xxe/cross_company/direct_sql/unsafe_reflection.
20. **X++ insecure deserialization (CWE-502)** brought the existing `deserialization` category to X++. X++ reaches
    the .NET type-reconstructing formatters (`BinaryFormatter`, `NetDataContractSerializer`, `SoapFormatter`,
    `LosFormatter`, `ObjectStateFormatter`); deserializing attacker-influenced data with any of them allows object
    injection / code execution via gadget chains. The detector flags a `.Deserialize()` / `.ReadObject()` call on
    one — inline on `new <formatter>(...)` or through a variable whose nearest preceding declaration is one — and
    leaves the type-bound deserializers (`DataContractSerializer` / `XmlSerializer` with a fixed type) alone, the
    same native-vs-type-bound line the C# cases already draw. Resolving the receiver to its *nearest preceding*
    declaration keeps the check element-local, so the same variable name reused with different types across two
    methods of one class is scored correctly (an adversarial case in the corpus). X++ now scores precision 100% /
    recall 100% across sql/query/code/command/path/ssrf/xxe/cross_company/direct_sql/unsafe_reflection/
    deserialization.
21. **X++ weak cryptography (CWE-327 / CWE-328)** brought the existing `insecure_crypto` category to X++. X++
    reaches the .NET crypto classes, so a broken hash (`MD5`, `SHA-1`, `RIPEMD`), a weak cipher (`DES`, `3DES`,
    `RC2`, `RC4`) or `ECB` mode is reachable by naming the algorithm — a `new <provider>()`, a `<algo>::Create()`
    factory, a `CryptoConfig::CreateFromName("...")` string, or `CipherMode::ECB`. The detector flags those as a
    pattern candidate (the algorithm is the risk, independent of data flow) and leaves strong algorithms
    (`SHA-256`+/SHA-3, `AES`) and modes (`CBC`/`GCM`/`CTR`) alone. Comments are stripped but string literals are
    kept so the `CreateFromName` name matches, and a weak-algorithm name that only appears inside an unrelated
    string (a log message) is not flagged. Note the generic `insecure_crypto` pattern rules are scoped to `CODE`
    and X++ is not in that set, so this X++ detector is additive, not a duplicate. X++ now scores precision 100% /
    recall 100% across sql/query/code/command/path/ssrf/xxe/cross_company/direct_sql/unsafe_reflection/
    deserialization/insecure_crypto.
22. **X++ hard-coded credentials (CWE-798)** brought the existing `hardcoded_secret` category to X++. CIA's
    generic secrets scanner already flags connection strings and `password = "..."` assignments — and it runs on
    `.xpp` too (verified) — so re-implementing those would duplicate it. Instead this detector fills the gap the
    generic scanner misses: a password string literal passed to a .NET credential sink X++ reaches —
    `set_Password("...")` or `new NetworkCredential(user, "...")`. A pattern candidate (the literal is the risk); a
    variable, a credential-store lookup, an empty string or a `<placeholder>` / `${...}` template is not flagged.
    Adding the category surfaced a pre-existing true positive the generic scanner already reported — a password
    literal on a broken-auth corpus line (`auth_authz.py`) — now labelled with a second marker (`hardcoded_secret`
    alongside `weak_authentication`) so it scores as a TP rather than an unmatched finding. X++ now scores
    precision 100% / recall 100% across sql/query/code/command/path/ssrf/xxe/cross_company/direct_sql/
    unsafe_reflection/deserialization/insecure_crypto/hardcoded_secret.
23. **X++ insecure randomness / weak PRNG (CWE-338)** extended the existing `insecure_crypto` category to X++
    randomness. X++ reaches two predictable, clock-seeded generators — the .NET `System.Random` and the native X++
    `RandomGenerate` class — and the generic `CIA-SEC-CRYPTO-WEAK-RANDOM` rule is scoped to `CODE` (which does not
    include X++), so it never runs here; this detector is additive. Like that generic rule, it is a *pattern*
    detector that fires only when a weak-PRNG sink shares a statement with a security-value keyword (token / secret
    / password / salt / nonce / otp / session / ...), which keeps it off the many benign uses (sampling, jitter,
    test data). A line that also names a CSPRNG (`RandomNumberGenerator` / `RNGCryptoServiceProvider` /
    `SecureRandom`) is suppressed. X++ now scores precision 100% / recall 100% across
    sql/query/code/command/path/ssrf/xxe/cross_company/direct_sql/unsafe_reflection/deserialization/insecure_crypto/
    hardcoded_secret (insecure_crypto now spans weak crypto and weak PRNG).
24. **X++ LDAP / Active Directory injection (CWE-90)** added a sixth dynamic-code injection family to the X++
    engine. X++ reaches Active Directory through the .NET `System.DirectoryServices` surface, so a search filter
    built by concatenating / `strFmt`-ing user input into a `DirectorySearcher` (the constructor, or the
    `set_Filter(...)` setter) is an LDAP-injection candidate. It reuses the same data-flow machinery as the other
    injection families: a filter fed by a known user-input getter (form control, dialog, args, request) is a
    **data-flow** (tainted, scored) hit; a dynamically built filter with no such source is a **pattern** hit
    (reported, not scored); a static or non-input filter is not flagged. There is no LDAP rule in the generic
    scanner at all, so it is additive. X++ now scores precision 100% / recall 100% across
    sql/query/code/command/path/ssrf/ldap/xxe/cross_company/direct_sql/unsafe_reflection/deserialization/
    insecure_crypto/hardcoded_secret.
25. **X++ cross-site scripting (CWE-79)** added a seventh dynamic-code injection family to the X++ engine, and the
    first X++ contribution to the existing `xss` category (which already scores the generic JS / PHP / Python DOM
    and reflected-echo sinks). X++ renders HTML through a `FormHtmlControl` / `HtmlControl` setter
    (`setHtml` / `set_Html` / `set_InnerHtml`) or a raw `Response.Write`, so user input written to one of those
    without HTML-encoding is an XSS candidate. It reuses the injection data-flow machinery: a value fed by (or
    passed directly as) a known user-input getter is a **data-flow** (tainted, scored) hit; a dynamically built
    but non-input value is a **pattern** hit (reported, not scored); static / non-input HTML is not flagged. The
    generic `xss` rules are scoped to JS / C# / PHP / Python / template languages (not X++), so the X++ cases are
    additive — the `xss` category stays precision 100% / recall 100% with the X++ cases added. X++ now scores 100%
    across sql/query/code/command/path/ssrf/ldap/xss/xxe/cross_company/direct_sql/unsafe_reflection/
    deserialization/insecure_crypto/hardcoded_secret.
26. **X++ XPath injection, open redirect and e-mail/SMTP-header injection (CWE-643 / CWE-601 / CWE-93)** added
    three more dynamic-code injection families to the X++ engine (eighth, ninth and tenth), each a new benchmark
    category with no prior coverage anywhere: **XPath injection** (`xpath_injection`) — an XPath expression built
    from input reaching `SelectNodes()` / `SelectSingleNode()` on the `System.Xml` surface; **open redirect**
    (`open_redirect`) — a redirect target reaching `Response.Redirect()` / `set_RedirectLocation()`; and **e-mail /
    SMTP header injection** (`email_injection`) — input placed into an e-mail header (`SysMailerMessageBuilder`
    `addTo` / `setSubject` / `setFrom` or a `.NET` `MailMessage` header setter). All three reuse the injection
    data-flow machinery: a value fed by (or passed directly as) a known user-input getter is a **data-flow**
    (tainted, scored) hit, a dynamically built but non-input value is a **pattern** hit (reported, not scored), and
    a static / non-input / allow-listed value is not flagged. No generic rule covers any of the three, so they are
    additive. X++ now scores 100% across sql/query/code/command/path/ssrf/ldap/xss/xpath/open_redirect/email/xxe/
    cross_company/direct_sql/unsafe_reflection/deserialization/insecure_crypto/hardcoded_secret.
27. **X++ log injection, hard-coded cryptographic keys and sensitive data in logs (CWE-117 / CWE-321 / CWE-532)**
    added three more X++ security families, each a new benchmark category with no prior X++ coverage:
    **log injection / forging** (`log_injection`) — user input written to a log sink (`info` / `warning` / `error` /
    `checkFailed`, `infolog.add`, `Debug::printDebug`) without neutralising CR/LF, a data-flow family reusing the
    injection machinery (data-flow when a user-input getter feeds the message, else a pattern); **hard-coded
    cryptographic key / IV / salt** (`hardcoded_crypto_key`) — a literal key/IV/salt (`GetBytes("…")` or a literal
    KDF argument) handed to a .NET cipher key/IV setter or a `Rfc2898DeriveBytes` / `PasswordDeriveBytes` KDF, a
    pattern family distinct from the credential family (CWE-798, a password to a credential sink) and the algorithm
    family (CWE-327, a broken algorithm); and **sensitive data in logs** (`sensitive_log`) — a secret-looking value
    (password / token / connection string / key) written to a log sink, a pattern family. The generic CWE-321 and
    CWE-532 rules are committed-*file* classifiers (a file named like a private key; a shell-history file), never
    X++ code, so all three are additive. X++ now scores 100% across the above plus
    log_injection/hardcoded_crypto_key/sensitive_log.
28. **X++ format string, dangerous privilege assertion and exception exposure (CWE-134 / CWE-250 / CWE-209)** added
    three more X++ security families: **format string** (`format_string`) — a user-input value used as the *format
    string* (first argument) of `strFmt()` / `String::Format()`, a data-flow family reusing the injection machinery
    (input passed as a format *argument*, the correct usage, is not flagged); **dangerous privilege assertion**
    (`unnecessary_privilege`) — a Code Access Security permission (`SqlStatementExecutePermission` /
    `InteropPermission` / `FileIOPermission` / …) elevated with `.assert()`, which runs the following code beyond the
    caller's rights, a pattern family distinct from the direct-SQL family and the `skipAOSValidation` best-practice
    rule (`revertAssert()` / `.demand()` are not flagged); and **exception exposure** (`error_exposure`) — an
    exception stack trace / `ToString()` reaching a user-facing log, a pattern family (logging only the message, or
    the developer-only `Debug::printDebug` sink, is not flagged). The generic `format_string` rule is C/C++-only and
    the generic CWE-209 rules are config/ASP.NET/PHP-only, so all three X++ code-level detectors are additive. X++
    now scores 100% across the above plus format_string/unnecessary_privilege/error_exposure.
29. **X++ missing authorization on an entry point (CWE-862)** added one more X++ security family:
    **missing authorization** (`missing_authorization`) — a client-callable entry point (a service operation, or a
    method reached through a menu item / AIF / OData) annotated `[SysEntryPointAttribute(false)]`, which turns off
    the automatic server-side authorization (customized-permission) check D365 would otherwise run. A single-line
    pattern candidate; `[SysEntryPointAttribute(true)]`, the default (no attribute) and a commented-out attribute
    are not flagged. No existing detector covered this (the security graph's "entry point" is role→privilege
    metadata, not an X++ code check), so it is additive. X++ now scores 100% including missing_authorization.
30. **X++ insecure temporary file (CWE-377)** added one more X++ security family: **insecure temporary file**
    (`insecure_temp_file`) — a temporary file created with a predictable name (`System.IO.Path::GetTempFileName()`,
    which returns a predictably-named file with a creation/use race) or in a fixed, world-writable location
    (a hard-coded `C:\Temp\...` / `C:\Windows\Temp\...` / `/tmp/...` path literal an attacker can predict and
    pre-create). A single-line pattern candidate; a cryptographically random name (`GetRandomFileName`), a
    per-user / configured directory, and a commented-out path are not flagged. No existing detector covered
    CWE-377, so it is additive. X++ now scores 100% including insecure_temp_file.
31. **X++ privilege-assertion and exception-exposure detectors now reason across lines** (fewer false negatives,
    no new false positives): `XPP-SEC-PRIVASSERT` (CWE-250) catches `perm = new SqlStatementExecutePermission(...);`
    … `perm.assert();` (a local bound to a freshly constructed CAS permission, then asserted on a later line), and
    `XPP-SEC-EXCEXPOSE` (CWE-209) catches `str d = ex.getStackTrace();` … `error(d);` (a local bound to an
    exception's stack trace / `ToString()`, then written to a user-facing log later), in addition to the
    original same-line forms. Each tracks the local only within its brace scope, so a same-named local reused in
    another method is not matched — the `unnecessary_privilege` and `error_exposure` categories each gained a
    cross-line vulnerable + safe case and still score 100%.
32. **X++ direct-SQL detector now catches a handed-in connection** (fewer false negatives, no new false
    positives): `XPP-SEC-DIRECTSQL` (CWE-285) already flagged `new Connection()` / `new UserConnection()`, but a
    kernel connection often arrives as a method parameter, a field or from a helper — no `new` in view — and only
    `<conn>.createStatement()` reveals the direct-ADO bypass of AOS security. The detector now tracks a connection
    by its declared type (`Connection` / `UserConnection`) within its brace scope and flags that `createStatement`.
    A connection built with `new …Connection()` in scope is already flagged at the instantiation line, so its
    `createStatement` is suppressed (no double count), and `OdbcConnection` (an external DB, not an AOS bypass)
    stays excluded whether built with `new` or handed in. The `direct_sql` category gained a handed-in vulnerable
    case and a handed-in-OdbcConnection safe case and still scores 100%.
33. **X++ unsafe-reflection detector now follows a multi-hop data-flow chain** (fewer false negatives, no new
    false positives): `XPP-SEC-REFLECT` (CWE-470) flags a `SysDictClass` / `DictClass` whose class id is chosen by
    user input. It used to resolve the class-id argument through a single assignment; it now traces it
    transitively through intermediate locals and wrapper calls, so input laundered across several lines —
    `name = _args.parm();` … `classId = className2Id(name);` … `new SysDictClass(classId)` — is still caught. The
    walk has a visited guard (reference cycles terminate) and a hop cap. A compile-time `classNum()` literal copied
    through locals, and a class id from a record's type (`classIdGet(record)`), reach no source and stay unflagged.
    The `unsafe_reflection` category gained a laundered-input vulnerable case and a laundered-literal safe case and
    still scores 100%.
34. **X++ hard-coded-credential detector now catches a password held in a variable** (fewer false negatives, no
    new false positives): `XPP-SEC-HARDCRED` (CWE-798) flagged a literal passed straight to a .NET credential sink
    (`set_Password("...")` / `new NetworkCredential(user, "...")`). It now also resolves a bare-variable password
    argument to its nearest assignment, so `str v = "...";` … `cred.set_Password(v);` is caught. This matters where
    the generic secrets scanner misses it: that scanner flags a secret-*named* assignment (`pwd = "..."`), so an
    innocuously-named local (`str v = "..."`) slips past it, and the sink is then the only signal the value is a
    password. A variable resolving to a credential-store lookup, another variable, an empty string or a
    `<placeholder>` / `${template}` is not flagged. The `hardcoded_secret` category gained a via-local vulnerable
    case and a via-local-from-store safe case and still scores 100%.
35. **X++ weak-crypto and hard-coded-key detectors now resolve a value held in a variable** (fewer false
    negatives, no new false positives): `XPP-SEC-WEAKCRYPTO` (CWE-327/328) flagged a broken algorithm named as a
    literal; it now also resolves an algorithm name passed to `CryptoConfig::CreateFromName` / `Create` through a
    local (`str algo = "MD5"; …CreateFromName(algo)`), with the known-weak-name set as the guard so a strong
    (SHA-256, AES) or unrelated name is not flagged. `XPP-SEC-CRYPTOKEY` (CWE-321) flagged literal key material on
    the cipher-setter line; it now also resolves a key/IV variable to its nearest assignment, so key bytes built
    from a literal into a local (`var key = Encoding::get_UTF8().GetBytes("..."); aes.set_Key(key);`) are caught —
    a shape the generic secrets scanner misses, since it only classifies a literal as a crypto key when the
    `set_` sink is on the same line. A key/IV variable resolving to a vault lookup, a secure RNG, a placeholder or
    an empty literal is not flagged. The `insecure_crypto` and `hardcoded_crypto_key` categories each gained a
    via-local vulnerable case and a via-local safe case and still score 100%.
36. **X++ query-range-injection detector now follows a multi-hop data-flow chain** (fewer false negatives, no new
    false positives): `XPP-SEC-QRANGE` (CWE-89) flags user input placed into a `QueryBuildRange.value(...)` without
    the escaping helpers `queryValue()` / `SysQuery::value()`. It used to resolve the range argument through a
    single assignment; it now traces it transitively through intermediate locals, so input laundered across several
    lines — `raw = _args.parm();` … `f = raw;` … `qbr.value(f)` — is still caught. The walk has a visited guard
    (reference cycles terminate) and a hop cap, and keeps the escaping helpers as a short-circuit so a value
    neutralised anywhere along the chain (`f = SysQuery::value(raw)`) stays unflagged, as does a literal laundered
    through locals. The `query_injection` category gained a laundered-input vulnerable case and a
    laundered-then-escaped safe case and still scores 100%.

The corpus covers SSRF, authentication/authorization, privilege management and insecure permissions —
every category the coverage matrix reports as covered for code files has at least one labelled vulnerable and
one safe case.

**Keep this in proportion:** 100% here means "100% on these 389 labelled cases", not "100% on real code". The
number is only meaningful as the corpus keeps growing to cover more languages, patterns and tricky look-alikes —
so the right use is to **grow the corpus and watch precision/recall over time**, re-running `cia benchmark` after
any detector change. For the honest counterpart — the X++ detectors run over real third-party code, where recall
is not measurable and every hit is a candidate — see [`EXTERNAL_MEASUREMENT.md`](EXTERNAL_MEASUREMENT.md)
(reproduce with `scripts/measure_external_xpp.py`).
