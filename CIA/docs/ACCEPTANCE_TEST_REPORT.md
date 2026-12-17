# Acceptance test report - CIA 1.0.0

Date: 2026-12-02. Environment: Linux container, 4 logical CPUs, 15 GB RAM, Python 3.11.18 and 3.13.18,
Ruff 0.16.9 and ESLint 10.1.0 installed; Semgrep, Gitleaks, Trivy, Syft and Microsoft D365 tooling not installed.
**No 5 GB production archive was analysed** - criteria depending on it are marked accordingly.

**Update 2026-12-10 - first Windows run (by the user):** Windows 10 (build 19045), Python 3.13.5, 4 cores / 8
logical, 32 GB RAM. `install.bat` completed (dependencies from the pins, `cia init`, `cia doctor`: database OK, port
8000 free; optional tools not installed except radon). `run_cia.bat` started the dashboard on
`http://127.0.0.1:8000`, and `samples\sample_portfolio.zip` was analysed from the dashboard: **COMPLETE**, 0 errors /
0 warnings, 136 files discovered and inventoried, 126/126 eligible files fully analysed (2 metadata only, 8 excluded),
16 projects, 28 dependency records, 5 advisory matches, D365 3 models / 52 elements / 46 CIA findings / 8 integrations,
17 report files - identical to the reference run. The static-analysis phase reported 126 cache hits, i.e. a repeat run
served from the content-addressed cache.
After the D365 table-index fix of 2026-12-17 the same archive gives 45 D365 findings (the MD-TBL-001 false positive on
`CIAXRatingLine` is gone); see the CHANGELOG.

**Automated suite on Windows (`test_cia.bat`, same PC, 2026-12-10):** 375 passed, 2 skipped (Ruff and ESLint not
installed), 5 failed. Causes, both fixed:
- 4 failures, one real defect: on case-insensitive filesystems the README lookup recorded a guessed name
  (`readme.md`) instead of the file's real name (`README.md`), so the stated-purpose evidence path did not match the
  inventoried path. Fixed in `cia/discovery/phase.py` (real names from the directory listing); regression test
  `test_readme_source_uses_real_file_name_on_case_insensitive_filesystems`, and the 4 tests also pass with
  case-insensitive path behaviour simulated on Linux (they fail there without the fix).
- 1 failure, test design: a fixed 3-second limit for scanning a 50,000-line adversarial file took 3.47 s on this
  2016 laptop. The test now checks linear scaling (5x the lines in about 5x the time) and completion within CIA's
  per-file time budget, which catches catastrophic regex backtracking on any hardware.

