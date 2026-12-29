# User guide

> **العربية:** [دليل المستخدم بالعربية](USER_GUIDE.ar.md)

CIA (Codebase Intelligence Auditor) analyses a whole portfolio of code **locally** and produces security, quality
and architecture reports you can hand to a client. It runs entirely on your machine: **no source leaves the
computer, nothing is uploaded, and the analysed code is never executed.** Install it first with
[INSTALLATION.md](INSTALLATION.md). The commands below show the Windows launchers (`*.bat`) and the `cia` CLI; the
`cia` commands work the same on any platform.

## 1. Start CIA
Double-click **`run_cia.bat`**. A console window opens (keep it open) and the browser shows the dashboard at
<http://127.0.0.1:8000>. If port 8000 is taken by another program, the console prints the port CIA used instead
(8001-8010). To stop: close the window, press Ctrl+C in it, or double-click **`stop_cia.bat`**
(which also pauses running analyses so they can be resumed later).

## 2. Select a ZIP archive and start an analysis (dashboard: Home)
Download the archive from Google Drive manually first (CIA does not connect to Google Drive). Then, on the Home page:

| Way | How |
|---|---|
| Browse... | opens the Windows file dialog on the PC running CIA; pick the `.zip` |
| Folder browser | the built-in browser lists drives, folders and `.zip` files; click a ZIP |
| Paste a path | e.g. `D:\Archives\software_portfolio.zip` |
| Drag and drop | drop the ZIP onto the page; it is uploaded (copied) into `data\uploads` with a progress bar - needs free space for a second copy, so prefer the other ways for multi-GB archives |
| Directory | an already-extracted folder can be analysed too (files are read in place) |

