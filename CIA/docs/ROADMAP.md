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
- ☐ Spike: can the current Python taint model (`cia/security/taint.py`) generalise to a language-agnostic
  source→sink graph, or do we need a per-language adapter? Write a one-page design note.
- ☐ Pick the 3 highest-value JS/TS sink families to support first (command exec, SQL, SSRF) — reuse the
  existing rule metadata for sinks.
- ☐ Add 10–15 *cross-function* JS/TS corpus cases (vuln + safe look-alikes) so the work is measured from day one.
- ☐ Land cross-function (same-file) dataflow for JS/TS behind the benchmark; report the precision/recall delta.

---

## Horizon 2 — Credible measurement & adoption (≈6–10 weeks)

| # | Item | Why | Effort |
|---|------|-----|--------|
| 2.1 | Run CIA against a **public, independent benchmark** (OWASP Benchmark, or a sample of real OSS CVEs) and publish the number — even if it's lower | Biggest trust upgrade for sales; an external, defensible figure | Medium |
| 2.2 | Ship a **GitHub Action template** (SARIF + baseline + `--fail-on`) so a customer adopts in ~10 minutes | Adoption lever — SARIF is done, this is the wrapper | Small |

---

## Horizon 3 — Product / GTM (in parallel)

- ☐ **Pricing & packaging**: a clear tier story — free local CLI / paid dashboard + reports + D365 / consultancy.
  Turn the one-pager's placeholder contact into a real funnel (the "send one project, get a sample report" offer).
- ☐ **Lean into D365 as the moat**: it has no real competitor. Consider making the D365 module the spearhead
  vertical for entering accounts.
- ☐ **Reduce external-tool dependency anxiety**: auto-provision or bundle semgrep/osv/checkov, or degrade
  gracefully with a clear capability banner (partly there already).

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
