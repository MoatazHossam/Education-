# Security analysis roadmap

How to make CIA's security assessment **as strong and credible as realistically possible** — and what it
must never claim. This is a planning document, not a statement of current behaviour; for what CIA does
*today* see [SECURITY.md](SECURITY.md), [ANALYSIS_METHODOLOGY.md](ANALYSIS_METHODOLOGY.md) and
[LIMITATIONS.md](LIMITATIONS.md).

## Hard non-goals (never claim these)

- **"Finds all vulnerabilities."** Impossible for any tool. Deciding all security-relevant properties of a
  program is undecidable; every static analyser trades false positives against false negatives. Zero-days,
  business-logic flaws, runtime/configuration/deployment issues, supply-chain and human factors are missed by
  every tool and combination of tools.
- **"Complete / full security audit."** A formal audit also needs DAST, up-to-date SCA and human penetration
  testing. CIA is one (static, local, safe) layer of that, never the whole of it.
- **Executing the analysed code** to observe runtime behaviour or exploitability. CIA never runs archive code;
  that is a core safety guarantee, not a limitation to remove (see "Separate track" below).

The honest framing CIA can stand behind is **scope-bounded completeness**: "complete coverage of *this* rule
set / *these* languages / *these* check types", plus the standing statements **"absence of findings does not
mean the code is secure"** and **"for a formal audit, combine with DAST, SCA and human review."**

## Where CIA is today (baseline)

- Pattern-based detectors (`cia/security/rules.py`): SQLi, command injection, weak crypto, TLS, debug, Docker/
  Compose, etc. Comment/string-aware **patterns**, not data-flow — findings say "user input *may* reach a sink".
- Committed-material detectors (`cia/security/phase.py`): private keys, key stores, `.env`, Terraform state, …
- Curated advisory list (`cia/security/advisories.py`): a small, dated reference — **not** a vulnerability
  database.
- APK static checks (`cia/android/`): manifest, permissions, exported components, signature, cleartext.
- Optional external tools (`cia/security/external.py`): Gitleaks, Semgrep (local rules), Trivy, **OSV-Scanner**,
  Syft — run live when installed; verified end to end 2026-12-17 for Gitleaks/Semgrep/Syft and 2026-12-18 for
  OSV-Scanner against its live OSV database.
- **Live-database SCA is in place (P1-1 done):** when Trivy or OSV-Scanner runs, dependencies are checked against a
  real, dated vulnerability database and the curated list below drops to an offline fallback (duplicates removed).
- Secret detection is pattern/entropy based. No data-flow/taint.

## Prioritized roadmap

Effort: **S** ≈ days · **M** ≈ 1–2 weeks · **L** ≈ a month+. Each item names the honest claim it strengthens.

| # | Item | Impact | Effort | Risk |
|---|---|---|---|---|
| P1-1 | Real SCA with a live vulnerability DB (Trivy/Grype/OSV) — **done** (Trivy + OSV-Scanner) | High | M | Low |
| P1-2 | Expanded, curated Semgrep rule packs per language — **done** (27 rules, 7 languages) | High | M | Low |
| P1-3 | Verified secret detection (validate, not just match) — **done** (offline shape/checksum) | High | M | Med |
| P2-1 | Intraprocedural data-flow / taint for injection sinks — **done** (Python) | High | L | Med |
| P2-2 | IaC / container misconfiguration scanning (Trivy/Checkov) — **done** (Checkov + Trivy misconfig) | Med | S–M | Low |
| P2-3 | Severity/confidence calibration + de-duplication across tools — **done** | Med | M | Low |
| P3-1 | Reachability / dependency-usage filtering for SCA — **done** (Python/npm) | Med | L | Med |
| P3-2 | Interprocedural / cross-file taint — **done** (Python) | High | L+ | High |

### P1 — highest value, low risk

**P1-1 Real SCA with a live vulnerability database. — Done.** Trivy and **OSV-Scanner** both run as live-database
SCA: they check dependencies against a real, dated advisory database. OSV-Scanner runs in offline-database mode
(`--offline-vulnerabilities`), refreshing the cached OSV database from OSV.dev only when `tools.allow_network` is
true (`--download-offline-databases`); the cache timestamp per ecosystem is recorded. When either scanner runs,
the small curated advisory list becomes an offline fallback and curated matches a live scanner already reported
are removed (de-duplicated by package + advisory id). *Unlocked:* "dependency vulnerabilities checked against a
dated CVE/advisory database" instead of "a small curated reference." *Next (future):* Grype as a third engine.
(SCA-reachability filtering is now done - see P3-1.)

