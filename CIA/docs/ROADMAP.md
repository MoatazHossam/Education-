# CIA roadmap — next steps

A living plan for where CIA goes next. The guiding principle: the two levers that raise CIA's value most are
**detection depth** and **go-to-market** — *not* more pattern rules or more languages (those have diminishing
returns). Everything below is ordered by impact.

Status legend: ☐ not started · ◐ in progress · ☑ done. Keep this file updated as work lands.

---

## 🎯 If we do only one thing

**Then:** interprocedural / cross-file dataflow for JS/TS + one independent external benchmark number — **both
landed** (cross-file taint for Java and JS/TS; OWASP Benchmark recall 2.3% → 40.8%, score 0.3% → 27.0%).

**Now:** replace the **regex + brace scanner with real (tree-sitter) parsers**, and add **framework entry-point
models**. The honest external recall (40.8%) is the gating weakness, and both trace back to the lack of a real
parser — this is the single highest-ROI step (see *Assessment* and *Horizon 1b* below). The internal
"100% / 100%" stays a **regression guard**, never a real-world accuracy claim, and we never let it be read as one.

---

## 📊 Assessment — honest state (Dec 2026)

A candid read of where CIA stands after the depth + GTM work above landed. Written in CIA's own spirit:
the measured number beats the flattering one.

