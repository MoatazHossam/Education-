# Known limitations

CIA reports its own limitations in every report (standing limitations plus run-specific ones such as missing
tools or partially analysed files). This page lists the standing ones.

## What CIA is, and is not

CIA is a **complement** to the security tooling you already have, not a competitor to it and not a replacement for
it. It is a local-first, static, first-pass layer that produces evidence-based *candidates*; it is **not** a
penetration test, a dynamic (DAST) scan, a human code review, a compliance sign-off, or the Microsoft X++
compiler. For the languages and checks a dedicated SAST/DAST product already covers well, use that product — CIA
does not try to out-do it. CIA aims to be useful in the gap those tools leave: running entirely offline under NDA,
auditing a whole portfolio in one pass, and reading X++ / Dynamics 365 F&O that mainstream SAST does not parse.
Every finding is a candidate to review, never proof of a vulnerability, and **absence of findings is not evidence
of security**. Stating this plainly is deliberate: the honesty is what makes the rest of a CIA report credible.

## Verification status of this release
- **Windows: verified on one Windows 10 PC.** CIA was developed and tested on Linux (Python 3.11 and 3.13) with the Windows start
  method for worker processes (`spawn`) and Windows path rules unit-tested. On 2026-12-10 `install.bat` and
  `run_cia.bat` were run on Windows 10 (Python 3.13.5) and the sample portfolio was analysed end to end through the
  dashboard with results identical to the reference run. The automated suite ran there too (375 passed; its 5
  failures - a README file-name case bug and a hardware-dependent timing test - were fixed, and the rerun gave
  381 passed, 2 skipped, 0 failed).
  `stop_cia.bat` and `analyze_zip.bat` were also verified there, so every batch file has run on Windows 10. Windows 11
  has not been tried.
- **No 5 GB _production_ archive was analysed.** The largest test is a synthetic **5.13 GB** archive of 188,619
  entries, analysed end to end to COMPLETE with 100% inventory and content coverage (162,591 eligible files, 0
  failed) and a peak of 1,199 MB resident memory - memory stays bounded, not proportional to archive size (see
  [ACCEPTANCE_TEST_REPORT.md](ACCEPTANCE_TEST_REPORT.md) for the per-phase measurements). It is synthetic test
  content, not a real production archive, and report generation dominated the run time at that scale.
- External scanners: Semgrep, Gitleaks and Syft were run **live** on 2026-12-17 (Semgrep 1.189.0, Gitleaks 8.18.4,
  Syft 1.0.1) and their CIA integration works end to end on the sample portfolio (see [TESTING.md](TESTING.md)).
  Trivy could not be installed in that environment, so its parser remains covered only by recorded/synthetic tool
  output. Which scanners actually run on any given host still depends on what is installed there.
- The Microsoft D365 F&O compiler (`xppc.exe`) integration is detection-only in testing; no Microsoft toolchain was available.

## Analysis depth
- **Parser-based** analysis exists for Python (`ast`) and for structured formats (JSON, YAML, XML, TOML, INI,
  MSBuild). JavaScript/TypeScript, C#, Java/Kotlin/Scala/Groovy, PHP, C/C++, SQL, shell/PowerShell, HTML/CSS
  and X++ use comment/string-aware **pattern** analysis with brace matching. Pattern analysis can miss constructs
  (macros, unusual formatting, generated code) and does not resolve types, overloads or call targets.
- Complexity for non-Python languages is a **keyword-count estimate**, labelled as such.
- Data-flow / taint analysis covers **Python, JavaScript/TypeScript, Java and C#** and is a high-signal
  *candidate*, never a proof: a cross-function pass within a file plus a cross-file pass across the project, using
  name-based call resolution (dynamic dispatch, monkey-patching, `getattr`/reflection are not followed; cross-file
  matches are lower confidence). Python uses an AST; JS/TS, Java and C# use the regex + brace scanner (no language
  parser runs), so they are more heuristic. C# **expression-bodied members** (`=> expr` with no brace body) are
  not analysed, and the un-annotated-parameter case is treated as not-a-source (conservative, favours precision).
  For every other language, injection findings are patterns ("user input may reach a query"), not data flow. No
  pass proves exploitability.