**P1-2 Expanded Semgrep rule packs. — Done.** `config/semgrep/cia-rules.yml` grew to 27 curated rules across
Python, JavaScript/TypeScript, Java, C#, PHP and Go: weak cryptography (CWE-327), disabled TLS verification
(CWE-295), command/code injection (CWE-78/CWE-95), unsafe deserialization (CWE-502), reflected-markup/XSS
(CWE-79), disabled JWT verification (CWE-347), debug-mode exposure (CWE-489) and insecure temp files (CWE-377).
Each rule carries a named CWE, severity, confidence and remediation, and uses `pattern-not` guards to keep false
positives down (e.g. literal commands and `usedforsecurity=False` are not flagged). The rules still run **locally
only** (`--metrics=off`, no registry, no network). A structural test guards the metadata CIA depends on, and
where semgrep is installed a scan test proves the rules parse and fire without false positives on safe code.
*Unlocked:* broader, named CWE coverage with precise `path:line` evidence. *Next (future):* more languages and
curated community packs run locally. All P1 items are now complete.

**P1-3 Verified secret detection. — Done (offline).** Beyond pattern/entropy, CIA now *verifies* a candidate
secret's shape **entirely offline — never by calling the provider** (`verify_secret_shape` in
`cia/security/secrets.py`): the GitHub classic-token CRC32 checksum, JWT structure (header/payload decode to JSON
with an `alg`) and the SendGrid key structure. A positive result upgrades the finding to `confirmed` verification
with high confidence; a *deterministic structural* failure (e.g. a value that matches the JWT pattern but does not
decode) downgrades it to `heuristic`/low and says so, cutting false positives. A **checksum** check only ever
*raises* confidence (a chance collision is negligible) and never downgrades on mismatch, because the issuer's exact
algorithm may differ. *Unlocked:* a clear "confirmed format" vs "heuristic" split. The raw secret value is never
logged, stored or transmitted (masked everywhere). *Next (future):* structure checks for more token types, still
offline. *Verifying a secret is still live* (that it currently works) remains out of scope — it would require
contacting the provider, which CIA does not do.

### P2 — deeper analysis

**P2-1 Intraprocedural data-flow / taint. — Done (Python).** `cia/security/taint.py` reads each Python file's
AST and, within a single function (or the module top level), tracks values that come from request input
(`request.*` / `input()`) through assignments, f-strings, `%`/`+`/`.format()`/`.join()` and flags when such a
value reaches an injection sink: SQL `execute`/`executemany`/`executescript`/`raw` (CWE-89), `os.system` /
`os.popen` / `subprocess(..., shell=True)` / `subprocess.getoutput` (CWE-78), or `eval` / `exec` / `compile`
(CWE-95). This cuts false positives - a parameterised `cur.execute("… %s", (user,))`, an `int()`-coerced or
`shlex.quote()`-escaped value, and reassignment to a constant are **not** flagged - and false negatives - a query
built over several statements **is**. Findings carry "intraprocedural data-flow evidence" and medium confidence.
*Unlocked:* data-flow-backed injection findings. *Limits (honest):* it is intraprocedural (does not follow values
across calls - that is P3-2), sources are `request`/`input()` (a value passed into a route handler as a parameter
is not treated as tainted), and it does not prove exploitability. Other languages still rely on the pattern rules
and Semgrep; porting taint to them is future work. This completes the P2 tier.

**P2-2 IaC / container misconfiguration. — Done.** **Checkov** is wired as an IaC scanner
(`parse_checkov` / `_run_checkov` in `cia/security/external.py`) for Dockerfiles, Compose, Kubernetes,
Terraform, CloudFormation and more; each failed check becomes a `misconfiguration` finding with the check id and
remediation guideline. It runs offline (`--skip-download`; bundled policies only). Trivy's `misconfig` scanner was
already parsed by `parse_trivy`, so both engines feed the same category. New setting `tools.checkov` (default on).
*Unlocked:* a named misconfiguration finding class with remediation, for the analysed project's own IaC.