**Real strengths (where CIA adds something others don't — a complement, not a claim to beat them):**
- **Privacy by design** — local-only, nothing uploaded, nothing executed. This opens the NDA / banking /
  government segment that cloud scanners are locked out of — the least-contested gap CIA fills.
- **D365 F&O module** — reading X++ *and* AOT metadata, the business-process map, and role→duty→privilege
  security analysis has **no direct equivalent today**. This is where to lead — not because it beats another
  tool, but because little else covers it.
- **Measured honesty** — scoring against the external OWASP Benchmark and publishing a modest number (rather
  than claiming) is rare in this space and is itself a trust asset.
- **CI-readiness** — SARIF / code-scanning, baseline/diff, confidence tiers and suggested fixes make it a
  pipeline gate, not just a report generator.

**The numbers, honestly (last measured):**
- *Internal:* 227 cases at 100% / 100% — but these are **our own** cases, so the figure's only real value is as a
  **regression guard**, never a generalisation claim.
- *External (OWASP Benchmark):* recall **40.8%** / precision **75.9%** / score **27.0%**. Precision is decent;
  **recall is the gating weakness** — as a sole SAST gate it still misses more than half the cases.
- Test suite 771 green; CWE coverage 16/25; OWASP Top 10 9/10.

**Architectural limits (root cause of the recall ceiling):**
- **No real parser** — taint runs on a regex + brace scanner. This caps precision/recall and is the single
  biggest reason recall is modest: it strains on complex code, frameworks, reflection, DI and async flows.
- **No framework models** — it doesn't know a Spring `@RequestMapping`, an Express route or a Django view is an
  entry point, so it misses genuine sources.
- **Uneven language depth** — Java strongest; JS/TS and Python partial; PHP pattern-only; no C#/Go/Ruby taint.
- **Marketing is slightly ahead of the engine** — the honest `recall` figure, not the collateral, is the real
  GTM constraint. The biggest lever on product value right now is **engineering, not marketing.**

---

## Horizon 1b — Engine foundations (break the recall ceiling) · highest ROI now

The assessment points to one conclusion: the next big value step is **detection depth via real parsing**, not
more rules or languages. Ordered by impact.

| # | Item | Why | Effort |
|---|------|-----|--------|
| 1b.1 | Replace the regex + brace scanner with **tree-sitter parsers** per language | Unblocks precision *and* recall; the fix most of the limits above trace back to | Large |
| 1b.2 | **Framework source/sink models** (Spring MVC / JAX-RS, Express / Koa, Django / Flask / FastAPI) | Captures real entry points → raises recall where it's weakest | Medium–Large |
| 1b.3 | Honest target: **recall ≥ 60%** on OWASP while holding **precision ≥ 75%**, each jump documented like the ones above | Turns "modest" into "credible SAST gate" | — |
| 1b.4 | Path-sensitivity + a wider sanitiser/validator library | Cuts the remaining same-file false positives | Medium |

**Mid-term (coverage & trust):** **C# taint** — not generic language sprawl, but aligned with where CIA is
strongest (D365 / .NET shops); **call-graph + reachability for SCA** to prioritise genuinely exploitable
dependencies; a **VS Code extension** surfacing findings inline.

**Longer-term (deepen the D365 strength):** **landed** — data-driven Segregation of Duties (a business SoD matrix +
user-role assignments → rule-based role/user conflicts `SEC-D365-006/007`, a `cia check-sod` validator, and a
dedicated section in the D365 report), deployable-package detection (warn and point the user at model source
when they feed a compiled build artifact), OData / data-entity exposure analysis (`SEC-D365-008/009`), an X++
security layer now spanning **twenty-seven families** — dynamic SQL (`XPP-SEC-SQLI`), query range injection
(`XPP-SEC-QRANGE` — input into a `QueryBuildRange`/`QueryFilter` `.value()` without `queryValue`/`SysQuery::value`
escaping), dynamic code via `runBuf`/`evalBuf` (`XPP-SEC-EXEC`), command injection (`XPP-SEC-CMDI`), path
traversal (`XPP-SEC-PATH`), SSRF (`XPP-SEC-SSRF`), LDAP/AD injection (`XPP-SEC-LDAP` — input concatenated into a
.NET `DirectorySearcher` filter), cross-site scripting (`XPP-SEC-XSS` — input written as HTML without encoding
through a `FormHtmlControl` `setHtml`/`set_Html`/`set_InnerHtml` setter or a raw `Response.Write`), XPath injection
(`XPP-SEC-XPATH` — input built into a `SelectNodes`/`SelectSingleNode` XPath expression), open redirect
(`XPP-SEC-REDIRECT` — an input-controlled `Response.Redirect`/`set_RedirectLocation` target), e-mail/SMTP header
injection (`XPP-SEC-MAILHEADER` — input placed into a `SysMailerMessageBuilder` / `.NET` `MailMessage` header),
unsafe-XML/XXE (`XPP-SEC-XXE`), cross-company legal-entity
isolation (`XPP-SEC-XCOMPANY`), direct SQL that bypasses the AOS data-security layer (`XPP-SEC-DIRECTSQL` —
a `Connection`/`UserConnection` skipping table/field/record/company security), unsafe reflection
(`XPP-SEC-REFLECT` — a `SysDictClass`/`DictClass` instantiating an input-chosen class), insecure
deserialization (`XPP-SEC-DESER` — an unsafe .NET formatter such as `BinaryFormatter`/`NetDataContractSerializer`)
weak cryptography (`XPP-SEC-WEAKCRYPTO` — a broken hash MD5/SHA-1/RIPEMD, a weak cipher DES/3DES/RC2/RC4, or
ECB mode), hard-coded credentials (`XPP-SEC-HARDCRED` — a password literal reaching a .NET credential sink
such as `set_Password`/`NetworkCredential`), insecure randomness (`XPP-SEC-WEAKRAND` — a security value built
from a non-cryptographic PRNG such as `System.Random`/`RandomGenerate`), log injection / forging
(`XPP-SEC-LOGINJECT` — input written to a log sink `info`/`error`/`infolog.add`/`Debug::printDebug` without CR/LF
neutralisation), hard-coded cryptographic keys (`XPP-SEC-CRYPTOKEY` — a literal key/IV/salt handed to a .NET cipher
or `Rfc2898DeriveBytes`/`PasswordDeriveBytes` KDF) and sensitive data in logs (`XPP-SEC-LOGLEAK` — a secret-looking
value written to a log sink), uncontrolled format string (`XPP-SEC-FORMATSTR` — a user-input value used as the
`strFmt`/`String::Format` format string, not a format argument), dangerous privilege assertion
(`XPP-SEC-PRIVASSERT` — a Code Access Security permission `SqlStatementExecutePermission`/`InteropPermission`/…
elevated with `.assert()` beyond the caller) and exception exposure (`XPP-SEC-EXCEXPOSE` — an exception stack
trace / `ToString()` written to a user-facing log), missing authorization on an entry point
(`XPP-SEC-ENTRYAUTH` — a client-callable method annotated `[SysEntryPointAttribute(false)]`, disabling the
server-side authorization check) and insecure temporary file (`XPP-SEC-TEMPFILE` — a predictable
`System.IO.Path::GetTempFileName()` name or a hard-coded `C:\Temp` / `/tmp` path), the injection, reflection, log and format-string families
flagged data-flow when a user-input getter feeds the sink else as a pattern — and **portfolio risk
scoring + trend over time** (a single heuristic portfolio risk index + band on the dashboard, a risk trend in
`cia compare`, and a **multi-run risk board** — `GET /api/runs/<run>/risk-trend` plus a dashboard chart of the index
across every completed run of the portfolio), and more **X++ Best-Practice rules** (`XPP-BP-010` leftover
`print`/`pause`, `XPP-BP-011` hardcoded file-system paths). This "deepen the D365 strength" track is now broadly
complete; further rules are added on demand.

**⚠️ Strategic tension to decide consciously:** any move toward **LLM-assisted triage / fix drafting** collides
with the "code never leaves the machine" promise. If pursued, it must be **optional and local-model only** —
otherwise it breaks the single strongest differentiator. Do not drift into it by accident.

---

## Horizon 1 — Depth (≈4–6 weeks) · highest impact

| # | Item | Why | Effort |
|---|------|-----|--------|
| 1.1 | Extend the taint engine from intraprocedural-Python to **cross-function, then cross-file**, for **JS/TS** (then Java) | Reachability instead of patterns: fewer FPs, catches FNs | Large |
| 1.2 | **Confidence tiers**: mark findings backed by dataflow vs pattern-only (build on the existing `verification` field) | Lets the reader trust the right findings | Medium |
| 1.3 | A **more realistic corpus** (beyond inline-marker synthetic cases) to measure true precision/recall | Honest measurement | Medium |

**First week (concrete start):**
- ☑ Spike: the Python taint model does **not** generalise directly — Python uses `ast`, and CIA runs no JS
  parser by design. Decision: build JS/TS taint on the existing regex + brace scanner (no new dependency),
  mirroring `interproc`'s summary-fixpoint. (Recorded in `cia/security/taint_js.py`'s module docstring.)
