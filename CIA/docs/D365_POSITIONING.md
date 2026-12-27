# D365 F&O positioning (GTM working doc)

Internal go-to-market doc. It explains **why CIA's Dynamics 365 Finance & Operations module is the natural place
to lead** — the capability with no direct equivalent today — and how to open a conversation with it. Pairs with
[PRICING.md](PRICING.md); the technical reference is [D365_FO.md](D365_FO.md). Honesty guardrails apply here as
everywhere: CIA is a static analysis layer, never a compiler, a runtime check, or a "full audit", and every claim
below is a capability CIA actually has today.

> **Tone, on purpose: a complement, not a competitor.** Nothing here claims CIA beats or replaces another tool.
> CIA is a local-first, first-pass layer that works *alongside* the Microsoft toolchain and whatever SAST/DAST a
> client already runs. We lead with D365 F&O not because we "win" there but because it is an under-served gap:
> mainstream SAST tools don't parse X++, so CIA adds something where little else does — while staying a candidate
> generator for review, never a replacement for the compiler, a pentest, or human judgement.

## The one-line pitch

> **CIA reads a whole D365 F&O codebase — X++ *and* the AOT metadata — and hands you an evidence-based
> assessment (code quality, extension/upgrade risk, performance, a role→duty→privilege security graph, an ERP
> business-process map) without sending a byte of source to the cloud.**

## Why it's distinctive (and where it fits)

- **An under-served gap, not a contest.** General SAST tools don't understand X++ or the AOT; D365 ALM tooling
  (Lifecycle Services, the Best Practice compiler) checks compile-time rules but doesn't produce a
  portfolio-level, evidence-based *assessment* a consultancy can hand to a client. CIA sits in that gap as a
  complement — it doesn't try to out-do the compiler or any SAST/DAST product, it covers ground they leave open.
- **It understands both halves of D365.** A real X++ tokenizer + structural parser (classes, methods,
  delegates, event handlers, Chain of Command incl. wrappers missing `next`, select/while-select, tts, batch
  classes) **and** a metadata engine over the AOT (tables, forms, data entities, queries, EDTs, enums, SSRS,
  workflows, services, security) with a cross-reference graph. Most tools do one or neither.
- **Local-first is non-negotiable here.** D365 implementations live inside banks, government and large
  enterprises under NDA. CIA runs on their machine and uploads nothing — often the *only* way a scan is allowed
  at all. (See [PRICING.md](PRICING.md): this is why the buyer can say yes.)
- **It speaks the buyer's language.** The ERP business-logic map covers GL, AP/AR, Procurement, Inventory,
  Warehouse, Fixed Assets, Projects, HR/Payroll, Tax — plus the public-sector processes (budget control &
  encumbrances, fund accounting, grants, fiscal periods, tendering) that government accounts care about.

## What lands in a first conversation

Concrete, evidence-backed outputs that a D365 practice lead immediately recognises:

- **Extension & upgrade risk** — CoC wrappers that never call `next`, overlayering (only with metadata
  evidence), coupling hot spots: the things that make the next Microsoft update painful.
- **Performance risk** — `select` without filters/field lists, selects in loops (N+1 candidates), `tts` inside
  loops (long transactions), missing indexes on relation fields — each labelled *static risk* or *runtime
  verification required*, **never** asserted as a runtime fact.
- **Security architecture** — the role → duty → privilege → entry-point graph, excessive grants, unprotected
  entry points, and segregation-of-duties **candidates** (honestly: a full SoD finding needs the client's
  business rules and user-role assignments).