- The taint engine and the pattern rules run **independently** and their findings are unioned, so the pattern
  layer can over-flag a case the taint layer would clear: e.g. `new SqlCommand($"… {id}")` after
  `var id = int.Parse(request…)` is safe (the taint engine, which models `int.Parse` as a coercion sanitizer,
  stays quiet) yet the line-local interpolated-SQL **pattern** rule still flags it. Prefer the `data_flow`-basis
  findings (shown with a higher-confidence badge) when triaging; a pattern-only hit on an interpolated/concatenated
  query is a weaker signal.
- Insecure deserialization: the C# taint engine flags request data reaching a **native .NET formatter**
  (`BinaryFormatter`/`SoapFormatter`/`NetDataContractSerializer`/`LosFormatter`/`ObjectStateFormatter`) named in
  the same statement as the deserialize call; a formatter stored in a variable and deserialized on a later line,
  and configuration-dependent cases (`JavaScriptSerializer` with a type resolver, Json.NET `TypeNameHandling`),
  are left to the `CIA-SEC-DESER-DOTNET` pattern rule instead.
- Import resolution is static and convention-based (Python packages, relative JS imports, Java/PHP paths, C#
  namespaces); dynamic imports, path aliases, dependency injection and reflection are not resolved.
- The **Code Map** (file dependency/impact graph, change hotspots, blast radius) and the D365 **Dependency Map**
  are drawn from these static, resolved imports only — not a runtime call graph. Fan-in rankings and blast-radius
  sets are therefore lower bounds (unresolved and dynamic imports are not counted), and an impact or blast set
  means "may be affected", not proof a change propagates. The symbol-level **Inside the file** drill-down shows
  containment and per-symbol metrics (complexity, parameter count) and attributes findings by line range; CIA
  stores no resolved call edges between functions, so it never shows "A calls B".
- Projects are never built or executed, so runtime behaviour, configuration-dependent paths and generated code
  are invisible. "Main execution paths" are static import paths from entry points, not runtime traces.
- Purpose/business functionality is only *quoted* from READMEs and manifests; CIA does not infer it. With the
  optional AI layer, interpretations are stored separately and labelled "AI interpretation".
- `.m` files are treated as Objective-C (not MATLAB), `.inc` as PHP, `.cls`/`.frm`/`.bas` as Visual Basic.
- Encoding detection for non-UTF-8 legacy files is heuristic (charset-normalizer).

## Security
- Secret detection is pattern/entropy based and not exhaustive; obfuscated or split secrets are missed. Findings
  in test directories have lower confidence. Absence of findings does not mean the code is secure.
- The embedded advisory list is a small curated reference (curation date in the report), **not** a
  vulnerability database. Use Trivy (with an up-to-date database) or another SCA tool for completeness; CIA only
  reports a vulnerability-database date when the tool provides it.
- Licence information is only available when the archive contains it (e.g. `composer.lock`, vendored package
  manifests); CIA does not look licences up online.
- "Outdated" dependencies are heuristic (internal version drift between projects, a dated end-of-life list); no
  registry is queried.

## D365 Finance & Operations
- X++ analysis is a tokenizer plus structural pattern analysis of X++ embedded in AOT XML. It is not compiler-level
  semantic analysis and does not replace the Microsoft X++ compiler or Best Practice checks.