**P2-3 Calibration & de-duplication. — Done.** When CIA's own static rules and external tools (Semgrep, Trivy,
gitleaks, …) report the same issue at the same `path:line:CWE`, CIA now merges them into one finding
(`plan_calibration` / `_calibrate_findings` in `cia/security/phase.py`): it keeps a single survivor — preferring
the finding from the static `cia` scan, which the security phase does not re-create, so the merge stays idempotent
— sets its severity to the group's maximum, raises its confidence to high (corroboration by ≥2 distinct scanners),
and records `corroborated_by` and `merged_count` in the finding's metadata. Only the re-creatable duplicate rows are
removed. Dependency findings are de-duplicated separately (the curated list is a fallback once a live scanner runs,
P1-1). *Unlocked:* cleaner, less noisy reports where tool agreement raises confidence instead of inflating counts.
With P2-1 done as well, the whole P2 tier is complete; the advanced P3 items (reachability filtering for SCA,
interprocedural/cross-file taint) are now done too.

### P3 — advanced (diminishing returns, higher risk)

**P3-1 Reachability filtering for SCA. — Done (Python/npm).** `_reachability_filter` in `cia/security/phase.py`
compares each dependency-vulnerability finding's package against the modules the declaring project actually
imports (`ImportRecord`). For a **direct** pypi/npm dependency that the project records imports but never imports
(package→module mapping, including aliases such as `PyYAML`→`yaml`, `beautifulsoup4`→`bs4`), the finding's
confidence is lowered one notch and it is tagged `reachability: declared_not_imported` with a note. It **only ever
down-ranks, never drops and never changes severity**, is skipped when the project records no imports or for
ecosystems where the package→module mapping is unreliable (maven, go, nuget, …), and applies only to direct deps
(a transitive dependency is used via its parent). *Unlocked:* real exposure is prioritised over declared-but-unused
packages. *Risk handled:* dynamic imports mean "unused" is uncertain, so the finding stays, just at lower
confidence, with a clear note to verify.

**P3-2 Interprocedural / cross-file taint. — Done (Python).** `cia/security/interproc.py` follows request
input *across function calls and across files* within one project, in two read-only AST passes (nothing is
executed). Pass 1 computes conservative per-function summaries in a fixpoint: whether a function can *return*
request-derived input, which parameters propagate to its return value, and which parameters *reach an injection
sink* inside it (directly or transitively through calls). Pass 2 seeds taint from `request.*`/`input()` and
reports two cross-function shapes the per-function pass (P2-1) cannot see: a value **returned** by a (possibly
distant) function that reaches a sink in the caller, and request input **passed into** a function that reaches a
sink with that argument. Findings carry rule ids `CIA-TAINT-IP-{SQLI,CMDI,CODE}` (CWE-89/78/95), name both ends
of the flow with `file:line`, and run under the `cia-taint` scanner (so re-runs are idempotent and cross-tool
calibration can merge them with a corroborating finding at the same place). *Honest limits (by design):* call
resolution is **name-based** — a call resolves to a same-file definition or to the *only* project-wide definition
of that name; genuinely ambiguous names are left unresolved (fewer false positives, some false negatives), and
dynamic dispatch / monkey-patching / `getattr` are not followed. Confidence is **medium** when both ends resolve
within one file and **low** when the flow crosses files (cross-file name resolution is less certain); a finding is
a high-signal *candidate*, not a proof of exploitability. Sources are the same `request`/`input()` heuristic as
P2-1. Other languages still rely on the pattern rules and Semgrep. It can be turned off with
`analysis.interprocedural_taint=false`. This completes every planned roadmap item (P1–P3).

## Measurement — make every accuracy claim defensible

A new **benchmark** (`cia benchmark`, see [BENCHMARK.md](BENCHMARK.md)) measures detection precision/recall on a
labelled corpus so CIA never quotes an accuracy number it can't back up. Its first run already paid for itself:
it surfaced a concrete gap — **Python SQL-injection pattern rules missed queries whose SQL string contains a
quote** (the regexes stopped at the first quote) — which was then **fixed** (match a full string literal first),
taking `sql_injection` recall from 25% to 100% on the seed corpus with precision unchanged. Growing the corpus to
more languages then surfaced a second, smaller gap — the **C# SQL-injection rule matched `new SqlCommand(...)` but
not a namespace-qualified `new System.Data.SqlClient.SqlCommand(...)`** — now **fixed** (an optional `<namespace>.`
is allowed before the command type). The corpus currently scores precision 100% / recall 100%. Re-run the
benchmark after any detector change to track precision/recall over time, and grow the corpus as coverage expands
(a high score on a small corpus is a floor, not a ceiling).

