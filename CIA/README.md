# Codebase Intelligence Auditor (CIA)

Local-first platform that audits a large ZIP archive of software projects: it safely extracts the archive,
inventories every file, discovers the projects, analyses their code, architecture, dependencies, security and
quality, finds duplicates and reuse opportunities across the portfolio, analyses Microsoft Dynamics 365 Finance &
Operations repositories in depth, and produces evidence-based PDF, DOCX, XLSX, HTML and JSON reports.

- **Local and private**: runs on your Windows PC; binds to `127.0.0.1`; sends nothing anywhere by default.
- **Safe with untrusted archives**: Zip Slip, absolute paths, symlinks, zip bombs, excessive nesting/counts are blocked and every blocked entry is recorded with its reason. No code from the archive is ever executed.
- **Evidence-based**: every finding has `path:line`; statements are labelled *observed*, *static analysis*, *hypothesis*, *AI interpretation* or *recommendation*.
- **Honest coverage**: inventory coverage and content-analysis coverage are reported separately; reports say **INCOMPLETE - FULL COVERAGE NOT ACHIEVED** unless every condition is met.
- **Resumable**: interrupted runs continue where they stopped; unchanged files are not re-analysed (content-addressed cache).

## Where CIA fits (and where it doesn't)

CIA is meant to **complement** the tools you already use, not to compete with or replace them. It is a
local-first, first-pass layer that surfaces evidence-based *candidates* and gives you a client-ready picture of a
whole portfolio without any source leaving the machine. It is **not** a replacement for a dedicated SAST/DAST
product, a penetration test, human code review, or the Microsoft X++ compiler — where those do a job well, keep
using them. CIA tries to be useful in the gap they leave: running entirely offline under NDA, auditing many
projects in one pass, and reading X++ / Dynamics 365 F&O that mainstream SAST tools don't parse. Every finding is
a candidate to review, never proof, and absence of findings is not evidence of security. See
[LIMITATIONS](docs/LIMITATIONS.md) for the full, honest scope.

## Quick start (Windows)