- X++ dynamic-code injection detection (SQL `executeQuery`/`executeUpdate`, code `runBuf`/`evalBuf`, command
  `WinAPI::createProcess`/`Process::Start`, path `TextIo`/`BinaryIo`/`System.IO`, SSRF `System.Net`
  `WebRequest`/`WebClient`/`HttpClient`, LDAP/AD `DirectorySearcher`/`set_Filter`, XSS `setHtml`/`set_Html`/
  `set_InnerHtml`/`Response.Write`, XPath `SelectNodes`/`SelectSingleNode`, open-redirect `Response.Redirect`/
  `set_RedirectLocation`, e-mail-header `addTo`/`setSubject`/`MailMessage` setters, log `info`/`warning`/`error`/
  `checkFailed`/`infolog.add`/`Debug::printDebug`) is comment- and string-aware
  text analysis scoped to one AOT element
  (`XPP-SEC-SQLI`/`-EXEC`/`-CMDI`/`-PATH`/`-SSRF`/`-LDAP`/`-XSS`/`-XPATH`/`-REDIRECT`/`-MAILHEADER`/`-LOGINJECT`/`-FORMATSTR`).
  Variable tracking follows the assignment nearest *before* the
  sink; it does not resolve values passed across methods, through fields/tables, or returned from helper functions,
  and a flagged finding is a *candidate*, not proof the input is attacker-controlled. A finding is raised at higher
  confidence (`tainted`, data-flow) only when a known D365 user-input getter (form control, dialog field,
  `args`/`parm`, web/OData request) feeds the argument — for SSRF, XSS, XPath, open-redirect, e-mail-header,
  log injection and format string (a user-input value used as the format string itself, not a format argument),
  this includes a value taken wholly from
  an input getter, not only a concatenated one; otherwise it is a dynamic-code *pattern*. For LDAP the detector
  does not model an LDAP-filter escaper, so an input value escaped for RFC 4515 before reaching the filter is still
  rated `tainted` (a candidate to review, not proof); and a filter set through a variable assigned in another
  method is missed. For XSS the detector does not model an HTML encoder either, so a value HTML-encoded before it
  reaches the sink is still rated `tainted`; and the response-write sink is matched only on a receiver whose name
  ends in `Response` (e.g. `httpResponse.Write`), so a response reached through a chained getter such as
  `get_Response().Write` is missed. Likewise, the XPath detector models no XPath-variable binding / escaper, the
  open-redirect detector no allow-list check (and its sink is matched only on a `*Response.Redirect` receiver or
  `set_RedirectLocation`), the e-mail-header detector no CR/LF stripper, and the log-injection detector no CR/LF
  stripper either (so a value with newlines removed before it is logged is still rated `tainted`) — so a value
  sanitised by one of those before the sink is still rated `tainted` (a candidate to review, not proof). The
  analysis is intraprocedural
  text matching, so a value laundered through a sanitiser/validator CIA does not model, or through control flow it
  cannot see, may be mis-rated.
- X++ hard-coded cryptographic keys (`XPP-SEC-CRYPTOKEY`, CWE-321) and sensitive-data-in-logs (`XPP-SEC-LOGLEAK`,
  CWE-532) are *pattern* checks, not taint. CRYPTOKEY flags a literal key/IV/salt (via `GetBytes("…")` or a literal
  KDF argument) handed to a .NET cipher key/IV setter or a `Rfc2898DeriveBytes`/`PasswordDeriveBytes` KDF; it also
  resolves a key/IV variable one hop to its nearest assignment, so key bytes built from a literal into a local
  (`var key = …GetBytes("…"); aes.set_Key(key);`) are caught — a cross-line shape the generic secrets scanner
  misses, as that scanner only classifies a literal as a crypto key when the `set_` sink is on the same line. A
  key/IV variable resolving to a vault/config lookup, a secure RNG, a placeholder (`<key>`, `${…}`) or an empty
  literal is not flagged. The cross-line resolution is a single nearest-preceding assignment (not full data-flow)
  and covers the `set_Key`/`set_IV` setters only, so a key built over several hops, or a KDF whose literal salt is
  passed by variable, can still be missed. LOGLEAK flags a secret-looking
  *identifier* (password / token / connection string / key) on a log-sink line; it is a name-based heuristic, so a
  secret in a differently-named variable is missed and a non-secret value in a secret-named one is a candidate to
  review, not proof. Both are single-line, element-scoped. The generic CWE-321/CWE-532 rules are committed-*file*
  classifiers (a file named like a private key; a shell-history file), so these X++ code-level detectors are
  additive, not a duplicate.
