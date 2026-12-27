# External measurement — X++ security detectors on real-world code

`docs/BENCHMARK.md` reports 100% precision/recall on a *labelled synthetic corpus* and is explicit that
this means "100% on these labelled cases, not 100% on real code." This document is the honest
counterpart: CIA's X++ security aggregate (`cia.d365.rules.find_xpp_security`, the same entry point the
benchmark and the D365 phase use) run over **real, third-party open-source X++**, with every hit
manually triaged by reading the flagged code.

It is **not** an audit of these projects, and it does **not** produce a precision/recall pair: on real
code there is no ground-truth label set, so **recall is not measurable here** and every hit is a
*candidate to review*, never proof of a vulnerability. Reproduce it with
`scripts/measure_external_xpp.py` (that script's header lists the exact clone commands).

## Corpus

Eight public repositories, selected because their `.xpp` files are genuine Dynamics 365 F&O / AX X++
(content-verified — not the unrelated C/C++ sources that also use the `.xpp` extension, which were
excluded). Cloned shallow; scanned read-only; never executed. Measured 2026-12-27.

| Repository | `.xpp` files | Character |
|---|---:|---|
| mazzy-ax/SysEnumerators | 443 | enumerator library + unit tests |
| mazzy-ax/SysUtil | 67 | CLR/utility library |
| TrudAX/TRUDScripts | 46 | AX2012 developer tools |
| hugginssd/D365FO-Customizations | 33 | D365FO customisations |
| gladir/DEV-COOLS | 20 | X++ tutorial samples |
| mazzy-ax/SysString | 12 | string library |
| mazzy-ax/SysEventLog | 6 | event-log helper |
| ffilardi/FinOps-Tools | 1 | FinOps tool |
| **Total** | **628** | **~95.9 KLOC** |

**Known corpus bias:** this set is dominated by utility/library and unit-test code (SysEnumerators
alone is 443 small test/wrapper files). Form handlers, data entities and service entry points — where
injection sinks and untrusted input actually concentrate — are under-represented. A low count in the
injection families below reflects *what this corpus contains*, not that production D365 apps are free of
those issues.

## Raw result

- **628 files scanned, ~95.9 KLOC, 0 parse errors / 0 crashes.** The engine handled every real file
  without failure — a robustness signal in itself.
- **49 hits total — 0.51 per KLOC.**

| Rule | CWE | Hits |
|---|---|---:|
| XPP-SEC-PRIVASSERT | CWE-250 (unnecessary privilege) | 46 |
| XPP-SEC-DIRECTSQL | CWE-285 (AOS security bypass) | 1 |
| XPP-SEC-LOGINJECT | CWE-117 (log injection) | 1 |
| XPP-SEC-XCOMPANY | CWE-284 (cross-company) | 1 |

No hits from the other ~20 X++ rules on this corpus.

## Triage (every hit read in context)

**Pattern-faithfulness: 49 / 49.** Reading the flagged line and its surroundings for all 49 hits, every
one is a genuine instance of the construct its rule claims to detect — no match landed in a comment, a
string literal, or unrelated code. On ~96 KLOC of real X++ the comment/string-aware matching produced
**zero false pattern matches**. That is the single strongest result here.

**Actionability is mixed and dominated by one idiom.** Faithful detection is not the same as "worth
acting on," and the volume makes that clear:

- **PRIVASSERT — 46 hits, but ~44 are the `InteropPermission(InteropKind::ClrInterop).assert()`
  idiom.** Asserting ClrInterop is the *standard, required* way to call .NET interop from X++; it is a
  real privilege elevation (so the detector is right to see it) but almost always benign. These are
  correct-but-noisy — exactly the "candidate, not proof" that CIA's own docs assign to this heuristic.
- The **genuinely review-worthy** PRIVASSERT hits are the few non-idiomatic ones: a
  `RunAsPermission(_user).assert()` (runs code as an arbitrary user) and a
  `SqlStatementExecutePermission(_statement).assert()` (asserts execute rights for a statement variable).
- **DIRECTSQL (1):** `new Connection(); … connection.createStatement()` in a dev tool — a textbook
  direct ADO connection that bypasses the AOS security layer. A correct, review-worthy candidate.
- **LOGINJECT (1):** a form field's `valueStr()` flowing through `strFmt` into `info()` unneutralised —
  a faithful data-flow candidate (low severity, but exactly what the rule models).
- **XCOMPANY (1):** a `while select crossCompany …` — a genuine cross-company read that the rule flags
  as a data-isolation concern.

## Honest conclusions

1. **The engine does not misfire on real code.** Zero false pattern matches and zero crashes across
   ~96 KLOC is the headline: the string/comment-aware matching generalises off the synthetic corpus.
2. **The benchmark's 100% does not transfer to "100% useful findings."** On real code the output is
   dominated by PRIVASSERT's idiomatic ClrInterop asserts — high recall of the *construct*, low density
   of *actionable* issues. This is consistent with, not a contradiction of, CIA's documentation, which
   classifies PRIVASSERT as a `static_risk_indicator` candidate.
3. **Recall is unknown.** With no labelled ground truth we cannot say what CIA missed; the corpus bias
   (library/test-heavy) means the injection families were barely exercised.

## A candidate future refinement (not done here)

The ClrInterop-assert volume is the obvious noise source. A future slice *could* contextualise or
down-rank the ubiquitous `InteropPermission(ClrInterop).assert()` while keeping the security-relevant
`RunAsPermission` / `SqlStatementExecutePermission` asserts prominent. This is recorded as an
observation only — nothing was tuned for this measurement, and any such change would have to be
justified on its own merits (and must not hide the asserts that matter), per CIA's "never tune just to
make the score look better" rule.