1. Install Python 3.11+ from python.org (tick "Add python.exe to PATH").
2. Double-click **`install.bat`**.
3. Double-click **`run_cia.bat`** -> the dashboard opens at <http://127.0.0.1:8000>.
4. Choose your ZIP (Browse..., folder browser, path or drag-and-drop) and press **Start analysis**.
5. Reports appear in `reports\<RUN-ID>\`.

Command line:

```powershell
.\.venv\Scripts\cia.exe analyze "D:\Archives\software_portfolio.zip"
.\.venv\Scripts\cia.exe runs
.\.venv\Scripts\cia.exe resume RUN-20261202-101500-ab12cd
.\.venv\Scripts\cia.exe report RUN-20261202-101500-ab12cd
```

Stop with `stop_cia.bat`. Run the tests with `test_cia.bat`. Back up everything with `backup_cia.bat`; restore by
dragging a backup folder onto `restore_cia.bat`.

## What it produces

| Deliverable | File |
|---|---|
| Executive report | `CIA_Executive_Report_<RUN>.pdf` |
| Comprehensive technical report (per project + portfolio) | `CIA_Technical_Report_<RUN>.docx` |
| Findings and inventory workbook (13 sheets) | `CIA_Findings_Inventory_<RUN>.xlsx` |
| Interactive offline dashboard | `CIA_Dashboard_<RUN>.html` |
| Machine-readable export | `CIA_Export_<RUN>.json` |
| Architecture diagrams: portfolio map, per-project component maps, per-project ERD (tables + foreign keys) and level-1 DFD. Emitted as **draw.io** (open in diagrams.net) and as a native **Visio `.vsdx`** that opens directly in Visio as editable shapes | `CIA_Architecture_<RUN>.drawio`, `CIA_Architecture_<RUN>.vsdx` |
| Software bills of materials (CycloneDX) | `sbom\*.cdx.json` |
| Dynamics 365 F&O assessment (12 deliverables) | `CIA_D365_Assessment_<RUN>.docx`, `CIA_D365_Inventory_<RUN>.xlsx`, `CIA_D365_<RUN>.json` |
| Android packages (APK): manifest, permissions, exported components, native libraries, signature, secrets | "Android packages" section of the reports above, findings with scanner `cia-apk` |
| Claude Code review guide + AI packets | `CLAUDE_ANALYSIS_GUIDE.md` |

Samples generated from the synthetic sample archive are in [`samples/`](samples/).

## Documentation

| Document | Content |
|---|---|
| [INSTALLATION](docs/INSTALLATION.md) | requirements, install, start/stop, optional components |
| [USER_GUIDE](docs/USER_GUIDE.md) ([العربية](docs/USER_GUIDE.ar.md)) | selecting a ZIP, monitoring, resume, reports, AI option |
| [CONFIGURATION](docs/CONFIGURATION.md) | every setting, resource and safety limits |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | modules, pipeline, data model, design decisions |
| [ANALYSIS_METHODOLOGY](docs/ANALYSIS_METHODOLOGY.md) | coverage definitions, analysers, scoring, evidence rules |
| [D365_FO](docs/D365_FO.md) | Dynamics 365 Finance & Operations module |
| [SECURITY](docs/SECURITY.md) | threat model and defences |
| [SECURITY_ROADMAP](docs/SECURITY_ROADMAP.md) | prioritised plan to strengthen security coverage (and what it can never claim) |
| [ROADMAP](docs/ROADMAP.md) | next-steps plan: detection depth, external benchmark, GTM — ordered by impact |
| [PRICING](docs/PRICING.md) | GTM working doc: proposed tiers (free CLI / paid dashboard / D365 add-on / consultancy) and the sample-report funnel |
| [D365_POSITIONING](docs/D365_POSITIONING.md) | GTM working doc: why the D365 F&O module is distinctive, where it fits (a complement, not a competitor), and how to lead with it |
| [ONE_PAGER](docs/ONE_PAGER.en.md) ([العربية](docs/ONE_PAGER.ar.md)) | a client-facing one-page summary of what CIA is, what it does and its honesty posture (EN + AR) |
| [BENCHMARK](docs/BENCHMARK.md) | measuring detection precision/recall on a labelled corpus (`cia benchmark`) |
| [OWASP_BENCHMARK](docs/OWASP_BENCHMARK.md) | CIA scored on the external OWASP Benchmark (Java) — an honest independent number (`scripts/owasp_benchmark.py`) |
| [COVERAGE](docs/COVERAGE.md) | which CWE Top 25 / OWASP Top 10 weaknesses CIA has a detector for (`cia coverage`) |
| [TRIAGE](docs/TRIAGE.md) | show only *new* findings vs a baseline, and silence known false positives with `.ciaignore` (`cia baseline` / `cia findings`) |
| [SARIF](docs/SARIF.md) | export findings as SARIF 2.1.0 for GitHub code-scanning and IDEs (`cia findings --format sarif`) |
| [GITHUB_ACTION](docs/GITHUB_ACTION.md) | run CIA in GitHub Actions in ~10 min: SARIF to code scanning + severity gate ([starter workflow](examples/github/cia-code-scan.yml)) |
| [CAPABILITIES](docs/CAPABILITIES.md) | which optional scanners are installed and exactly what coverage is reduced without each (`cia capabilities`) |
| [FIXES](docs/FIXES.md) | suggested fixes per finding — category-specific guidance with examples (`cia fix`) |
| [diagrams](docs/diagrams/) | draw.io (.drawio, exports to Visio .vsdx) + PDF/SVG: database ERD, pipeline, data-flow and report-generation diagrams |
| [TESTING](docs/TESTING.md) | test suite and results |
| [LIMITATIONS](docs/LIMITATIONS.md) | what CIA does not do / cannot claim |
| [TROUBLESHOOTING](docs/TROUBLESHOOTING.md) | common problems |
| [ACCEPTANCE_TEST_REPORT](docs/ACCEPTANCE_TEST_REPORT.md) | PASS / FAIL / NOT TESTED per acceptance criterion |
| [CLAUDE_ANALYSIS_GUIDE](docs/CLAUDE_ANALYSIS_GUIDE.md) | reviewing CIA results with Claude Code |
| [CHANGELOG](CHANGELOG.md) | versions |

## Requirements
Windows 10/11 (Linux also works), Python 3.11-3.13, 8 GB RAM minimum (32 GB recommended for multi-GB archives),
free disk space of about 3x the archive size. Docker/WSL2 are optional. Optional external tools (ruff, ESLint,
pylint, Semgrep, Gitleaks, Trivy, OSV-Scanner, Checkov, Syft, Microsoft `xppc.exe`) are used only if already installed.