- X++ dangerous privilege assertion (`XPP-SEC-PRIVASSERT`, CWE-250) and exception exposure (`XPP-SEC-EXCEXPOSE`,
  CWE-209) are *pattern* checks, not taint. PRIVASSERT flags a Code Access Security permission
  (`SqlStatementExecutePermission` / `InteropPermission` / `FileIOPermission` / …) reaching a `.assert()` — both
  the same-line `new …Permission(…).assert()` idiom and the cross-line form where the permission is built into a
  local and asserted on a later line (`perm = new …Permission(…);` … `perm.assert();`). The assert is a reviewable
  elevation (sometimes legitimate), a candidate, not proof of a flaw. `revertAssert()` and `.demand()` are not
  flagged, and it does not duplicate the `skipAOSValidation` best-practice rule (`XPP-BP-002`). EXCEXPOSE flags an
  exception stack trace / `ToString()` reaching a user-facing log sink
  (`info`/`warning`/`error`/`checkFailed`/`infolog.add`), both when the trace is in the sink's own argument and
  when it is captured into a local first (`str d = ex.getStackTrace();` … `error(d);`); logging only the exception
  message (`get_Message()`) is not flagged, and the developer-only `Debug::printDebug` sink is excluded. The
  cross-line reasoning for both tracks a local only within its **brace scope** (so a same-named local reused in
  another method is not matched); a value passed through a method call, a field, or a return value is still missed
  — this is a light intra-scope heuristic, not full taint. Both are element-scoped. The generic `format_string`
  rule is C/C++-only and the generic CWE-209 rules are config/ASP.NET/PHP-only, so the X++ format-string,
  privilege-assertion and exception-exposure detectors are additive, not duplicates.
- X++ missing authorization on an entry point (`XPP-SEC-ENTRYAUTH`, CWE-862) is a single-line *pattern* check: it
  flags a `[SysEntryPointAttribute(false)]` annotation, which turns off the automatic server-side authorization
  (customized-permission) check on a client-callable entry point. It reasons only about that attribute literal, so
  it does not confirm the method is actually reachable from the client, nor whether the developer enforces
  authorization by hand instead — the disabled check is a candidate to review, not proof of an exposure.
  `[SysEntryPointAttribute(true)]`, the default (no attribute) and a commented-out attribute are not flagged. It is
  distinct from the security graph's role→privilege→entry-point metadata (which is not an X++ code check), so it is
  additive, not a duplicate.
- X++ insecure temporary file (`XPP-SEC-TEMPFILE`, CWE-377) is a single-line *pattern* check with two shapes: a
  `System.IO.Path::GetTempFileName()` call (a predictably-named temp file with a creation/use race) and a
  hard-coded temp-directory path literal (`C:\Temp\...`, `C:\Windows\Temp\...`, `/tmp/...`, a fixed, shared,
  attacker-predictable location). It reasons only about the call and the literal, so it does not confirm the file
  is actually created, opened insecurely, or reachable by an attacker — the construct is a candidate to review,
  not proof. A cryptographically random name (`System.IO.Path::GetRandomFileName()`), a per-user / configured
  directory, and a commented-out path are not flagged. No existing detector covered CWE-377, so it is additive.
- X++ unsafe-XML (XXE, `XPP-SEC-XXE`, CWE-611) is a *configuration* check, not taint: it flags an XML reader or
  document explicitly set to resolve DTDs/external entities (`DtdProcessing::Parse`, or an `XmlResolver` left
  non-null) and treats the hardened forms (`Prohibit`/`Ignore`, `XmlResolver = null`) as safe. It reasons about the
  parser configuration, not about whether untrusted XML actually reaches that parser, so a finding is a
  static-risk *candidate*; it does not track the XML source, and a parser hardened in a different method or through
  a shared helper than the one that loads the XML may be mis-rated.
