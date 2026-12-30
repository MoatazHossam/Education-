# CIA — Codebase Intelligence Auditor
### One-pager

**CIA is a local-first platform that audits an entire portfolio of codebases in one pass and produces evidence-based reports — on code, security, quality, architecture and dependencies — without a single line of source ever leaving the machine.**

> Every finding carries `path:line`. CIA is a first-pass layer that works **alongside** your existing tools — it complements, and never replaces, a dedicated SAST/DAST product, a penetration test, human review, or the Microsoft X++ compiler.

## The problem it solves

- **Inherited / client code** — understand an unfamiliar project fast: where to start, the architecture, the database.
- **Due diligence / M&A** — a quick, documented assessment of code quality and security before you buy, inherit or hand over.
- **Confidentiality (NDA)** — client source is sensitive and can't go to a cloud service; most cloud SAST/SCA tools upload it.
- **Portfolio scale** — dozens or hundreds of projects audited in one pass, not one repo at a time.
- **Client-ready reports** — professional deliverables that justify a refactor / security / tech-debt budget.

## Who it's for

Dev shops & agencies · ERP / Microsoft D365 F&O consultants · due-diligence, M&A & tech audits · Arabic-market & public-sector contractors · security-conscious teams under NDA.

## What it does

- 🔒 **Local-first** — runs entirely on your machine (binds `127.0.0.1`); no source ever leaves it, and it never executes the code it analyses. Built for NDAs.
- 📦 **Portfolio-scale** — audit many projects from one ZIP in a single pass, with automatic project discovery.
- 🧾 **Evidence-based** — every finding has `path:line`; honest coverage that never overclaims.
- 🛡️ **Static security layer** — live known-vulnerability SCA (OSV/Trivy), leaked secrets (with offline shape verification), IaC misconfig (Checkov), Semgrep rules, and data-flow (taint) tracking. A first-pass static layer, not a substitute for a pentest.
- 🗺️ **Architecture + ERD + DFD diagrams** (draw.io → Visio) for fast onboarding.
- 🕸️ **Interactive Code Map (any language)** — a file import/impact graph, change **hotspots** (fan-in), **blast radius** ("if I change this, what do I retest?") and a function/class drill-down. Static imports, not a runtime call graph.
- ♻️ **Cross-project intelligence** — duplication and reuse opportunities across the portfolio.
- 🧩 **Dynamics 365 F&O module** — deep model analysis, a business-process map (incl. public sector), diagnostics, and X++ security across 27 families (injection: SQL / query-range / code / command / path / SSRF / LDAP / XSS / XPath / open-redirect / e-mail-header / log; plus XXE, insecure deserialization, weak cryptography, hard-coded credentials & keys, weak PRNG, sensitive data in logs, dangerous privilege assertion, exception exposure, missing entry-point authorization, insecure temp file, direct SQL bypassing AOS security, cross-company isolation), distinguishing **data-flow** from **pattern**. Mainstream SAST tools don't parse X++, so this fills a gap — and complements, never replaces, the Microsoft compiler and Best Practice checks.
- 🧮 **Portfolio risk index (0–100)** with a trend board across runs — a deterministic, explainable heuristic, never a prediction.
- 📱 **Android (APK) inspection** — manifest, permissions, exported components, signature, secrets — without decompiling.
- 🌐 **Professional reports** — PDF / DOCX / XLSX / HTML / JSON, including Arabic (RTL).

## Honesty, by design

CIA never claims a "full security audit" or to "find all vulnerabilities," and it is not a replacement for any existing tool. Reports state **"INCOMPLETE — FULL COVERAGE NOT ACHIEVED"** when conditions aren't met, and every statement is labelled (observed / static / hypothesis / recommendation). Every finding is a **candidate to review, never proof** — and absence of findings is not evidence of security.

## Typical use cases

- *"We inherited a client's code"* → architecture + ERD + inventory = understanding in hours, not weeks.
- *"Assess code before we buy a company / take over a project"* → an evidence-backed due-diligence report.
- *"The client is worried about security but won't let the code leave"* → a full local scan under NDA.
- *"40 projects and we don't know where the duplication is"* → cross-project intelligence.
- *"A complex D365 F&O project"* → the specialized D365 module.
- *"An Arabic report for a government body"* → an Arabic (RTL) PDF.

---

*Want a free sample report on one of your projects? Get in touch.*