**Rerun on the same Windows PC after the fixes (2026-12-10, `main` at the merge of PR #113):** `test_cia.bat` -
381 passed, 2 skipped (Ruff and ESLint not installed), 0 failed, in 87.6 s. `stop_cia.bat` then stopped the running
dashboard ("CIA dashboard stopped (pid 25048)"), and dragging `samples\sample_portfolio.zip` onto `analyze_zip.bat`
completed run `RUN-20261210-125157-d4fa14` from the command line: **COMPLETE**, 136 files discovered and inventoried,
126/126 eligible files fully analysed, 2 metadata only, 8 excluded, reports in `E:\CIA-repo\CIA\reports\`. All five
batch files (`install.bat`, `run_cia.bat`, `test_cia.bat`, `stop_cia.bat`, `analyze_zip.bat`) have now been run on Windows.

## Section 21 criteria

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Starts successfully on Windows | **PASS** (2026-12-10) | On the user's Windows 10 PC (Python 3.13.5): `install.bat` completed, `run_cia.bat` started the dashboard, and the sample portfolio was analysed end to end through it with results identical to the reference run (see the update above). Before that, Windows-specific behaviour was covered off-Windows: `spawn` worker start method, Windows path sanitisation (reserved names, invalid characters, case collisions, drive/UNC paths), long-path prefix code path. `test_cia.bat` ran there: first 375 passed / 5 failed, then after the fixes 381 passed, 2 skipped, 0 failed; `stop_cia.bat` stopped the dashboard; `analyze_zip.bat` analysed a dropped ZIP to COMPLETE. |
| 2 | Accepts a manually supplied ZIP file | **PASS** | CLI `cia analyze <zip>`; dashboard: path field, folder browser, upload (API tests); on Windows (2026-12-10) both the dashboard and `analyze_zip.bat` drag-and-drop accepted a ZIP and analysed it to COMPLETE. |
| 3 | Safely extracts a representative large archive | **PASS (synthetic 5.13 GB)** | Synthetic archive 5,127,561,289 bytes (5.13 GB), 188,619 entries (`scripts/make_large_archive.py`): validation 14.4 s, extraction 56.4 s, SHA-256 of every file recorded, 0 blocked/encrypted/duplicate, zip64. End to end **COMPLETE** (see the 5.13 GB performance table below). Earlier run: 1,393,476,068 bytes, 61,158 entries (validation 4.0 s, extraction 21.4 s, 1.6 GB extracted). Safety behaviour on hostile entries: 31 archive tests + edge-case sample. A 5 GB **production** archive was **not** tested; the 5.13 GB archive is synthetic. |
| 4 | Creates a complete file inventory | **PASS** | Inventory coverage 100.0 % in every run (61,158/61,158 on the large archive; 136/136 sample; 13/13 edge cases incl. blocked/encrypted/duplicate entries, each with a reason). |
| 5 | Discovers representative software projects | **PASS** | Sample: 16 projects incl. a .NET solution with modules, Maven, npm, Composer, unmarked scripts, infrastructure, 3 D365 F&O packages + a VS project, nested archive; large archive: 229 projects. Monorepo/nested-repository cases in tests. |
| 6 | Performs actual static analysis | **PASS** | Large archive: 52,027 eligible files fully analysed in 88.7 s (2 workers), 658,632 symbols, 181,547 quality findings (CIA + Ruff + ESLint); per-language analyser tests. |
| 7 | Records security findings | **PASS** | Sample: 22 findings (3 critical, 10 high, 5 medium, 4 low) incl. hard-coded credentials (masked), connection string, SQL/command injection, unsafe deserialisation, debug mode, Docker/Compose issues, 5 dependency advisories (log4j-core, lodash, PyYAML, requests, Newtonsoft.Json); 89 security tests. |
| 8 | Calculates analysis coverage correctly | **PASS** | Coverage unit tests with seeded states; end-to-end runs: COMPLETE for sample and large archive, INCOMPLETE for the edge-case archive with the exact unmet conditions (1 encrypted entry, 2 blocked entries). |
| 9 | Supports interrupted-run recovery | **PASS** | Large archive: background worker killed with `kill -9` at 15,330/52,027 files of static analysis -> run shown as `interrupted` -> `cia resume` continued with the remaining 36,427 files -> COMPLETE, 658,632 symbols (identical to the uninterrupted run, no duplicates). Cancel/resume during extraction covered by tests. |
| 10 | Produces valid DOCX, PDF, XLSX, HTML and JSON outputs | **PASS** | All five per run (plus SBOMs, D365 DOCX/XLSX/JSON, AI guide); validated by tests and visually (PDF rendered, DOCX converted, HTML opened in Chromium); samples in `samples/reports/`. |
| 11 | Passes automated tests | **PASS** (Linux and Windows) | 383 passed, 0 failed on Linux with Python 3.11 and 3.13. Windows 10 / Python 3.13.5: first run 375 passed, 2 skipped, 5 failed; after the fixes (see the update above) 381 passed, 2 skipped (Ruff/ESLint not installed), 0 failed. |
| 12 | Provides usable documentation | **PASS** | README, INSTALLATION, USER_GUIDE, ARCHITECTURE, SECURITY, CONFIGURATION, ANALYSIS_METHODOLOGY, TROUBLESHOOTING, TESTING, LIMITATIONS, CHANGELOG, D365_FO, CLAUDE_ANALYSIS_GUIDE. Usability by end users not yet confirmed by them. |
| 13 | Does not execute untrusted source code | **PASS** | Parsers only (ast, defusedxml, safe YAML, tomllib, regex for setup.py); Git metadata parsed without `git`; Ruff `--isolated`, ESLint only with CIA's config (test confirms a project's `eslint.config.js` is ignored); D365 compiler never executed without explicit authorisation (tests). |
| 14 | Does not send source code externally by default | **PASS** | AI layer disabled by default; pipeline only builds local packets (test asserts `chars_sent = 0`); sending requires enablement, provider, credential and explicit confirmation (tests); external tools run with offline flags. |
| 15 | Accurately reports limitations and failures | **PASS** | Every report has a limitations section (standing + run-specific: missing tools, AI disabled, partial/failed files); failures recorded as run events and Report rows; INCOMPLETE banner whenever a condition is unmet. |

## Section 26 (D365 F&O) acceptance

| Item | Result | Evidence |
|---|---|---|
| Synthetic fixture repository (classes, extensions, CoC, tables, table extensions, forms, form extensions, data entities, EDTs, enums, queries, SSRS, roles/duties/privileges, descriptors, labels, projects) | **PASS** | `cia/d365/sample.py`; included in the sample portfolio |
| XML parsing, X++ symbol extraction, model dependencies, extension classification, security relationships, cross-references, evidence traceability, D365 report generation | **PASS** | 70 D365 tests (`tests/test_d365_*.py`); sample run: 52 elements, 3 models, 45 CIA static diagnostics (46 before the 2026-12-17 table-index fix), 8 catalogued integrations, 12-section assessment DOCX + XLSX + JSON |
| Ordinary and D365 repositories in the same run | **PASS** | `test_d365_phase.py`, sample portfolio |
| Real Microsoft-authored metadata: the Tutorial package from a 10.0.41 development VHD, analysed by the user on Windows (read-only copy, `bin` and `XppMetadata` excluded) | **PASS** (parsing) | COMPLETE, 127/127 files; 77 XML items parsed with 0 parse errors. The run exposed false MD-TBL-001/002 findings on all 8 tables and two configuration files counted as elements, fixed on 2026-12-17. Customer X++ code: **NOT TESTED** (not available yet) |
| Microsoft compiler / Best Practice diagnostics | **NOT TESTED** | No Microsoft toolchain available; detection and "not available" reporting tested; nothing is simulated |

## Measured performance (synthetic 1.4 GB archive, 2 workers, final code)

| Phase | Seconds |
|---|---|
| validation (incl. SHA-256 of the archive) | 4.0 |
| extraction (1.6 GB written) | 21.4 |
| inventory | 3.3 |
| discovery (229 projects) | 1.7 |
| static analysis (52,027 files) | 88.7 |
| D365 / dependencies / security | 0.8 |
| quality (Ruff, ESLint per project, radon) | 62.1 |
| architecture | 3.8 |
| cross-project | 7.9 |
| AI packets | 3.0 |
| reports (148 files incl. SBOMs) | 173.3 |
| **total wall time** | **372 s** |

Peak resident memory of the whole process tree (main + workers): **537 MB**. Database: 414 MB. Reports: 204 MB.
Throughput on a 4-core Windows laptop with antivirus scanning extracted files will be lower. The 5 GB case below
is a direct measurement, not an extrapolation.

## Measured performance (synthetic 5.13 GB archive, 2 workers, Linux, Python 3.11)

A larger synthetic archive was generated with the same `scripts/make_large_archive.py` and analysed end to end on
2026-12-17. Archive **5,127,561,289 bytes (5.13 GB), 188,619 entries**. Result: **COMPLETE - ALL COVERAGE
CONDITIONS SATISFIED**; inventory coverage 100.0% (188,619/188,619), content coverage 100.0% (162,591 eligible
files fully analysed, 0 failed, 0 pending; 717 metadata-only, 25,311 excluded by policy). All five report formats
plus SBOMs were produced.

| Phase | Seconds |
|---|---|
| validation (incl. SHA-256 of the archive) | 14.4 |
| extraction | 56.4 |
| inventory | 15.1 |
| discovery (728 projects) | 6.5 |
| static analysis (162,591 files) | 307.4 |
| D365 / dependencies / security | 2.4 |
| quality | 215.4 |
| architecture | 13.6 |
| cross-project | 26.5 |
| AI packets | 64.4 |
| reports (455 artifacts incl. SBOMs) | 1,246.0 |
| **total wall time** | **1,969.6 s (32.8 min)** |

Peak resident memory of the whole process tree (main + workers): **1,199 MB** - about 2.2x the 1.4 GB run's 537 MB
for 3.7x the bytes, so memory stays bounded and is not proportional to archive size (streaming extraction and
per-file analysis; the archive is never held whole). **Report generation dominated** at this scale: 1,246 s of the
1,969 s total (63%), driven by serialising every finding into the JSON export (567 MB) and the findings workbook
(81 MB); static analysis itself was 307 s. This archive is synthetic; a real 5 GB production archive has still not
been analysed.

**Addressed on 2026-12-17.** Profiling the workbook showed ~62% of its time was SQLite queries: it issued one query
per identical-content duplicate group and one per component to resolve its file path (tens of thousands of queries).
Both are now single bulk queries. On an 80,720-file benchmark the findings workbook dropped from **232 s to 44 s
(~5.3x)** with byte-for-byte identical sheet contents; the JSON export uses the same component-path preload. The
1,969 s total above predates this fix. (`cia/reporting/xlsx.py`, `cia/reporting/json_export.py`.)

## Outstanding acceptance steps for the user
1. ~~Run `install.bat`, `run_cia.bat`, `test_cia.bat`, `stop_cia.bat` and `analyze_zip.bat` on the target Windows
   PC~~ - all done 2026-12-10.
2. Analyse the real ~5 GB archive and review the coverage section and limitations of the reports.
3. Optionally install Semgrep/Gitleaks/Trivy/Syft (and on a D365 dev VM, configure `xppc.exe`) and re-run.
