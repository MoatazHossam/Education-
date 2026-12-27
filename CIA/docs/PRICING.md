# Pricing & packaging (GTM working doc)

This is an **internal go-to-market planning doc**, not a published price list. It proposes how CIA could
be packaged and sold. Every monetary figure below is an *illustrative placeholder* — the owner sets the
real numbers after a few sales conversations. Nothing here changes how the product behaves.

> Honesty carries into sales too (it is the product's main differentiator): CIA is an **honest static
> layer**, not a penetration test or a "full security audit", and a clean run is never sold as proof of
> security. The out-of-scope list ([LIMITATIONS.md](LIMITATIONS.md)) stays truthful in every deck and call.

## Who it's for

- **Consultancies / system integrators** inheriting large, unfamiliar codebases (due diligence, takeovers,
  modernisation) — CIA inventories, maps and risk-rates a whole ZIP portfolio with evidence.
- **Dynamics 365 F&O shops** — the D365 module has no direct equivalent today; it's the natural place to lead
  (see "Leading with D365").
- **Security- and compliance-conscious teams** under NDA / banking / government who **cannot** send source to a
  cloud SaaS — CIA is local-first and sends nothing anywhere by default.

## The value story (what a buyer is actually paying for)

- **Local & private** — runs on their machine, binds to `127.0.0.1`, uploads no source. This is the reason a
  bank or government buyer can use it at all.
- **Evidence-based & honest** — every finding has `path:line` and a labelled basis; coverage is reported
  separately and says *INCOMPLETE* unless every condition is met. Measured externally: OWASP Benchmark score
  **27.0%** / recall **40.8%** ([OWASP_BENCHMARK.md](OWASP_BENCHMARK.md)) — a real number, not a slogan.
- **Portfolio-scale** — one ZIP of many projects, cross-project duplication/reuse, one risk view.
- **D365 F&O depth** — a specialised module that fills a gap few other tools cover (a complement to the
  Microsoft toolchain, not a replacement for it).

## Proposed tiers

| Tier | For | What's included | Illustrative price* |
|------|-----|-----------------|---------------------|
| **Free — Local CLI** | Individuals, evaluation, open source | `cia analyze` + `cia findings` (SARIF/JSON), data-flow + pattern scan, `.ciaignore` triage, baseline diff, GitHub Action template. Local only. | $0 |
| **Pro — Dashboard & reports** | Teams | Everything in Free + the web dashboard, PDF/DOCX/XLSX/HTML reports, run history & comparison, confidence tiers, coverage matrix. | per-seat or per-org / yr |
| **D365 add-on** | Dynamics 365 F&O shops | The D365 F&O module: business-process map, X++ specifics, custom rule packs. Priced on top of Pro. | add-on / yr |
| **Consultancy** | One-off engagements | A CIA-run audit delivered as a report + walkthrough, optionally with custom rules authored for the client. | day rate / fixed |

\* Placeholders. Set real figures from sales conversations; keep the Free tier genuinely useful so it drives
adoption (the CLI + GitHub Action are the top of the funnel).

### Why this split

- The **CLI stays free** because local-first adoption is the main lead source — a developer runs it,
  sees value, and brings in the paid dashboard/reports for their team. (Do not move the core off local-first;
  that is what lets it be used under NDA/banking/government — see ROADMAP "Explicitly not next".)
- **Dashboard + reports** are the natural paid line: the deliverable a manager or client actually reads.
- **D365** is a separate add-on because it targets a distinct, higher-value buyer in an under-served gap.

## The funnel: "send one project, get a sample report"

Replace the one-pager's placeholder contact with a single, low-friction offer:

1. **Offer** — "Send us one project (or run the free CLI yourself) and get a sample CIA report back."
2. **Deliver** — the evidence-based report (honestly labelled, coverage stated). This *is* the demo.
3. **Convert** — the sample shows the dashboard/reports value → Pro; if it's D365, the module sells itself.

Keep the offer honest: the sample report shows exactly what CIA does and does not cover, so the buyer trusts
the number. That honesty is the differentiator — lean on it, don't paper over it.

## Leading with D365

The D365 F&O module has no direct equivalent today, so it's the natural **place to lead**: open D365
accounts with it, land with the add-on, then expand to the rest of the portfolio with Pro. (Roadmap Horizon 3.)
Lead with it because it's under-served, not because CIA claims to beat anyone there.

## What not to do (guardrails)

- Never market CIA as a penetration test, a "full security audit", or proof of security.
- Never position CIA as beating or replacing another tool (SAST/DAST vendor, the Microsoft compiler, human
  review). It **complements** them — say so, and name what each does better.
- Never inflate the accuracy number; cite the measured OWASP/benchmark figures and the date.
- Never require sending source to a cloud service — local-first is the product.