**Default folder**: the folder browser normally opens in your home folder, so if your archives live on another
drive (e.g. `E:\Archives`) you would have to navigate there every time. Open that folder once in the browser and
press **★ Set as default** — from then on the browser opens there automatically. Use **Clear default** to forget
it. The default is remembered in this browser on this PC (if you clear the browser's site data, set it again).

**Workspace**: where the archive is extracted (default `data\workspaces\<RUN-ID>`). For a 5 GB archive choose a
fast drive with at least 3x the archive size free, e.g. `E:\cia-work`.

Press **Start analysis**. CIA creates a run (`RUN-YYYYMMDD-HHMMSS-xxxxxx`) and starts a background worker.

Command line equivalent:
```powershell
.\.venv\Scripts\cia.exe analyze "D:\Archives\software_portfolio.zip" --workspace E:\cia-work
```
Useful options: `--workers 3`, `--no-nested`, `--skip-phase security_scan`, `--label "Q4 portfolio"`,
`--expected-projects roots.txt` (one known project root per line, to measure project-discovery coverage),
`--background` (start a detached worker and return).

## 3. Monitor progress (dashboard: run page)
The run page refreshes every 2 seconds and shows: each phase with status and progress bar, overall percentage,
files processed / remaining, the current phase, error and warning counts with the latest messages, CPU and RAM
use (system and the analysis process), and an estimated remaining time **only when it can be estimated
defensibly** (known total, at least 5 % done and 30 s of measurements); otherwise it says why there is no estimate.

CLI: `cia status <RUN-ID>` and `cia runs`.

## 4. Cancel, interrupt and resume
- **Cancel**: the Cancel button or `cia cancel <RUN-ID>`. The worker stops after the current unit of work; the run becomes `cancelled`.
- **Interruptions** (PC restart, closed window, crash): the run is shown as `interrupted` the next time CIA starts.
- **Resume**: the Resume button or `cia resume <RUN-ID>`. Completed phases are skipped; extraction continues with
  entries that are not yet verified, inventory and static analysis continue with pending files; results already in
  the database are kept.
- **Delete**: the Delete button next to a run in "Previous analyses" on the dashboard home page, or
  `cia delete <RUN-ID>`. This permanently removes the run and its findings, reports, worker log and extracted workspace files
  (the original archive is never touched); cancel an active run before deleting it.

## 5. Explore the results
| Page | Content |
|---|---|
| Projects | every detected project with ID, kind, primary language, technology stack, statistics, findings counts, analysis status; filters |
| Project detail | identity, stated purpose with its source, markers, languages, architecture facts and hypotheses (basis labels), Mermaid diagrams, dependencies, findings, quality and risk indices with formulas, recommendations |

**Reading a big diagram.** A database (ERD) or architecture diagram can be very wide. On the project page each diagram shows at its real size inside a scrollable box, so scroll sideways to read it. For a wide one, use **Open full size** (opens the diagram as a vector SVG in a new browser tab, where you can zoom in with Ctrl/⌘ + scroll without any blur) or **Download SVG** to save it and open it in any viewer. The architecture report also writes editable `.drawio` and `.vsdx` copies if you prefer diagrams.net or Visio.
| Findings | security and quality findings; filters by project, severity, file and free text; CSV export; click a finding to see masked evidence |
| Evidence viewer | the source lines around a finding (secrets redacted), path and line |
| Portfolio | project/language distribution, security summary, quality indicators, duplicate candidates, dependency overview, technology map |
| Reports | generate, view, download reports; compare two runs |
| D365 F&O | shown when the run contains Dynamics 365 F&O metadata: models/packages, elements, extensions, security graph, integrations, diagnostics |
| Dependency Map | interactive package dependency & impact map for D365 F&O runs (see below) |
| Code Map | interactive file-level import dependency & impact map for ordinary source code, any analysed language, with change hotspots & blast radius (see below) |

**D365 F&O options** (configured in `config\cia.yaml`, see [D365_FO.md](D365_FO.md)): organisational rules
(`d365.custom_rules_file`), a business-process catalog (`d365.process_catalog_file`), and data-driven Segregation of
Duties — a business SoD matrix (`d365.sod_rules_file`) plus an optional user-role export
(`d365.user_role_assignments_file`) that turn the name-based SoD candidate into rule-based role/user conflicts.
Validate the files before a long run with `cia check-rules`, `cia check-processes` and `cia check-sod`. On a D365
development machine, [config/cia.d365-dev.example.yaml](../config/cia.d365-dev.example.yaml) also enables the
Microsoft compiler / Best Practice diagnostics and element-level overlayering.

**Dependency & Impact Map (D365 F&O).** When a run contains D365 F&O metadata, the **Dependency Map** tab draws the
deployment packages and the dependencies declared between them as an interactive graph you can pan and zoom (fully
offline — the graph library is bundled, nothing is fetched). Click a package to trace **impact**: with the direction
toggle you see what it depends on (**Dependencies ▸**), what depends on it (**◂ Impact** — what a change here could
affect), or **Both**; the connected packages are highlighted and listed in the side panel while the rest dim. Node
colour separates **custom** packages from Microsoft / **standard** ones and from packages referenced but **outside**
the archive; a red ring plus the **Risk only** filter mark packages that carry static findings, and **Custom only**
hides the Microsoft baseline. It is a reading aid built from metadata already in the run: dependencies are the ones
*declared* between packages (not a runtime call graph), an impact set means a package *may* be affected (not proof),
and the risk ring reflects CIA's static findings (not a verified vulnerability count). Select a package and choose
**Drill into elements** to open the same kind of graph one level down — the metadata elements inside that package and
the references declared between them — with the same impact-on-click and risk ring, a diamond for extensions and a
dashed edge to an element outside the package, so you can trace impact from a package down to the table or class that
carries a finding.

Below the graph, **Business-process risk** projects the same static findings onto the ERP business processes CIA
mapped for the run: each process shows how many of its components carry findings and at what severity, with the risky
components — and the rules that flagged them — listed with their role, so you can see for example that a *posting*
class of Procure-to-Pay carries a finding. The process→component mapping is an evidence-based inference to confirm
with functional experts, the finding→component link is by artifact name (it can miss a renamed artifact or over-match
a shared name), and a component shown with no finding means "no static indicator found", not that it is safe.

Further down, **Impact hotspots & blast radius** turns the dependency map into a change-planning aid that works across
the whole run, not one package. **Dependency hotspots** ranks the archive's elements by *fan-in* — how many artifacts
declare a reference to them — so the hubs whose change reaches the widest surface to the top. Select a hotspot, or type
any element name into **Blast radius**, and CIA traces every artifact that depends on it directly or transitively
(reverse reachability over the declared references), grouped by package, with the business processes and integrations
the impact set touches and a static-risk rollup — the "if I change this, what do I need to retest?" view. It is still
metadata-only and honest: references are *declared*, not a runtime call graph, so a dependent "may be affected", never
provably; the set is matched by element name, so it over-approximates where a name exists in several packages; and risk
is a static indicator, not a verified vulnerability count.

**Code Dependency Map (any language).** The **Code Map** tab is the same idea for ordinary source code, so it is not
limited to D365 runs. It draws the run's source **files** as nodes and the **import dependencies** CIA resolved between
them as edges (file A imports a module that resolves to file B — arrow A → B means A depends on B), for every language
whose imports CIA resolves: Python, Java, JavaScript/TypeScript, C#, C/C++, PHP. Click a file to trace **impact** with
the same direction toggle — what it imports (**Dependencies ▸**), what imports it (**◂ Impact** — what a change here
could affect), or **Both** — with the connected files highlighted and listed while the rest dim. Node colour is the
file's language, node size grows with how connected the file is, and a red ring plus the **Risk only** filter mark
files that carry static findings; **Hide tests** drops test files. The side panel shows the file's path, language, LOC,
risk, how many files it imports and is imported by, and its external-import count. A very large codebase is capped to
the most-connected files and the ones carrying findings (the count then reads "N of total"), and files with no resolved
intra-run import (leaf scripts, config, assets) are not drawn — the stats say how many were left out as isolated. Same
honesty as the D365 map: edges are *static* imports observed in the code, not a runtime call graph; dynamic imports,
dependency injection and reflection are not captured; an impact set means "may be affected", not proof; and per-file
risk is a static indicator, not a verified vulnerability count.

Below the map, **Impact hotspots & blast radius** turns those same edges into a change-planning view for the whole run.
**Dependency hotspots** ranks the source files by **fan-in** — how many other files import them — so the files whose
change reaches the widest surface rise to the top (a hub with high fan-in is where a change is riskiest). Select a
hotspot, or type any file path, and **Blast radius** traces every file that imports it directly or transitively (reverse
reachability over the resolved imports) — the "if I change this file, what may need retesting?" set — with a per-folder
breakdown, how many of the affected files carry static findings, and each file's **hops** (import steps) from the one you
traced. The limits carry over: fan-in counts resolved static imports only, so it is a lower bound; an affected file "may
be affected", it is not proof a change propagates; and the per-file risk is a static indicator, not a verified count.

Select a file node and press **Inspect functions & classes ▸** to open **Inside the file** — a symbol-level drill-down of
that one file. It lists the classes and functions/methods CIA extracted, methods nested under their class, each with its
line range, **complexity**, parameter count and the static findings that fall inside its line range (a finding is
attributed to the innermost symbol that contains it; anything outside every symbol is reported as module-level). Sort by
source **Order**, **Complexity** or **Findings** to find the file's heaviest or riskiest members. This is a *structure and
risk* view, not a call graph: CIA stores no resolved call edges between functions, so it shows containment and per-symbol
metrics, never a fabricated "A calls B". Complexity and the other metrics come from the analyzer (a parser or a
keyword-count estimate per language) — indicators, not exact measures — and per-symbol risk is a static indicator, not a
verified count.

## 6. Reports
Generated automatically at the end of a run into `reports\<RUN-ID>\` (also: Reports page -> Generate, or
`cia report <RUN-ID>`):

| File | Content |
|---|---|
| `CIA_Executive_Report_<RUN>.pdf` | executive summary, portfolio overview, inventory, technology landscape, risk, critical findings, quality, duplication, strategic observations, priorities |
| `CIA_Technical_Report_<RUN>.docx` | per-project technical report (16 sections) + portfolio cross-project analysis + appendices |
| `CIA_Findings_Inventory_<RUN>.xlsx` | Executive Summary, Projects, Files, Languages, Dependencies, Security Findings, Quality Findings, Duplicate Files, Similar Projects, Architecture Components, Excluded Files, Failed Analysis, Coverage Statistics |
| `CIA_Dashboard_<RUN>.html` | self-contained offline interactive dashboard |
| `CIA_Export_<RUN>.json` | machine-readable export |
| `sbom\*.cdx.json` | CycloneDX SBOMs per project and for the portfolio |
| `CIA_D365_*` | D365 F&O assessment (DOCX), inventory (XLSX), JSON - only when D365 content exists |
| `CLAUDE_ANALYSIS_GUIDE.md` | how to review the run with Claude Code using the local AI packets |
| `*_files.csv` | complete file inventory when it exceeds the Excel row limit |

Every report shows the analysis ID, archive file name and SHA-256, timestamp, tool versions, configuration,
coverage statistics and known limitations - and the banner **INCOMPLETE - FULL COVERAGE NOT ACHIEVED** unless
every coverage condition is met.

**Portfolio risk score**: the Portfolio dashboard shows a single heuristic **portfolio security risk index** (0-100)
with a band (low / medium / high / critical) and the number of projects carrying high-or-worse findings. It applies the
same formula as the per-project security risk index across every security finding in the run
(`raw = sum(severity_weight x confidence_factor)`, `index = 100 x (1 - exp(-raw / 25))`); any critical finding forces
the `critical` band. It is a deterministic, explainable heuristic, not a prediction, and **absence of findings is not
evidence of security**. Also returned by `GET /api/runs/<RUN>/portfolio` under `risk`.

**Risk board (trend over many runs)**: the Portfolio dashboard also charts the portfolio risk index across every
completed run of the same portfolio (grouped by the source archive's filename), oldest-first, so you can watch the
index rise or fall as the codebase evolves - not just between two runs. Returned by `GET /api/runs/<RUN>/risk-trend`
as a `series` (each point: `run_id`, `created_at`, `portfolio_risk_index`, `band`, `total_findings`, `is_current`).
Same heuristic and the same honesty caveat apply.

**Compare runs**: Reports page -> Compare, or `cia compare <RUN-A> <RUN-B>` (projects added/removed, coverage
and language deltas, findings new/resolved, dependency changes). The comparison also reports the **portfolio risk
trend** - the portfolio risk index for each run, the delta, and a direction (improved / worsened / unchanged) - so you
can see over time whether a codebase is getting riskier. When either run contains D365 F&O metadata, the
comparison also covers:
- the number of D365 elements and models;
- D365 findings: new, resolved and unchanged, matched by rule, element, path, line and message;
- a per-rule table of D365 finding counts.

The dashboard shows each measure as Run A / Run B / Change.

## 7. Resource limits
Edit `config\cia.yaml` (see [CONFIGURATION.md](CONFIGURATION.md)): `analysis.workers` (default 2),
`analysis.batch_size`, `analysis.max_source_file_bytes`, `limits.*` for archive safety, `tools.*` for external
scanners (they run one at a time). Lower `workers` to 1 if the PC must stay responsive.

## Optional: AI-assisted analysis
Off by default and never automatic.
1. Local packets are always built: `data\workspaces\<RUN>\outputs\ai\` (and the guide is copied to the reports).
   With **Claude Code** you can review them interactively - see `CLAUDE_ANALYSIS_GUIDE.md`. Nothing is sent by CIA.
2. To let CIA call the Anthropic API itself:
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements-ai.txt
   $env:ANTHROPIC_API_KEY = "<key>"     # or: ant auth login
   ```
   In `config\cia.yaml`: `ai: {enabled: true, provider: anthropic}`. Then, per project:
   ```powershell
   .\.venv\Scripts\cia.exe ai run <RUN-ID> --project P0003               # shows exactly what would be sent
   .\.venv\Scripts\cia.exe ai run <RUN-ID> --project P0003 --confirm-send
   ```
   Results are stored as **AI interpretation** (never mixed with deterministic findings) and every transmission
   is logged in `ai_audit.jsonl`. A Claude Code subscription does not provide API access for CIA.

## Android packages (APK)
When the archive contains `.apk` files, the security scan inspects each one without decompiling and without running it.
- **What is read:**
  - from the binary `AndroidManifest.xml`: package, version, minimum/target SDK, requested permissions (runtime
    "dangerous" ones flagged), application flags and the exported components;
  - from the file list: DEX files, native libraries per ABI, and frameworks (Flutter, React Native, Xamarin/.NET MAUI,
    Cordova/Ionic, Capacitor, Unity, Kotlin);
  - from the signature: the scheme (v1/v2/v3) and the signer certificate;
  - text files inside the APK, scanned for secrets.
- **Findings** (scanner `cia-apk`, category `android`):
  - `CIA-APK-DEBUGGABLE`: the app is debuggable;
  - `CIA-APK-DEBUG-CERT`: signed with the Android debug certificate;
  - `CIA-APK-CLEARTEXT`: cleartext HTTP allowed;
  - `CIA-APK-BACKUP`: backup allowed;
  - `CIA-APK-OLD-TARGET-SDK`: old target SDK;
  - `CIA-APK-EXPORTED`: exported component without a permission (the launcher activity is not reported);
  - secrets in text files, shown as `<apk>!/<file inside the APK>`.
- **Reports:** an "Android packages (APK)" section in the PDF, DOCX, XLSX (sheets starting with "Android"), the
  offline HTML dashboard (tab "Android packages") and the JSON export.

## Backup and restore of everything
**`backup_cia.bat`** (or `cia backup [folder]`) writes a full backup to a new folder `CIA-backup-<date>-<time>`.
The default location is `<drive>\CIA-backups`, for example `E:\CIA-backups`. The folder contains:
- the database: a consistent copy, safe while the dashboard is open;
- `config\`: `cia.yaml`, organisation rules and process catalogs;
- `reports\`;
- `data\workspaces\`: run outputs and the extracted archive contents that the evidence viewer shows;
- `data\uploads\`;
- the masking key that keeps secret fingerprints stable;
- `logs\`;
- the manifest `cia_backup.json`, with sizes, the database SHA-256 and what is not included.

Options:
- `--no-uploads`: leaves out the uploaded archives;
- `--no-sources`: leaves out the extracted contents (the outputs stay);
- `--no-logs`: leaves out the log files;
- `--allow-running`: backs up while an analysis is running. Without it, the backup is refused until the analysis finishes.

The backup contains source code copies and the masking key: keep it in a protected place. Folders that were
analysed in place (folder input instead of a ZIP) are not copied; the manifest lists them.

**`restore_cia.bat`** (or `cia restore <backup folder>`) restores a backup: drag the backup folder onto it.
- Stop the dashboard first with `stop_cia.bat`. Restore is refused while the dashboard or an analysis is running.
- Restore into the same CIA folder. The database stores absolute paths, so restoring into another folder is refused
  unless `--other-home` is given.
- Restore replaces the database and copies the configuration, reports, workspaces, uploads and masking key back. It
  never deletes files: files created after the backup stay.
- Before changing anything, restore saves the current database and configuration in `data\backups\pre-restore-<time>`.
- It refuses a backup whose database does not match the SHA-256 in its manifest.

## Database maintenance
`cia db backup` (online backup of the database only, into `data\backups`), `cia db check`, `cia db restore <file>`
(stop CIA first), `cia delete <RUN-ID>` (removes a run and its workspace; the original archive is never touched).