- X++ cross-company access (`XPP-SEC-XCOMPANY`, CWE-284) flags, as a legal-entity *data-isolation* candidate, a
  `crossCompany` select not restricted to a specific company set, and a `changeCompany()` whose target derives
  from user input. Cross-company access is sometimes legitimate (consolidation, authorised cross-entity work), so
  every hit is a *candidate* to review against the user's granted companies, not a confirmed leak — this is the
  confidentiality lens on the same construct the performance note (`XPP-BP-008`) already reports, not a claim of
  exploitability. The check is intraprocedural text analysis: it does not know which companies the running user is
  actually granted, and a dynamic-but-not-input `changeCompany` (e.g. iterating a record's `dataAreaId`) is left
  unflagged to keep precision high, so a genuine isolation issue reached only through such a path can be missed.
- X++ query range injection (`XPP-SEC-QRANGE`, CWE-89) flags user input placed into a `QueryBuildRange` /
  `QueryFilter` `.value(...)` without the escaping helpers `queryValue()` / `SysQuery::value()`. It traces the
  range argument transitively through intermediate locals (with a visited guard and a hop cap), so input laundered
  across several lines (`raw = _args.parm(); f = raw; qbr.value(f)`) is caught; it models those two helpers as
  sanitisers — a value neutralised inline or anywhere along the chain is treated as safe — and
  `SysQuery::valueUnlimited()` as *not* one. It fires only for an input-derived, unescaped range value, so a hit
  is a data-flow *candidate*, not proof the input is attacker-controlled or that the range is exploitable. The
  sanitiser short-circuit is coarse: an escaping helper anywhere in the resolved expression marks it safe, so a
  tainted value concatenated alongside an unrelated escaped one can be missed. It recognises a range by an
  `addRange` / `findOrCreateRange` / `addQueryFilter` result or a declared `QueryBuildRange` variable; a
  `.value()` on a range reached another way, input assembled by concatenation, or an escaping helper CIA does not
  model, may be mis-rated.
- X++ direct SQL (`XPP-SEC-DIRECTSQL`, CWE-285) flags use of the kernel `Connection` / `UserConnection` classes,
  which open a direct ADO connection to the AX database and so bypass the AOS data-security layer (table/field
  permissions, record-level/XDS security, company partitioning). It is a *pattern* detector, not taint: it fires
  whether or not the SQL is injection-safe, because the bypass — not injection — is the concern, so even a static
  statement is flagged. It catches two forms: the **instantiation** (`new Connection()` / `new UserConnection()`),
  and, across lines within a brace scope, `<conn>.createStatement()` on a connection whose declared type is
  `Connection` / `UserConnection` but that was **handed in** (a method parameter, a field, or a local declared
  without `new` here) — the case the instantiation check alone misses. A connection built with `new …Connection()`
  in scope is already flagged at that line, so its `createStatement` is suppressed (no double count). Direct SQL is
  occasionally legitimate (performance-critical batch/ETL work), so every hit is a *candidate* to review, not a
  confirmed leak; CIA does not check whether `SqlStatementExecutePermission` is asserted or whether the access is
  authorised. It does not flag `OdbcConnection` (an external database, outside the AOS model), whether that
  connection is built with `new` or handed in. The handed-in tracking is a light, brace-scoped, type-name
  heuristic: a connection reached only through a method return value, a container, or a `createStatement` call on
  an expression rather than a plain variable can still be missed, and it is not full type inference.
- X++ unsafe reflection (`XPP-SEC-REFLECT`, CWE-470) flags a `SysDictClass` / `DictClass` instantiated with a
  class id derived from user input (directly, via `className2Id` / `classIdGet` wrapping input, or assigned from
  input), so `makeObject()` could construct an attacker-chosen class. The class-id argument is traced
  *transitively* through intermediate locals and wrapper calls — input laundered across several assignments
  (`name = _args.parm();` … `classId = className2Id(name);` … `new SysDictClass(classId)`) is still caught — with
  a visited guard so reference cycles terminate and a hop cap that bounds the walk (a chain longer than the cap,
  or one that leaves the element, can still be missed). It fires only for the input-derived case, so a hit is a
  data-flow *candidate*, not proof the class is attacker-controlled; a literal `classNum(...)` and a class id
  taken from an existing record's type (`classIdGet(record)`) reach no source and are deliberately left unflagged
  to keep precision high, so a genuine reflection issue reached only through such a path can be missed. Resolution
  uses the nearest-preceding assignment of each variable in the element, not full control-flow, so a value whose
  provenance depends on branch order may be approximated. It recognises reflection by the `SysDictClass` /
  `DictClass` constructor, so a different reflection primitive may be mis-rated.
- X++ insecure deserialization (`XPP-SEC-DESER`, CWE-502) flags a `.Deserialize()` / `.ReadObject()` call on an
  unsafe .NET formatter (`BinaryFormatter`, `NetDataContractSerializer`, `SoapFormatter`, `LosFormatter`,
  `ObjectStateFormatter`) — inline on `new <formatter>()` or through a variable whose nearest preceding
  declaration is one. It is a *pattern* detector: the formatter type is unsafe by design, so a hit is a
  static-risk candidate regardless of whether CIA can prove the data is attacker-controlled. It deliberately does
  not flag type-bound deserializers (`DataContractSerializer` / `XmlSerializer` with a fixed type). The receiver's
  type is resolved to its nearest preceding declaration (element-local), so a formatter obtained another way
  (returned from a helper, read from a field) or reached across methods can be missed, and a custom class whose
  name happens to end in one of the formatter names could be mis-flagged.
- X++ weak cryptography (`XPP-SEC-WEAKCRYPTO`, CWE-327 / CWE-328) flags a broken hash (MD5 / SHA-1 / RIPEMD), a
  weak cipher (DES / 3DES / RC2 / RC4) or ECB mode named through the .NET crypto classes — a `new <provider>()`,
  a `<algo>::Create()`, a `CreateFromName("...")` string, or `CipherMode::ECB`. It is a *pattern* detector (the
  algorithm is the risk, not data flow) and leaves strong algorithms (SHA-256+/SHA-3, AES) and modes (CBC/GCM/CTR)
  alone. Besides a literal algorithm name in the call, it resolves an algorithm name passed to
  `CreateFromName`/`Create` through a local one hop to its nearest assignment (`str algo = "MD5"; …CreateFromName`
  `(algo)`), with the known-weak-name set as the guard so a strong or unrelated name is not flagged. An algorithm
  read from configuration, assembled over several hops or chosen at runtime beyond that one assignment is not
  traced, a weak provider reached through a non-standard wrapper can be missed, and a `Create(var)` whose variable
  resolves to a weak-algorithm-name string on an unrelated object could be mis-flagged. It does not judge *use* —
  a broken hash computed for a non-security checksum is still reported as a candidate to review.
- X++ hard-coded credentials (`XPP-SEC-HARDCRED`, CWE-798) flags a password passed to a .NET credential sink —
  `set_Password(...)` or `new NetworkCredential(user, ...)` — either as a string literal in the call or, across
  lines, as a bare local variable whose nearest preceding assignment is a literal (`str v = "..."; cred`
  `.set_Password(v);`). It is a *pattern* detector and deliberately covers only the .NET-interop credential sinks;
  connection strings and secret-*named* `password = "..."` assignments are already reported by CIA's generic
  secrets scanner (which runs on X++ too), so this detector does not re-implement them — the cross-line form adds
  the sink-side signal that scanner misses when the local is innocuously named (`str v = "..."`), where the sink
  is the only evidence the value is a password. A non-empty, non-template literal is a candidate; a variable
  resolving to a credential-store lookup, another variable, an empty string or a `<placeholder>` / `${...}`
  template is not flagged. The cross-line resolution is a single nearest-preceding assignment (not full
  data-flow), so a password built by concatenation, returned from a helper, or reached through a computed
  username argument can be missed, and a literal that is a genuine non-secret can be a false positive.
- X++ insecure randomness (`XPP-SEC-WEAKRAND`, CWE-338) flags a non-cryptographic PRNG — .NET `System.Random` or
  the X++ `RandomGenerate` class — used *on the same statement* as a security-value keyword (token / password /
  salt / nonce / otp / session / ...). It is a *pattern* detector: the same-statement requirement mirrors CIA's
  generic weak-random rule and keeps false positives low on the many benign uses (sampling, jitter, test data),
  but it means a weak PRNG whose output flows into a security value only on a *later* line (constructed here, used
  there through a variable) is missed. It does not trace the value's use, so it cannot confirm the randomness is
  actually security-relevant; and a non-security value that merely happens to share a line with one of those
  keywords could be a false positive. A CSPRNG named on the line suppresses it.
- Overlayering is reported only with metadata evidence; otherwise "insufficient evidence".
- Performance items are static risk indicators or runtime-verification requirements, never runtime facts.
- Segregation of Duties is name-based *candidates* (SEC-D365-003) by default. With a supplied business SoD matrix
  (`d365.sod_rules_file`) CIA reports rule-based **role-level** conflicts (SEC-D365-006), and with a user-role
  assignment export (`d365.user_role_assignments_file`) **user-level** conflicts (SEC-D365-007). These are only as
  complete as the matrix and the metadata present — roles a user holds that are not in the archive are counted, not
  expanded — so a full SoD attestation still needs the organisation's complete SoD rules and assignment data.
- Microsoft compiler/BP diagnostics appear only when the tooling is installed, configured and explicitly authorised.
- Best Practice suppression lists (`AxIgnoreDiagnosticList`) are listed as found. The field names CIA maps
  (`DiagnosticType`, `Severity`, `Path`, `Moniker`, `Justification`) match the template that Microsoft ships in its own
  suppression files (seen in the 10.0.41 Tutorial package). An entry whose fields have other names is shown
  unchanged, with an empty rule or justification column. CIA does not check whether a suppressed warning would still
  occur.
- Run comparison matches D365 findings by rule, element, path, line and message. A finding whose line moved, or whose
  message changed, is shown as resolved plus new.
- Table index rules rely on the platform defaults (a table without `PrimaryIndex` uses its lowest-ID unique index,
  normally the RecId index). The effective clustered index is not derived; MD-TBL-002 only asks for verification.
- The label translation check (MD-LBL-002/003) compares label IDs only. It does not judge translation quality,
  does not notice English text copied into an Arabic file, and does not check that label IDs used in code or
  metadata exist in any label file. A label file that exists in a single language is not reported unless
  `d365.required_label_languages` is set.
- Organisational rules (`d365.custom_rules_file`) are only as precise as their patterns. `code_pattern` matches
  text in the code (comments removed), not compiled semantics. `forbidden_reference` sees only references CIA's
  X++ parser and metadata reader extract, and misses dynamic access (names in strings, `DictTable` by id ...).
  `metadata_property` reads only top-level simple properties of the element XML, not nested ones such as field
  properties.
- A slow regular expression in an organisational rule is stopped after 120 s in total, but a single pathological
  match cannot be interrupted; check new patterns on a small archive first.
- The business-process map knows a fixed list of standard element names per process. The public-sector categories
  (budget control and encumbrances, budget reservations, grants, year-end closing, fund accounting, tendering,
  billing codes) list standard **tables** only, checked against Microsoft's Common Data Model reference for F&O;
  standard classes of those features are not in the list yet, so a customisation that only extends or calls such
  a class is not mapped to the process. Each standard name belongs to one process only, and a customisation that
  touches none of the listed names appears under no process. An organisation can add processes and names in
  `d365.process_catalog_file`.
- Rows with basis `declared` come from the organisation's process catalog: CIA records the statement and checks only
  that the element exists in the archive, not that its code belongs to that process.

## Android packages (APK)
- APKs are inventoried without decompiling: the binary manifest, the file list, the signature and the text files
  inside the APK are read. DEX bytecode and compiled resources are not analysed, so code-level issues inside an APK
  are not reported. To analyse the code, include the app's source project in the archive.
- Exported components are a manifest fact (heuristic warning). Whether they can be misused needs review of their code.
- Android App Bundles (`.aab`), split APK sets (`.apks`, `.xapk`) and archives nested inside an APK are not inspected.
- Signatures are not verified: CIA reads the signer certificate (subject, validity, fingerprint) but does not check
  that the signature matches the contents.
- The parser was checked against a real third-party APK and an independent parser (pyaxmlparser) and openssl, with
  identical results; heavily obfuscated or packed manifests may still not be readable (reported per APK).

## Cross-project intelligence
- Near-duplicate detection uses 32-bin MinHash signatures: similarity values are estimates (resolution ~0.03);
  very small files (< 30 token shingles) are not compared; extremely common boilerplate buckets are skipped (logged).
- Similarity classifications ("likely versions", "embedded copy") are hypotheses based on content/structure
  overlap; name similarity is supporting evidence only.
- Inactivity is inferred from Git reflog timestamps or archive file timestamps, which can be reset by copying/zipping.

## Scale and platform
- Python's `zipfile` keeps the central directory in memory (~0.5 KB per entry): about 1 GB for 2 million entries.
- SQLite is single-writer: one analysis at a time per database is the supported mode (runs are queued by the user).
- Excel sheets are capped at `reports.max_excel_rows` (1,000,000); the full inventory is also exported as CSV.
- PDF fonts: Arial (Windows) or DejaVu/Liberation; Arabic text is not shaped in the PDF.
- Mermaid diagrams are rendered in the dashboard (vendored Mermaid) but appear as Mermaid source in DOCX/HTML exports.
- The native "Browse..." file dialog needs a desktop session (tkinter); on headless machines use the folder browser or a path.