Alongside it, a **coverage matrix** (`cia coverage`, see [COVERAGE.md](COVERAGE.md)) answers the complementary
question — *which* weakness classes CIA has a detector for — by mapping the live rule catalogue to the **CWE Top
25 (2023)** and **OWASP Top 10 (2021)**. The two are deliberately separate: the matrix is a catalogue map
("a check exists and is mapped here"), the benchmark is the quality score ("how well it detects"). The matrix is
introspected from the code, so it never over-claims, and it names what is out of scope on purpose — memory
safety, concurrency, insecure design, unrestricted upload. It also makes the roadmap's next targets legible.

**SSRF (`CWE-918` / OWASP A10)** was the biggest *in-scope* gap the matrix surfaced, and it is now **closed**:
the Python taint engine flags request input reaching an HTTP client sink (`requests`/`httpx`/`urllib`,
intra- and interprocedural), and pattern rules across Python, JavaScript, PHP, Java and C# flag request-URLs
built from request input or concatenation/interpolation (a bare constant URL is left to the taint engine to
keep precision high). The benchmark corpus gained SSRF cases in five languages (precision 100% / recall 100%).
That lifts the Top 25 to 10 covered and OWASP to 9 covered (only A04 Insecure Design is now out of scope).

The **authentication / authorization** rows were then broadened from partial to covered with precise pattern
rules: improper authentication (`CWE-287` — empty DRF `authentication_classes`, a credential compared against a
hard-coded literal), missing authentication for a critical function (`CWE-306` — Spring management/actuator
exposed or unsecured), missing authorization (`CWE-862` — DRF `AllowAny`/empty permissions, a whole-application
`/**` `permitAll()`), and incorrect authorization (`CWE-863` — an always-true `@PreAuthorize`). Each flags an
explicit insecure configuration, not the mere absence of a check, so precision stays high (benchmark: the
`weak_authentication` and `weak_authorization` categories score 100% / 100% with safe look-alikes — env-var
comparisons, `IsAuthenticated`, `/public/**`, `hasRole(...)` — not flagged). That brings the Top 25 to **14
covered, 3 partial, 8 out of scope**.

The **privilege/permission** rows followed the same recipe: improper privilege management (`CWE-269` — a
role/privilege attribute assigned from request input, or a Django model mass-assigned from `**request.*`) and
incorrect default permissions (`CWE-276` — world-writable `chmod`/`umask(0)`, a wildcard Spring/`Everyone`
full-control ACL, Java `setWritable(true, false)`/world Posix perms) now have dedicated rules, benchmarked in
Python, Shell, Java and C# at 100% / 100% with least-privilege look-alikes (`0o640`, `chmod 750`,
`setWritable(true, true)`, a named-user ACL) not flagged. That brings the Top 25 to **16 covered, 1 partial, 8
out of scope**. The single remaining partial is improper input validation (`CWE-20`) — a broad parent class
where CIA detects concrete instances (SQLi, path traversal, XXE, SSRF) rather than the whole class, which is
the honest ceiling for a pattern/taint tool. The 8 out-of-scope rows are memory-safety and concurrency
weaknesses, outside a static non-C analyzer by design.

## Separate track — not part of CIA's static core

- **DAST / runtime analysis** (observing runtime behaviour, performance, exploitability) requires *executing*
  the target, which CIA never does. If needed, run it as a **separate, manual activity** in an isolated,
  disposable sandbox under direct human control — never as a CIA pipeline phase. See the stance in the project
  README/LIMITATIONS.
- **Human penetration testing & business-logic review.** No tool substitutes for this; it stays a human step.

## Cross-cutting rules for every item

- Keep the safety guarantees: never execute archive code; never transmit secrets or source externally; mask
  sensitive values in every output.
- Every new finding type carries `path:line` evidence, a basis label, a severity and a confidence.
- Keep coverage honest: report what was and was not scanned; absence of findings is never "secure."
- Everything new is covered by the CIA CI suite (`.github/workflows/cia-ci.yml`) before it ships.