- **Injection & unsafe-XML risk in X++** — the four main injection shapes plus SSRF, LDAP/AD, XSS, XPath,
  open-redirect, e-mail-header, log and format-string, each flagged
  **data-flow** when a user-input getter (form / dialog / args / web / OData request) feeds the sink, otherwise as
  a pattern: dynamically built SQL reaching `executeQuery` / `executeUpdate` (CWE-89); dynamically built X++
  reaching `runBuf` / `evalBuf` (code injection, CWE-94); OS commands reaching `WinAPI::createProcess` /
  `Process::Start` (CWE-78); file paths reaching `TextIo` / `BinaryIo` / `System.IO` (path traversal, CWE-22); URLs
  reaching `System.Net` `WebRequest` / `WebClient` / `HttpClient` (SSRF, CWE-918); search filters reaching a
  `.NET` `DirectorySearcher` (LDAP/AD injection, CWE-90); user input written as HTML without encoding through a
  `FormHtmlControl` `setHtml` / `set_Html` / `set_InnerHtml` setter or a raw `Response.Write` (cross-site
  scripting, CWE-79); XPath expressions reaching `SelectNodes` / `SelectSingleNode` (XPath injection, CWE-643);
  redirect targets reaching `Response.Redirect` / `set_RedirectLocation` (open redirect, CWE-601); user input
  placed into an e-mail header via `SysMailerMessageBuilder` (`addTo` / `setSubject` / `setFrom`) or a `.NET`
  `MailMessage` setter (SMTP header injection, CWE-93); user input written to a log sink (`info` / `error` /
  `infolog.add` / `Debug::printDebug`) without CR/LF neutralisation (log injection / forging, CWE-117); and a
  user-input value used as the *format string* of `strFmt` / `String::Format` (uncontrolled format string, CWE-134 —
  input passed as a format *argument* is the safe usage and is not flagged). Plus **XXE**
  (CWE-611): an XML reader
  or document configured to resolve DTDs / external entities (`DtdProcessing::Parse`, non-null `XmlResolver`).
  Plus **query range injection** (CWE-89): user input placed into a `QueryBuildRange` / `QueryFilter` `.value()`
  **without** `queryValue()` / `SysQuery::value()` escaping — the gap in the *typed query API* Microsoft
  recommends as the safe alternative to dynamic SQL. Plus **direct SQL / AOS security bypass** (CWE-285): the
  kernel `Connection` / `UserConnection` classes open a direct ADO connection to the AX database, skipping the
  AOS data-security layer entirely — table/field permissions, record-level/XDS security and company partitioning
  — so even an injection-safe statement is a candidate to review. Plus **unsafe reflection** (CWE-470): a
  `SysDictClass` / `DictClass` whose class id comes from user input lets the caller choose which class
  `makeObject()` instantiates and runs — object injection / code execution by class name. Plus **insecure
  deserialization** (CWE-502): a `.Deserialize()` / `.ReadObject()` on an unsafe .NET formatter
  (`BinaryFormatter` / `NetDataContractSerializer` / `SoapFormatter` / `LosFormatter` / `ObjectStateFormatter`),
  which reconstruct arbitrary payload types (gadget chains → code execution), as against a type-bound
  deserializer. Plus **weak cryptography** (CWE-327 / CWE-328): a broken hash (`MD5` / `SHA-1` / `RIPEMD`), a weak
  cipher (`DES` / `3DES` / `RC2` / `RC4`) or `ECB` mode named through the .NET crypto classes, as against the
  strong algorithms (`SHA-256`+/SHA-3, `AES`, `CBC`/`GCM`). Plus **hard-coded credentials** (CWE-798): a password
  string literal passed to a .NET credential sink (`set_Password("...")` / `new NetworkCredential(user, "...")`),
  complementing CIA's generic secrets scanner (connection strings, `password = "..."`) with the X++/.NET-interop
  sinks it does not model. Plus **insecure randomness** (CWE-338): a security value (token / salt / nonce / OTP /
  session) built on the same statement as a non-cryptographic PRNG (.NET `System.Random` or the X++
  `RandomGenerate` class), as against a CSPRNG (`RandomNumberGenerator`). Plus **hard-coded cryptographic keys**
  (CWE-321): a literal key / IV / salt (`GetBytes("...")` or a literal KDF argument) handed to a .NET cipher
  key/IV setter or a `Rfc2898DeriveBytes` / `PasswordDeriveBytes` KDF — distinct from the credential family
  (a password to a credential sink) and the algorithm family (a broken algorithm): here the cipher may be strong
  yet the constant key makes the ciphertext reversible from source. Plus **sensitive data in logs** (CWE-532): a
  secret-looking value (password / token / connection string / key) written to a log sink. Plus **dangerous
  privilege assertion** (CWE-250): a Code Access Security permission (`SqlStatementExecutePermission` /
  `InteropPermission` / `FileIOPermission` / …) elevated with `.assert()`, which runs the following code beyond the
  caller's rights — a **candidate** to review (an assert is sometimes legitimate; `revertAssert()` / `.demand()`
  are not flagged). Plus **exception exposure** (CWE-209): an exception stack trace / `ToString()` written to a
  user-facing log, leaking server internals (a message-only log is not flagged). Plus **missing authorization on
  an entry point** (CWE-862): a client-callable method (service operation, or one reached via menu item / AIF /
  OData) annotated `[SysEntryPointAttribute(false)]`, which turns off the automatic server-side authorization check
  — a **candidate** to review (the disabled check may be intentional; `[SysEntryPointAttribute(true)]` and the
  default are not flagged). Plus **insecure temporary file** (CWE-377): a temp file with a predictable name
  (`System.IO.Path::GetTempFileName()`) or a fixed, world-writable location (a hard-coded `C:\Temp` / `/tmp` path)
  — a **candidate** (a random name via `GetRandomFileName()` and a per-user / configured directory are not
  flagged). The generic CWE-321 / CWE-532
  rules are committed-*file* classifiers, the generic `format_string` rule is C/C++-only and the generic CWE-209
  rules are config/ASP.NET-only, so these X++ code-level detectors are additive. Element-scoped
  static text analysis of the
  extracted X++ — never the compiler, never a runtime assertion. Mainstream SAST tools don't parse X++, so this
  is a gap CIA fills rather than a tool it competes with.