- ☑ Sink families supported first: command exec (`child_process`-bound names only), SQL (`.query`/`.execute`/
  `.raw`/…), SSRF (`fetch`/`axios`/`got`/`.get`/…) and `eval`/`new Function`.
- ☑ Added cross-function JS + TS corpus cases (vuln + safe look-alikes); benchmark is now 218 cases / 81 files.
- ☑ **Landed cross-function (same-file) dataflow for JS/TS** (`cia.security.taint_js`, wired into `scan_text`);
  benchmark held at precision 100% / recall 100% with the new cases, and 16 unit tests cover it.

**Java data-flow — landed (same-file):** `cia.security.taint_java` brings the same cross-function taint to
Java (sources: `request.get*` + Spring `@RequestParam`/`@PathVariable`/…; sinks: JDBC, `Runtime.exec`/
`ProcessBuilder`, file/path, `new URL`/`RestTemplate`, `ScriptEngine.eval`, response-writer XSS). Measured on
the **external OWASP Benchmark**, this took overall recall **2.3% → 14.8%** (the four injection categories 0% →
~20–26%) at steady precision — see [OWASP_BENCHMARK.md](OWASP_BENCHMARK.md). Shared leaf helpers were factored
into `cia.security.taint_common`.

**Cross-file (project-level) Java taint — landed:** `cia.security.taint_project` follows tainted input across
files (entry point in one file → helper in another → sink), wired as its own project-level phase
(`_regex_project_taint` in `cia.security.phase`), mirroring Python's `interproc`. The same change taught the
scanner **multi-line statements** (`taint_common.split_logical_stmts`), so a sink call that wraps across lines
(`conn.prepareStatement(\n sql, …)`) is no longer missed. Measured on the **external OWASP Benchmark** this took
overall recall **14.8% → 19.1%** at ~59% precision — the honest finding being that the gain came from the
multi-line fix (the Benchmark's real sinks are in-file multi-line), *not* from cross-file, which nonetheless
catches genuine cross-file flows our corpus exercises. See [OWASP_BENCHMARK.md](OWASP_BENCHMARK.md).

**Cross-file (project-level) JS/TS taint — landed:** `analyze_js_project` extends the same `taint_project`
engine to JavaScript **and TypeScript analysed together** (a value can cross a `.js` ↔ `.ts` boundary). The one
language-specific wrinkle: a JS command sink (`exec`/`execSync`) counts only when the *owning* file binds that
name from `child_process`, so the engine's `sinks_on` is a closure over a per-file `child_process` name map
keyed by the callee's path (Java sinks are self-describing, so they needed none). Wired into the same
`_regex_project_taint` phase; findings (`CIA-TAINT-JS-XF-*`, scanner `cia-taint`) flow to the DB, dashboard and
SARIF like every other finding — covered by an end-to-end pipeline test.

**Category-specific sanitiser modelling — landed:** output encoders are now modelled per sink family, not
globally. HTML/output encoders (`encodeForHTML`, `HtmlUtils.htmlEscape`, `StringEscapeUtils.escapeHtml4`, …)
neutralise the **XSS** sink only — never SQL/command/path, where they offer no protection and where blanking
them would turn vulnerable cases into false negatives. On the external OWASP Benchmark this raised XSS precision
61.3% → 65.7% and overall precision 58.7% → 59.6% (FPR 14.3% → 13.8%) with **recall unchanged**. We deliberately
do *not* suppress OWASP's opaque-predicate dead-branch false positives (`if (cond) bar="const"; else bar=param;`)
— the taint genuinely can reach the sink there, so suppressing it would game the benchmark and cause real-world
false negatives. See [OWASP_BENCHMARK.md](OWASP_BENCHMARK.md).

**Wider validator modelling — landed (coercion + allow-list strip):** the taint engines now treat genuinely
*transforming* validators as sanitisers: numeric coercion (`Integer.parseUnsignedInt`, `NumberUtils.toInt`,
Guava `Ints.tryParse`, …), enum coercion (`<Enum>.valueOf(x)`, excluding `String.valueOf`), and allow-list
**strips** (`x.replaceAll("[^…]","")` / `x.replace(/[^…]/g,"")`, negated class → empty). A bare `.matches()`
*guard* is deliberately **not** modelled (it only tests, and gating is flow-sensitive), and neither is the OWASP
opaque-predicate pattern. These do not appear in the OWASP Benchmark (measured: no change there); the value is
fewer taint false positives on real code. Covered by unit tests incl. deny-list / `String.valueOf` must-still-flag
guards.

**Next in Horizon 1:**
- ☑ Weak-random (CWE-338) and weak-hash (CWE-328) **detectors for Java** — landed. `java.util.Random`/
  `Math.random` (excluding `SecureRandom`) and broken literal hash algorithms (`MessageDigest.getInstance("MD5"/
  "SHA-1"/…)`, `DigestUtils`, Guava `Hashing`). On OWASP: weakrand 0→**100%**, hash 0→**69%** (both 100%
  precision), lifting overall recall 19.1→**40.8%**, precision 59.6→**75.9%**, Benchmark score 5.3→**27.0%**.
- ☑ Confidence tiers surfaced in the UI (dataflow-backed vs pattern-only) — landed. Each security finding now
  carries an `analysis_basis` (`dataflow` / `pattern` / null), derived from its scanner, rule id and data-flow
  metadata, shown as a badge in the dashboard findings table and included in the CSV export.
- ☐ Ternary/comparison allow-list narrowing (a known same-file false-positive source to reduce).

---

## Horizon 2 — Credible measurement & adoption (≈6–10 weeks)

| # | Item | Why | Effort |
|---|------|-----|--------|
| 2.1 | ☑ Run CIA against a **public, independent benchmark** and publish the number — even if it's lower | Biggest trust upgrade for sales; an external, defensible figure | Medium |
| 2.2 | ☑ Ship a **GitHub Action template** (SARIF + baseline + `--fail-on`) so a customer adopts in ~10 minutes | Adoption lever — SARIF is done, this is the wrapper | Small |

**2.1 done:** CIA is now scored against the **OWASP Benchmark v1.2** (2 740 external Java cases) via
`scripts/owasp_benchmark.py`; result published in [OWASP_BENCHMARK.md](OWASP_BENCHMARK.md). The honest number is
**low (recall 2.3%)** — and diagnostic: the OWASP Benchmark is a *data-flow* benchmark and CIA has no **Java**
data-flow yet, so this is the measurable case for prioritising Java in Horizon 1.1. Re-run it as Java data-flow
lands to show the delta. (After Horizon 1 that delta is in: recall **2.3% → 40.8%**, Benchmark score
**0.3% → 27.0%** — see [OWASP_BENCHMARK.md](OWASP_BENCHMARK.md).)

**2.2 done:** a copy-paste [GitHub Actions starter workflow](../examples/github/cia-code-scan.yml) runs CIA over a
checkout, uploads findings to GitHub code scanning as SARIF, and fails the build at a chosen severity
(`cia findings --fail-on`); it supports new-findings-only gating via a baseline and `.ciaignore` suppression.
`cia findings` gained `--output` so the SARIF file is written cleanly in CI. Adoption guide:
[GITHUB_ACTION.md](GITHUB_ACTION.md). SARIF, baseline and the severity gate already existed — this is the wrapper
and the docs.

---

## Horizon 3 — Product / GTM (in parallel)

- ◐ **Pricing & packaging**: a clear tier story — free local CLI / paid dashboard + reports + D365 / consultancy.
  Turn the one-pager's placeholder contact into a real funnel (the "send one project, get a sample report" offer).
  The tier story and funnel are drafted in [PRICING.md](PRICING.md) (a GTM working doc; prices are owner-set
  placeholders). Still open: setting real prices and wiring the one-pager contact to the offer — a
  business/content step, not code.
- ◐ **Lead with D365**: it has no direct equivalent today — an under-served gap, not a tool CIA claims to beat.
  Consider making the D365 module the place to enter accounts. Positioning drafted in
  [D365_POSITIONING.md](D365_POSITIONING.md) (the pitch, why it's distinctive, the sell motion as a complement,
  and the honest limits). Still open: building the actual sales collateral / deck and running the motion — a
  business step, not code.
- ◐ **Demo & sales collateral**: a client-facing one-pager now exists as standalone EN + AR deliverables
  ([ONE_PAGER.en.md](ONE_PAGER.en.md), [ONE_PAGER.ar.md](ONE_PAGER.ar.md)), alongside a ~10-minute explainer video
  (slides + real dashboard screens with captions and a calm music bed), a fully-diacritised Egyptian-Arabic
  voice-over script, and a synced SRT. Still open: recording the Egyptian voice-over (needs an external TTS — not
  available in the local/offline environment) and turning the assets into a repeatable trial funnel.
- ◐ **Reduce external-tool dependency anxiety**: degrade gracefully with a clear capability banner — **done**:
  `cia capabilities` and the end-of-`cia analyze` banner name every optional scanner, whether it is installed,
  and the exact coverage CIA falls back to without it (see [CAPABILITIES.md](CAPABILITIES.md)); the core scan
  always runs. Still open: auto-provisioning/bundling the tools (deliberately not done — CIA never downloads or
  installs anything).

---

## Horizon 4 — Hardening / scale (later)

- ☐ **Incremental analysis** (only changed files) for fast re-runs — pairs naturally with the triage baseline.
- ☐ Generalise **customer rule-authoring** beyond D365 (`d365.custom_rules_file` → all rule types).
- ☐ Optional team/SaaS mode **without** breaking local-first (keep it strictly opt-in).

---

## ❌ Explicitly not next

- More languages or more pattern rules (diminishing returns).
- Any claim of being a "full security audit" or penetration test — CIA stays an honest static layer.
- Moving the core off local-first (it's the main differentiator under NDA / banking / government).

---

## Guardrails (don't regress these while executing)

- **Honesty**: never inflate a number; every accuracy claim stays measured and reproducible; keep the
  out-of-scope list truthful (memory safety, concurrency, insecure design).
- **Safety**: never execute analysed code; always mask secret values; never upload source externally.
- **Quality bar**: keep the test suite green and `ruff --select F,E9` clean on every change; grow the benchmark
  alongside every new detector.
