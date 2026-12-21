# CIA roadmap — next steps

A living plan for where CIA goes next. The guiding principle: the two levers that raise CIA's value most are
**detection depth** and **go-to-market** — *not* more pattern rules or more languages (those have diminishing
returns). Everything below is ordered by impact.

Status legend: ☐ not started · ◐ in progress · ☑ done. Keep this file updated as work lands.

---

## 🎯 If we do only one thing

**Interprocedural / cross-file dataflow for JS/TS**, plus **one independent external benchmark number**.

- The first turns CIA from pattern-matching into real *reachability* analysis — fewer false positives, and it
  catches real issues that patterns miss.
- The second converts "100% precision/recall on *our* corpus" into a figure that stands up in front of a
  customer. Today's benchmark proves the rules fire on their intended patterns; it is **not** a claim about
  real-world accuracy, and we should never let it be read that way.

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
- ◐ **Lean into D365 as the moat**: it has no real competitor. Consider making the D365 module the spearhead
  vertical for entering accounts. Positioning drafted in [D365_POSITIONING.md](D365_POSITIONING.md) (the pitch,
  why it's a moat, the sell motion, and the honest limits). Still open: building the actual sales collateral /
  deck and running the motion — a business step, not code.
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