- **Cross-company / legal-entity isolation in X++ (CWE-284)** — the DataAreaId isolation boundary read as a
  *security* concern, not just a performance one: an unrestricted `crossCompany` select reads across every legal
  entity the user can see, and a `changeCompany()` whose target comes from user input lets the caller choose whose
  company data is touched. Flagged as **candidates** (cross-company access is sometimes authorised), to review
  against the user's granted companies — the confidentiality lens that sits beside the existing volume/performance
  note.
- **Best Practice suppressions** — every `<Model>_BPSuppressions.xml` entry the previous team chose to hide,
  listed with its rule and justification (and a count of those with no justification). This slide alone often
  sells the engagement.
- **Technical-debt register + integration catalog** — OData entities, custom services, DMF, business events,
  external connections, with direction and auth where discoverable.
- **Portfolio risk index** — a single 0–100 security-risk number with a band for the whole assessment, plus a
  trend across repeat runs of the same portfolio, so a practice lead can show whether the codebase is getting
  safer engagement over engagement. A deterministic, explainable heuristic — never a prediction, and absence of
  findings is not evidence of security.

## How to sell it (motion)

1. **Lead with D365**, not with "a code auditor". Enter the account on the module no one else has.
2. **Sample report as the demo** — "send us one model/package, get a CIA D365 assessment back"
   (see the PRICING.md funnel). The `CIA_D365_Assessment_<RUN>.docx` *is* the pitch.
3. **Land** with the D365 add-on on top of Pro; **expand** to the rest of the portfolio (the generic engine
   audits every other repo in the same run).
4. **Customisable without code from us** — the client can add their own naming/metadata/forbidden-API rules in a
   YAML file (`d365.custom_rules_file`); findings are tagged `org_rule` and never mixed with CIA's own or with
   Microsoft's. A cheap, sticky way to fit a client's standards.

## Honest limits to state up front (they build trust, they don't lose deals)

- CIA is **not** the Microsoft compiler. Compile / Best Practice runs happen **only** with explicit
  authorisation (`d365.allow_compiler_runs`) and the tooling present; otherwise static analysis continues and
  the limitation is reported. CIA never simulates a successful compilation.
- Metadata/performance items are static risk indicators or "runtime verification required" — never claimed as
  runtime facts.
- SoD results are **candidates**, not a compliance sign-off.
- Business-process mapping needs implementation evidence (extensions, CoC, handlers, data access to known
  standard tables); a name in a comment or string is not evidence.

Stating these is the differentiator — the honesty that makes the rest of the report credible.
