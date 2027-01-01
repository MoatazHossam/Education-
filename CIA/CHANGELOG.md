# Changelog

## Unreleased

### Added
- **Dashboard: "Previous analyses" lists every run, not just the latest 50.** The panel now shows the total run count
  in its heading, scrolls within a fixed height (sticky header), and lazy-loads the rest of the runs as you scroll —
  so you can page through the whole history instead of being capped at 50. The `GET /api/runs` endpoint gained an
  `offset` parameter and now returns `total`; a new `run_service.count_runs` backs the count. The first page is still
  server-rendered (works without JS); the delete action is event-delegated so rows loaded on scroll behave the same.
- **Dashboard: colour-theme picker.** A **Theme** button in the navbar switches the whole dashboard between
  **Light** (default), **Teal (CIA)** — a light theme tinted to match the logo's blue→turquoise gradient, which it also
  gives the navbar — **Dark** and **High contrast**; the choice is saved in the browser (`localStorage`) and applied
  before first paint, so it survives reloads without a flash, and a first-time visitor inherits the operating system's
  light/dark preference. Dark mode also sets Bootstrap's `data-bs-theme`, so its own components recolour. Themeable
  colours now flow from CSS variables in `cia/ui/static/css/cia.css`; the picker logic lives in
  `cia/ui/static/js/theme.js` (an external file — the dashboard CSP is `script-src 'self'`, so inline scripts are
  blocked). Diagrams (mermaid) and the dependency/code graphs keep legible canvases in every theme. Stays fully local:
  no network, no new dependency. Verified in all four themes against a live dashboard in an offline Playwright harness.
- **Code Map: symbol-level drill-down — "Inside the file".** Select a file node and press *Inspect functions & classes*
  to open a per-file structure-and-risk view: the classes and functions/methods CIA extracted (methods nested under
  their class), each with its line range, complexity, parameter count and the static findings that fall inside its line
  range (each finding attributed to the innermost containing symbol; anything outside every symbol reported as
  module-level), sortable by source order, complexity or findings. It reuses the `Symbol` and `SecurityFinding` rows
  already stored — no new parsing. New endpoint `GET /runs/{run_id}/code/file-symbols?file_id=`
  (`cia/architecture/graph.py:build_file_symbols`). Honesty: this is a **structure** view, not a call graph — CIA stores
  no resolved call edges between functions, so it shows containment and per-symbol metrics, never a fabricated "A calls
  B"; the metrics come from the analyzer (indicators, not exact measures) and per-symbol risk is a static indicator, not
  a verified count. Builder and route tests; verified end-to-end against a live dashboard in an offline Playwright
  harness.
- **Code Map: Impact hotspots & blast radius — a whole-run change-planning view, built from the same resolved import
  edges.** Below the Code Map, **Dependency hotspots** ranks the run's source files by fan-in (how many files import
  them), surfacing the hubs where a change reaches the widest surface; selecting a hotspot — or typing any file path —
  traces its **blast radius**: every file that imports it directly or transitively (reverse reachability over resolved
  imports), with a per-folder breakdown, how many affected files carry static findings, and each file's hop distance.
  New endpoints `GET /runs/{run_id}/code/hotspots` and `GET /runs/{run_id}/code/blast-radius?file=`
  (`cia/architecture/graph.py:build_code_hotspots`, `build_code_blast_radius`); the file/edge loading is now shared
  with `build_code_graph`. Same honesty: fan-in counts resolved *static* imports only (a lower bound), an affected file
  "may be affected" (not proof a change propagates), and per-file risk is a static indicator, not a verified count.
  Builder and route tests; verified end-to-end against a live dashboard in an offline Playwright harness.
- **Dashboard: Code Dependency Map — an interactive import dependency/impact map for ordinary source code (any
  analysed language).** The counterpart of the D365 Dependency Map, generalised to normal codebases: a new **Code Map**
  tab draws the run's source files as nodes and the import dependencies CIA resolved between them as edges (file A
  imports a module that resolves to file B), with the same impact-on-click (what a file imports, and what a change to it
  could affect), per-file risk ring from CIA's static `SecurityFinding` rows, node size by connectivity, and a
  languages legend. It reuses what the analyzers and the architecture phase already extract (`FileRecord`,
  `ImportRecord.resolved_file_id`, `SecurityFinding`), so it works for every language whose imports CIA resolves —
  Python, Java, JavaScript/TypeScript, C#, C/C++, PHP — with no new parsing. Over a node cap it keeps the
  most-connected files and the ones carrying findings (count shown as "N of total") and drops any dangling edge so a
  large repo always renders. New endpoint `GET /runs/{run_id}/code/graph[?project_id=]`
  (`cia/architecture/graph.py:build_code_graph`). Honesty mirrors the D365 map: edges are *static* imports, not a
  runtime call graph; dynamic imports, DI and reflection are not captured; an impact set means "may be affected"; and
  per-file risk is a static indicator, not a verified count. Builder, route and resolver-regression tests; verified
  end-to-end against a live dashboard in an offline Playwright harness.
- **Import resolution now handles a project whose root directory is itself the top-level package.** When an archive's
  top folder *is* the importable package (root `pkg`, import `pkg.app`), absolute imports previously went unresolved
  and were counted external. The Python resolver in the architecture phase now also resolves from the root's parent and
  matches an exact path, so these edges are recorded — improving the architecture module's module graph and execution
  paths as well as the new Code Map (`cia/architecture/phase.py:resolve_import`).

### Fixed
- **Deleting a run hung for minutes on a large database (and then blocked every other operation with
  "database is locked").** The delete cascades from `analysis_runs` through child tables, but three
  foreign-key columns the cascade traverses were not indexed — `files.archive_id` and `components.file_id`
  (both `ON DELETE CASCADE`) and `files.project_id` (`ON DELETE SET NULL`), plus `projects.parent_id` and
  `archives.parent_archive_id`. Without those indexes SQLite full-scans the referenced table for every
  cascaded row, so on a ~900 MB database (hundreds of thousands of `files`/`symbols` rows) a single delete
  took minutes while holding the write lock — surfacing as the dashboard's delete request hanging and
  concurrent work failing with "database is locked". The five columns are now indexed, and `init_db` creates
  any missing model indexes on startup so existing databases are upgraded in place (one-time, idempotent).
  A delete that previously hung now completes in ~2 s on the same database
  (`cia/database/models.py`, `cia/database/session.py`).
- **Deleting a previous run failed with "database is locked and busy" while an analysis was running.**
  The delete marked and removed the run by reading the row and then upgrading to a write in the same
  transaction. Under a concurrent writer (an active run's worker), if that writer committed after the
  delete's read took its snapshot, SQLite rejected the delete's write *instantly* as "database is locked"
  and deliberately ignored `busy_timeout` (waiting on a stale-snapshot upgrade could deadlock), so the
  retry helper exhausted and surfaced the clear "database is busy (locked)" error. Both `mark_run_deleting`
  and the background `_delete_run_rows` now open their transaction with `BEGIN IMMEDIATE`, taking the write
  lock up front so `busy_timeout` governs the wait instead — the delete waits briefly and succeeds rather
  than failing the moment a run is writing (`cia/services/runs.py`). The cascade to the run's child rows is
  unchanged (DB-level `ON DELETE CASCADE`).
- **gitleaks ignored the pipeline's directory exclusions — flooding reports with findings in virtualenvs
  and caches.** `gitleaks detect --no-git --source <root>` walked the entire tree, so it reported secrets
  in `.venv/`, `__pycache__/` (compiled `.pyc`), `node_modules/` and other vendored/cache directories that
  semgrep and CIA's own scanners already skip via `excluded_dir_names` — e.g. a self-scan produced 366
  gitleaks findings (≈33% of the run) entirely inside `.venv/` and `.pyc` files. CIA now generates a
  gitleaks config that keeps the default rule set (`[extend] useDefault = true`) but allowlists those same
  directories as path regexes, so gitleaks still catches real secrets in source while skipping the noise
  (`cia/security/external.py:gitleaks_config`). Verified end-to-end against gitleaks 8.x: a secret in
  `.venv/` is skipped, an identical one in source is still reported.
- **Inventory phase failed with "database is locked" on large source trees.** The directory walk registered every file
  inside one long-held write transaction and emitted per-batch progress/heartbeat updates on a *separate* connection,
  which then blocked on that transaction's write lock and, after the 60 s busy-timeout, failed with
  `sqlite3.OperationalError: database is locked` (seen as "registered N files" errors on the Analysis-progress page for
  runs of several thousand files, especially on Windows). The walk now commits each file batch in its own short
  transaction, so the write lock is released between batches and progress/heartbeat writes (and the dashboard) no longer
  contend. Resume stays correct: a completion marker (`outputs/inventory_walk_complete`) distinguishes a finished walk
  from one interrupted part-way, and an interrupted walk's partial rows are discarded and re-registered rather than
  skipped (`cia/inventory/phase.py:_walk_directory`).
- **Dashboard: element drill-down rendered blank on a package larger than the view cap (Dynamics 365 F&O).** For a
  package with more elements than the node cap (e.g. Ledger), the element graph could emit a reference whose source
  element had been capped out, which made the browser graph throw and render nothing. The builder now only connects two
  elements that are both shown, and when a package is over the cap it keeps the most-connected elements and the ones
  that carry findings (rather than an arbitrary slice), with the count shown as "N of total". The front-end also drops
  any dangling edge defensively so one bad edge can never blank the whole graph.

### Added
- **Dashboard: impact hotspots & cross-package blast radius on the Dependency Map (Dynamics 365 F&O).** A new
  **Impact hotspots & blast radius** section turns the map into a change-planning aid that works across the whole run,
  not a single package. **Dependency hotspots** ranks the archive's elements by fan-in — how many artifacts declare a
  reference to them — surfacing the hubs whose change reaches the widest. Selecting a hotspot (or typing any element
  name) traces its **blast radius**: every artifact that depends on it directly or transitively (reverse reachability
  over `D365Reference`), grouped by package, with the business processes and integrations the impact set touches and a
  static-risk rollup — the "if I change this, what do I need to retest?" view. New endpoints
  `GET /runs/{run_id}/d365/hotspots` and `GET /runs/{run_id}/d365/blast-radius?element=...`
  (`cia/d365/graph.py:build_dependency_hotspots`, `build_blast_radius`). Honesty mirrors the rest of the map:
  references are *declared* (not a runtime call graph), impact means "may be affected", the set is matched by element
  name (over-approximates on name collisions), and risk is a static indicator, not a verified count. Builder and route
  tests; the hotspots table and the blast-radius render were exercised end-to-end against a live dashboard in an
  offline Playwright harness.
- **Dashboard: element-level drill-down on the Dependency Map (Dynamics 365 F&O).** Selecting a package now offers
  **Drill into elements**, which opens the same kind of interactive graph one level down — the metadata elements inside
  that package (`D365Element`) and the cross-references declared between them (`D365Reference`) — with the same
  impact-on-click and per-node risk ring, a diamond for extension elements and a dashed edge to an element outside the
  package. The view is deliberately scoped to one package (the whole run would be thousands of elements), so you can
  trace impact from a package down to the specific table or class that carries a finding without the graph becoming
  unreadable. New `GET /runs/{run_id}/d365/graph/elements?package=...` endpoint
  (`cia/d365/graph.py:build_element_graph`); same honesty as the package map (declared references, "may be affected",
  static risk indicator). Builder and route tests; the element impact/risk interaction was exercised in an offline
  Playwright harness.
- **Dashboard: business-process risk projection on the Dependency Map (Dynamics 365 F&O).** Below the interactive
  graph, a new **Business-process risk** section projects CIA's existing static D365 findings onto the ERP business
  processes the run already maps (`D365BusinessProcess`): each process shows how many of its components carry findings
  and at what severity, with the risky components — and the rules that flagged them — listed by role, so a reader can
  see for example that a *posting* class of Procure-to-Pay carries a finding. It is a pure join of two things already
  in the run (the process→component mapping and the findings); it maps nothing new and adds no detector. Honesty is
  carried through: the process→component mapping is an evidence-based inference to confirm with functional experts, the
  finding→component link is by artifact name (it can miss a renamed artifact or over-match a shared name), and a
  component shown with no finding means "no static indicator found", not that it is safe. New
  `GET /runs/{run_id}/d365/process-risk` endpoint (`cia/d365/graph.py:build_process_risk`), rendered on the Dependency
  Map page, with builder and route tests.
- **Dashboard: interactive Dependency & Impact Map for Dynamics 365 F&O.** A new **Dependency Map** tab draws the
  run's D365 deployment packages and the dependencies declared between them as an interactive graph (pan/zoom,
  fully offline — Cytoscape.js is vendored, no CDN). It answers four questions on one canvas: **dependencies**
  (arrows between packages), **impact** (click a package to highlight — forward — what it pulls in, — reverse —
  what a change there could affect, or both, with the connected set listed in a side panel), **Microsoft vs custom**
  (node colour separates custom packages from the Microsoft/standard baseline and from referenced-but-external
  packages, with a *Custom only* filter), and **risk** (a red ring and a *Risk only* filter mark packages carrying
  static findings). It reuses data CIA already has — `D365Model.is_customization`, the declared package references,
  and the existing static diagnostics — and computes no new classification. Honesty is built in: the view states
  that dependencies are *declared* (not a runtime call graph), that an impact set means a package *may* be affected
  (not proof), and that the risk ring reflects static findings (not a verified vulnerability count). New
  `GET /runs/{run_id}/d365/graph` endpoint (`cia/d365/graph.py`), a dedicated page, and tests; the backend returns
  a graceful "not available" when a run has no D365 content.
- **Dashboard: wide diagrams are now readable and zoomable.** On the project page, database (ERD) and
  architecture diagrams are drawn at their real size inside a scrollable box instead of being shrunk to the
  panel width (which made a large schema an unreadable strip). Each diagram gains **Open full size** (opens the
  rendered vector SVG in a new tab, where the browser zooms it crisply) and **Download SVG** (saves the vector
  file to open in any viewer). The diagram was always a vector SVG; it was being scaled down to fit — now it
  keeps its intrinsic size and the box scrolls. Frontend only (`app.js` + `cia.css`); no API or server change.
- **Dashboard: a default start folder for the folder browser.** On the Home page's folder browser, a new
  **★ Set as default** button pins the folder currently shown so the browser opens there every time — handy when
  your archives live on a drive other than `C:` and you no longer want to navigate to them on every run. A
  **Clear default** button forgets it. The default is stored per-browser (localStorage) on the machine running
  CIA; if the saved folder is gone, the browser falls back to your home folder. Frontend only (`home.html` +
  `app.js`); no API or server change.
- **External measurement of the X++ security detectors on real third-party code** — a new honest
  cross-check (`docs/EXTERNAL_MEASUREMENT.md`, reproduce with `scripts/measure_external_xpp.py`) running
  the production `find_xpp_security` aggregate over ~95.9 KLOC of genuine Dynamics 365 F&O / AX X++ (628
  `.xpp` files across eight public repositories), with every hit manually triaged. Headline: zero false
  pattern matches and zero crashes on real code; 49 hits (0.51/KLOC), dominated by PRIVASSERT's idiomatic
  ClrInterop asserts — faithful detections but mostly candidates-to-review, consistent with how the docs
  already classify that heuristic. Recall is not measurable on unlabelled real code; the doc says so
  plainly and records the corpus bias. Linked from `docs/BENCHMARK.md`.

### Changed
- **Docs & one-pager: positioning retuned to "a complement, not a competitor" — humble and professional.**
  Across `README.md`, `MARKETING.md`, `docs/LIMITATIONS.md`, `docs/D365_POSITIONING.md`, `docs/PRICING.md`,
  `docs/ROADMAP.md` and `docs/BENCHMARK.md`, boastful competitive language ("moat", "wedge", "no real
  competitor", "spearhead", "قاتل للمنافسة", "competitors don't have") was replaced with a consistent,
  understated message: CIA is a local-first, first-pass layer that works *alongside* established SAST/DAST
  tools, the Microsoft X++ compiler, pentests and human review — never a replacement for them, never a claim to
  beat them. Factual gap statements (mainstream SAST doesn't parse X++) are kept but framed as a gap CIA fills,
  not a contest it wins. New "Where CIA fits (and where it doesn't)" sections in `README.md` and
  `LIMITATIONS.md`, and a "CIA بيكمّل، مش بينافس" block in the one-pager. No product behaviour changed.
- **X++ query-range-injection detector now follows a multi-hop data-flow chain (fewer false negatives)** —
  `XPP-SEC-QRANGE` (CWE-89) flags user input placed into a `QueryBuildRange.value(...)` without the escaping
  helpers `queryValue()` / `SysQuery::value()`. It previously resolved the range argument through a single
  assignment; it now traces it transitively through intermediate locals, so input laundered across several lines
  (`raw = _args.parm(); f = raw; qbr.value(f)`) is caught. The walk has a visited guard (reference cycles
  terminate) and a hop cap, and keeps the escaping helpers as a short-circuit so a value neutralised anywhere
  along the chain, or a literal laundered through locals, stays unflagged — no new false positives. Benchmark
  corpus at 389 labelled cases (the `query_injection` category gained a laundered-input vulnerable and a
  laundered-then-escaped safe case); overall precision/recall stay 100%. (`cia/d365/rules.py`;
  `tests/test_d365_xpp_cmd_path.py`, `cia/benchmark/corpus/xpp/injections.xpp`.)
- **X++ weak-crypto and hard-coded-key detectors now resolve a value held in a variable (fewer false
  negatives)** — `XPP-SEC-WEAKCRYPTO` (CWE-327/328) flagged a broken algorithm named as a literal; it now also
  resolves an algorithm name passed to `CryptoConfig::CreateFromName` / `Create` through a local
  (`str algo = "MD5"; …CreateFromName(algo)`), gated on the known-weak-name set so a strong (SHA-256, AES) or
  unrelated name is not flagged. `XPP-SEC-CRYPTOKEY` (CWE-321) flagged literal key material on the cipher-setter
  line; it now also resolves a `set_Key` / `set_IV` variable to its nearest assignment, so key bytes built from a
  literal into a local (`var key = Encoding::get_UTF8().GetBytes("..."); aes.set_Key(key);`) are caught — a shape
  the generic secrets scanner misses, since it classifies a literal as a crypto key only when the `set_` sink is
  on the same line. A key/IV variable resolving to a vault lookup, a secure RNG, a placeholder or an empty literal
  is not flagged — no new false positives. Benchmark corpus at 387 labelled cases (`insecure_crypto` and
  `hardcoded_crypto_key` each gained a via-local vulnerable and a via-local safe case); overall precision/recall
  stay 100%. (`cia/d365/rules.py`; `tests/test_d365_xpp_cmd_path.py`, `cia/benchmark/corpus/xpp/injections.xpp`.)
- **X++ hard-coded-credential detector now catches a password held in a variable (fewer false negatives)** —
  `XPP-SEC-HARDCRED` (CWE-798) flagged a literal passed straight to a .NET credential sink
  (`set_Password("...")` / `new NetworkCredential(user, "...")`); it now also resolves a bare-variable password
  argument to its nearest assignment, so `str v = "...";` … `cred.set_Password(v);` is caught. This adds the
  sink-side signal the generic secrets scanner misses when the local is innocuously named (that scanner flags a
  secret-*named* `pwd = "..."` assignment, so `str v = "..."` slips past it). A variable resolving to a
  credential-store lookup, another variable, an empty string or a `<placeholder>` / `${template}` is not flagged —
  no new false positives. Benchmark corpus at 383 labelled cases (the `hardcoded_secret` category gained a
  via-local vulnerable case and a via-local-from-store safe case); overall precision/recall stay 100%.
  (`cia/d365/rules.py`; `tests/test_d365_xpp_cmd_path.py`, `cia/benchmark/corpus/xpp/injections.xpp`.)
- **X++ unsafe-reflection detector now follows a multi-hop data-flow chain (fewer false negatives)** —
  `XPP-SEC-REFLECT` (CWE-470) flags a `SysDictClass` / `DictClass` whose class id is chosen by user input. It
  previously resolved the class-id argument through a single assignment; it now traces it transitively through
  intermediate locals and wrapper calls, so input laundered across several lines
  (`name = _args.parm();` … `classId = className2Id(name);` … `new SysDictClass(classId)`) is still caught. The
  walk has a visited guard (reference cycles terminate) and a hop cap. A compile-time `classNum()` literal copied
  through locals, and a class id from a record's type (`classIdGet(record)`), reach no source and stay unflagged —
  no new false positives. Benchmark corpus at 381 labelled cases (the `unsafe_reflection` category gained a
  laundered-input vulnerable case and a laundered-literal safe case); overall precision/recall stay 100%.
  (`cia/d365/rules.py`; `tests/test_d365_xpp_cmd_path.py`, `cia/benchmark/corpus/xpp/injections.xpp`.)
- **X++ direct-SQL detector now catches a handed-in connection (fewer false negatives)** — `XPP-SEC-DIRECTSQL`
  (CWE-285) already flagged `new Connection()` / `new UserConnection()`; it now also flags, across lines within a
  brace scope, `<conn>.createStatement()` on a connection whose declared type is `Connection` / `UserConnection`
  but that arrives as a method parameter, a field, or a local declared without `new` here — the direct-ADO AOS
  bypass the instantiation check alone missed. A connection built with `new …Connection()` in scope is already
  flagged at that line, so its `createStatement` is suppressed (no double count), and `OdbcConnection` (an external
  DB) stays excluded whether built with `new` or handed in. Benchmark corpus at 379 labelled cases (the
  `direct_sql` category gained a handed-in vulnerable case and a handed-in-OdbcConnection safe case); overall
  precision/recall stay 100%. (`cia/d365/rules.py`; `tests/test_d365_xpp_cmd_path.py`,
  `cia/benchmark/corpus/xpp/injections.xpp`.)
- **X++ privilege-assertion and exception-exposure detectors now reason across lines (fewer false negatives)** —
  `XPP-SEC-PRIVASSERT` (CWE-250) now also flags a Code Access Security permission built into a local and asserted
  on a later line (`perm = new SqlStatementExecutePermission(...);` … `perm.assert();`), and `XPP-SEC-EXCEXPOSE`
  (CWE-209) now also flags an exception stack trace / `ToString()` captured into a local and written to a
  user-facing log later (`str d = ex.getStackTrace();` … `error(d);`), in addition to the original same-line
  forms. Each tracks the local only within its brace scope, so a same-named local reused in another method is not
  matched — no new false positives. The `revertAssert()` / `.demand()` and message-only (`get_Message()`) safe
  counterparts are still not flagged. Benchmark corpus at 377 labelled cases (the `unnecessary_privilege` and
  `error_exposure` categories each gained a cross-line vulnerable + safe case); overall precision/recall stay 100%.
  (`cia/d365/rules.py`; `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`,
  `cia/benchmark/corpus/xpp/injections.xpp`.)
- **Architecture diagrams (.drawio) redesigned for clarity** — the `CIA_Architecture_<RUN>.drawio` pages now read as
  professional diagrams in diagrams.net: **ERDs render as proper entity tables** (a coloured header bar + one row per
  column, primary keys marked) joined by **crow's-foot** foreign-key edges; every box is **sized to its content** with
  **wrap-aware height** (no more huge near-empty boxes or clipped text — the old fixed ~13in ERD/DFD box floor is
  gone); the **DFD collapses database-access libraries** (JdbcTemplate, SQLAlchemy, ADO.NET, `sqlite3.connect`, "raw
  SQL", repository classes) into a single logical database and names a real engine (SQLite, SQL Server, PostgreSQL, …)
  when identifiable, instead of drawing one noisy cylinder per access mechanism; and each page gains a **title banner
  and a short legend**, with the canvas cropped tight to the content so it opens at a sensible zoom. A table whose
  columns the parser could not recover is labelled `(columns not detected)` rather than drawn as an empty box.
  (`cia/reporting/drawio.py`; new coverage in `tests/test_reporting.py`.)
- **D365 tables now carry their columns into the ERD** — the per-file D365 analyzer previously stored only a field
  *count* on each `db_table` component, so AxTable entities drew as empty boxes (or `(columns not detected)`). It now
  emits the real column list (`<field> : <type>`, using the X++ Extended Data Type / enum when present) and marks the
  business-key fields — the index named by `PrimaryIndex`/`ReplacementKey`, else the first alternate-key index — so the
  ERD renders D365 entities with their fields and PK, and the DOCX/XLSX/PDF "DB tables" sections list them too. Metadata
  only — never the SQL/DB engine. (`cia/d365/xpp_analyzer.py`; coverage in
  `tests/test_d365_tables_and_support_files.py`.)

### Added
- **X++ / Dynamics 365 F&O insecure-temporary-file detection (roadmap: "unrivalled" X++ security slice)** — adds
  one more X++ security family, taking the X++ security layer to twenty-seven families: `XPP-SEC-TEMPFILE`
  (**CWE-377**) for a temporary file created with a predictable name (`System.IO.Path::GetTempFileName()`, which
  returns a predictably-named file with a creation/use race) or in a fixed, world-writable location (a hard-coded
  `C:\Temp\...` / `C:\Windows\Temp\...` / `/tmp/...` path literal an attacker can predict and pre-create). A
  single-line, comment/string-aware *pattern* candidate; a cryptographically random name
  (`System.IO.Path::GetRandomFileName()`), a per-user / configured directory, and a commented-out path are not
  flagged. No existing detector covered CWE-377, so it is additive. Corpus at 373 labelled cases (33 categories);
  the new category and overall precision 100% / recall 100%. Unit tests, benchmark assertions, coverage, and the
  D365/benchmark/limitations/positioning/coverage docs and MARKETING/ROADMAP updated. (`cia/d365/rules.py`,
  `cia/d365/phase.py`, `cia/coverage/reference.py`, `cia/benchmark/corpus/xpp/injections.xpp`;
  `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`.)
- **X++ / Dynamics 365 F&O missing-authorization-on-entry-point detection (roadmap: "unrivalled" X++ security
  slice)** — adds one more X++ security family, taking the X++ security layer to twenty-six families:
  `XPP-SEC-ENTRYAUTH` (**CWE-862**) for a client-callable entry point (a service operation, or a method reached
  through a menu item / AIF / OData) annotated `[SysEntryPointAttribute(false)]`, which turns off the automatic
  server-side authorization (customized-permission) check that D365 would otherwise run. A single-line *pattern*
  candidate; `[SysEntryPointAttribute(true)]` (the default), a method with no attribute, and a commented-out
  attribute are not flagged. No existing detector covered this (the security graph's role→privilege→entry-point
  data is metadata, not an X++ code check), so it is additive. Corpus at 367 labelled cases (32 categories);
  the new category and overall precision 100% / recall 100%. Unit tests, benchmark assertions, coverage, and the
  D365/benchmark/limitations/positioning/coverage docs and MARKETING/ROADMAP updated. (`cia/d365/rules.py`,
  `cia/d365/phase.py`, `cia/coverage/reference.py`, `cia/benchmark/corpus/xpp/injections.xpp`;
  `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`.)
- **X++ / Dynamics 365 F&O format-string, dangerous-privilege-assertion and exception-exposure detection
  (roadmap: "unrivalled" X++ security slice)** — adds three more X++ security families, taking the X++ security
  layer to twenty-five families: `XPP-SEC-FORMATSTR` (**CWE-134**) for a user-input value used as the *format
  string* (first argument) of `strFmt()` / `String::Format()` — a data-flow family reusing the injection machinery
  (only the first argument is scanned, so input passed as a format *argument*, `strFmt("%1", value)`, the correct
  usage, is not flagged), **data-flow** when a user-input getter feeds (or is passed directly as) the format, else
  a **pattern**; `XPP-SEC-PRIVASSERT` (**CWE-250**) for a Code Access Security permission
  (`SqlStatementExecutePermission` / `InteropPermission` / `FileIOPermission` / …) elevated with `.assert()` on the
  same statement, running the following code beyond the caller's rights — a single-line *pattern* candidate
  (`revertAssert()` / `.demand()` and an assert whose permission is built on an earlier line are not flagged;
  distinct from the `skipAOSValidation` best-practice rule `XPP-BP-002`); and `XPP-SEC-EXCEXPOSE` (**CWE-209**) for
  an exception stack trace / `ToString()` written to a user-facing log sink (`info` / `warning` / `error` /
  `checkFailed`, `infolog.add`), a single-line *pattern* (logging only the message `get_Message()`, a static text,
  or the developer-only `Debug::printDebug` sink is not flagged). The generic `format_string` rule is C/C++-only
  and the generic CWE-209 rules are config/ASP.NET/PHP-only, so all three X++ code-level detectors are additive,
  not duplicates. Corpus at 361 labelled cases (31 categories); each new category and overall precision 100% /
  recall 100%. Unit tests, benchmark assertions, coverage, and the D365/benchmark/limitations/positioning/coverage
  docs and MARKETING/ROADMAP updated. (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/coverage/reference.py`,
  `cia/benchmark/corpus/xpp/injections.xpp`; `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`.)
- **X++ / Dynamics 365 F&O log-injection, hard-coded-cryptographic-key and sensitive-data-in-logs detection
  (roadmap: "unrivalled" X++ security slice)** — adds three more X++ security families, taking the X++ security
  layer to twenty-two families: `XPP-SEC-LOGINJECT` (**CWE-117**) for user input written to a log sink
  (`info` / `warning` / `error` / `checkFailed`, `infolog.add`, `Debug::printDebug`) without neutralising CR/LF —
  a data-flow family reusing the injection machinery (with `all_args`, since the message is often the second
  argument of `infolog.add(enum, msg)`), **data-flow** when a user-input getter feeds (or is passed directly as)
  the message else a **pattern**; `XPP-SEC-CRYPTOKEY` (**CWE-321**) for a literal key / IV / salt (`GetBytes("…")`
  or a literal KDF argument) handed to a .NET cipher key/IV setter (`set_Key` / `set_IV`) or a `Rfc2898DeriveBytes`
  / `PasswordDeriveBytes` KDF — a **pattern** family distinct from the credential family (CWE-798, a password to a
  credential sink) and the algorithm family (CWE-327, a broken algorithm); and `XPP-SEC-LOGLEAK` (**CWE-532**) for a
  secret-looking value (password / token / connection string / key) written to a log sink — a **pattern**
  (name-based) family. The generic CWE-321 / CWE-532 rules are committed-*file* classifiers (a file named like a
  private key; a shell-history file), never X++ code, so all three are additive. Wired into `find_xpp_security`,
  the D365 phase (three new diagnostics) and the coverage matrix (`cia-d365-xpp` now also maps CWE-117 / CWE-321 /
  CWE-532; `CWE_NAMES` gains CWE-117). Three new benchmark categories (`log_injection` / `hardcoded_crypto_key` /
  `sensitive_log`); corpus at 343 labelled cases (29 categories), each new category and overall precision 100% /
  recall 100%, 0 unmatched. Unit tests, benchmark assertions and docs updated. (`cia/d365/rules.py`,
  `cia/d365/phase.py`, `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O XPath-injection, open-redirect and e-mail/SMTP-header-injection detection (roadmap:
  "unrivalled" X++ security slice)** — adds three more X++ dynamic-code injection families (the eighth, ninth and
  tenth): `XPP-SEC-XPATH` (**CWE-643**) for an XPath expression built from input reaching `SelectNodes()` /
  `SelectSingleNode()` on the `System.Xml` surface; `XPP-SEC-REDIRECT` (**CWE-601**) for a redirect target reaching
  `Response.Redirect()` / `set_RedirectLocation()`; and `XPP-SEC-MAILHEADER` (**CWE-93**) for input placed into an
  e-mail header (`SysMailerMessageBuilder` `addTo` / `addCc` / `addBcc` / `setSubject` / `setFrom` / `setReplyTo`,
  or a `.NET` `MailMessage` header setter). All three reuse the injection data-flow machinery: a value fed by (or
  passed directly as) a known user-input getter (form control, dialog, args, request) is a **data-flow** (tainted,
  scored) hit; a dynamically built but non-input value is a **pattern** hit (reported, not scored); a static /
  non-input / allow-listed value is not flagged. No generic rule covers any of the three, so they are additive.
  Wired into `find_xpp_security` via `_XPP_INJECTION_SPECS`, the D365 phase (`XPP-SEC-XPATH` / `-REDIRECT` /
  `-MAILHEADER` diagnostics) and the coverage matrix (`cia-d365-xpp` now also maps CWE-643 / CWE-601 / CWE-93, with
  three new benchmark categories `xpath_injection` / `open_redirect` / `email_injection`). Corpus at 325 labelled
  cases (26 categories); each new category and overall precision 100% / recall 100%. Unit tests, benchmark
  assertions and docs updated (19 families). (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/coverage/reference.py`,
  corpus + tests.)
- **X++ / Dynamics 365 F&O cross-site-scripting detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-XSS` (**CWE-79**), a seventh X++ dynamic-code injection family. X++ renders HTML through a
  `FormHtmlControl` / `HtmlControl` setter (`setHtml` / `set_Html` / `set_InnerHtml`) or a raw `Response.Write`, so
  user input written to one of those without HTML-encoding is an XSS candidate. It reuses the injection data-flow
  machinery: a value fed by (or passed directly as) a known user-input getter (form control, dialog, args, request)
  is a **data-flow** (tainted, scored) hit; a dynamically built but non-input value is a **pattern** hit (reported,
  not scored); static / non-input HTML is not flagged. The generic `xss` rules are scoped to JS / C# / PHP /
  Python / template languages (not X++), so the X++ cases are additive. Wired into `find_xpp_security` via
  `_XPP_INJECTION_SPECS`, the D365 phase (`XPP-SEC-XSS` diagnostic) and the coverage matrix (`cia-d365-xpp` now also
  maps CWE-79; the first X++ contribution to the existing `xss` benchmark category). Corpus at 307 labelled cases
  (23 categories); `xss` and overall both precision 100% / recall 100%. Unit tests, a benchmark assertion and docs
  updated (16 families). (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O LDAP/AD-injection detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-LDAP` (**CWE-90**), a sixth X++ dynamic-code injection family. X++ reaches Active Directory through the
  .NET `System.DirectoryServices` surface, so a search filter built by concatenating / `strFmt`-ing user input into
  a `DirectorySearcher` (the constructor, or the `set_Filter(...)` setter) is an LDAP-injection candidate. It reuses
  the same data-flow machinery as the other injection families: a filter fed by a known user-input getter (form
  control, dialog, args, request) is a **data-flow** (tainted, scored) hit; a dynamically built filter with no such
  source is a **pattern** hit (reported, not scored); a static or non-input filter is not flagged. There is no LDAP
  rule in the generic scanner at all, so it is additive. Wired into `find_xpp_security` via `_XPP_INJECTION_SPECS`,
  the D365 phase (`XPP-SEC-LDAP` diagnostic) and the coverage matrix (`cia-d365-xpp` now also maps CWE-90, a new
  `ldap_injection` benchmark category). Corpus at 301 labelled cases (23 categories); `ldap_injection` and overall
  both precision 100% / recall 100%. Unit tests, a benchmark assertion and docs updated (15 families).
  (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O insecure-randomness detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-WEAKRAND` (**CWE-338**). X++ reaches two predictable, clock-seeded generators — the .NET `System.Random`
  and the native X++ `RandomGenerate` class — and the generic weak-random rule is scoped to `CODE` (which does not
  include X++), so it never runs here; this detector is additive. Like that rule it is a **pattern** detector that
  fires only when a weak-PRNG sink shares a statement with a security-value keyword (token / secret / password /
  salt / nonce / otp / session / ...), keeping it off benign randomness (sampling, jitter, test data); a line that
  also names a CSPRNG (`RandomNumberGenerator` / `RNGCryptoServiceProvider` / `SecureRandom`) is suppressed. Wired
  into `find_xpp_security`, the D365 phase (`XPP-SEC-WEAKRAND` diagnostic) and the coverage matrix (`cia-d365-xpp`
  now also maps CWE-338). Reuses the existing `insecure_crypto` benchmark category (now spanning weak crypto and
  weak PRNG); corpus at 295 labelled cases, `insecure_crypto` and overall both precision 100% / recall 100%. Unit
  tests, a benchmark assertion and docs updated (14 families). (`cia/d365/rules.py`, `cia/d365/phase.py`,
  `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O hard-coded-credential detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-HARDCRED` (**CWE-798**). CIA's generic secrets scanner already flags connection strings and
  `password = "..."` assignments and runs on `.xpp` too, so this detector deliberately covers only the gap it
  misses: a password string literal passed to a .NET credential sink X++ reaches — a `set_Password("...")` setter
  or a `new NetworkCredential(user, "...")`. A **pattern** candidate (the literal is the risk); a variable, a
  credential-store lookup, an empty string or a `<placeholder>` / `${...}` template is not flagged. Adding the
  `hardcoded_secret` benchmark category surfaced a pre-existing true positive the generic scanner already reports
  on a broken-auth corpus line (`auth_authz.py`), now labelled with a second marker so it scores as a TP; corpus
  at 289 labelled cases, `hardcoded_secret` and overall both precision 100% / recall 100%. Wired into
  `find_xpp_security`, the D365 phase (`XPP-SEC-HARDCRED` diagnostic) and the coverage matrix (`cia-d365-xpp` now
  also maps CWE-798). Unit tests, a benchmark assertion and docs updated (13 families). (`cia/d365/rules.py`,
  `cia/d365/phase.py`, `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O weak-cryptography detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-WEAKCRYPTO` (**CWE-327 / CWE-328**). X++ reaches the .NET crypto classes, so a cryptographically broken
  hash (`MD5`, `SHA-1`, `RIPEMD`), a weak cipher (`DES`, `3DES`, `RC2`, `RC4`) or `ECB` mode is reachable by naming
  the algorithm. The detector flags a `new <provider>()` of a weak provider class, a `<algo>::Create()` factory, a
  `CryptoConfig::CreateFromName("...")` string, or `CipherMode::ECB`, as a **pattern** candidate (the algorithm is
  the risk, independent of data flow); strong algorithms (`SHA-256`+/SHA-3, `AES`) and modes (`CBC`/`GCM`/`CTR`)
  are deliberately not flagged. Comments are stripped but string literals are kept so the `CreateFromName` name
  matches, and a weak-algorithm name that only appears in an unrelated string (a log message) is not flagged. The
  generic `insecure_crypto` pattern rules are scoped to `CODE` (which does not include X++), so this X++ detector
  is additive, not a duplicate; it reuses the existing `insecure_crypto` benchmark category (now covering X++,
  precision 100% / recall 100%; corpus at 282 labelled cases, overall still 100%). Wired into `find_xpp_security`,
  the D365 phase (`XPP-SEC-WEAKCRYPTO` diagnostic) and the coverage matrix (`cia-d365-xpp` now also maps CWE-327 /
  CWE-328). Unit tests, benchmark assertion and docs updated (12 families). (`cia/d365/rules.py`,
  `cia/d365/phase.py`, `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O insecure-deserialization detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-DESER` (**CWE-502**). X++ reaches the .NET type-reconstructing formatters, which rebuild whatever types
  a payload records: deserializing attacker-influenced data with one allows object injection / code execution via
  gadget chains. The detector flags a `.Deserialize()` / `.ReadObject()` call on `BinaryFormatter`,
  `NetDataContractSerializer`, `SoapFormatter`, `LosFormatter` or `ObjectStateFormatter` — called inline on
  `new <formatter>(...)` or through a variable whose nearest preceding declaration is one of them — as a **pattern**
  candidate (the formatter is unsafe by design, so the hit does not depend on proving the data is tainted). A
  type-bound deserializer (`DataContractSerializer` / `XmlSerializer` with a fixed type) is deliberately not
  flagged, the same native-vs-type-bound line the C# deserialization cases already draw; resolving the receiver to
  its nearest preceding declaration keeps the check element-local, so the same variable name reused with different
  types across two methods is scored correctly. Wired into `find_xpp_security`, the D365 phase (`XPP-SEC-DESER`
  diagnostic), the coverage matrix (`cia-d365-xpp` now also maps CWE-502) and the benchmark (the existing
  `deserialization` category, now covering X++, scores precision 100% / recall 100%; corpus at 274 labelled cases).
  (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/coverage/reference.py`, corpus + tests.)
- **X++ / Dynamics 365 F&O unsafe-reflection detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-REFLECT` (**CWE-470**). X++ reflects through `SysDictClass` / `DictClass`: `new SysDictClass(classId)
  .makeObject()` constructs and runs the logic of whatever class `classId` names. When that id is derived from
  user input — directly, via `className2Id` / `classIdGet` wrapping input, or a nearest-preceding assignment —
  the caller chooses which class runs (object injection / code execution by class name). The detector flags only
  the input-derived case (pure data-flow); a literal `classNum(...)` and a class id taken from an existing
  record's type (`classIdGet(record)`) are deliberately left unflagged so a safe dynamic dispatch over known
  types is not mis-flagged. `find_xpp_security` now aggregates ten families; the full corpus is **270 labelled
  cases across 85 files at 100% precision/recall** (new benchmark category `unsafe_reflection`). (`cia/d365/
  rules.py`, `cia/d365/phase.py`; coverage catalogue `cia/coverage/reference.py`; tests in
  `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`; docs in `BENCHMARK.md`, `LIMITATIONS.md`,
  `D365_FO.md`, `D365_POSITIONING.md`, `ROADMAP.md`, `COVERAGE.md`, `MARKETING.md`.)
- **X++ / Dynamics 365 F&O direct-SQL / AOS-security-bypass detection (roadmap: "unrivalled" X++ security
  slice)** — adds `XPP-SEC-DIRECTSQL` (**CWE-285**). The kernel `Connection` / `UserConnection` classes open a
  direct ADO connection to the AX database, so the AOS data-security layer — table and field permissions,
  record-level / extensible data security (XDS/RLS) and company (`DataAreaId`) partitioning — is bypassed
  entirely. This is a *pattern* candidate, not taint: even a parameterised, injection-safe statement still
  bypasses the security layer, so any such connection is flagged for review. The detector leaves the typed query
  API (`new Query` / `QueryRun`) alone and does not flag `OdbcConnection` (an *external* database, outside the
  AOS model). `find_xpp_security` now aggregates nine families; the full corpus is **266 labelled cases across
  85 files at 100% precision/recall** (new benchmark category `direct_sql`; the labelled `safeSqlLiteral` case
  shows a statement that is injection-safe yet still a direct-SQL candidate). (`cia/d365/rules.py`,
  `cia/d365/phase.py`; coverage catalogue `cia/coverage/reference.py`; tests in `tests/test_d365_xpp_cmd_path.py`,
  `tests/test_benchmark.py`; docs in `BENCHMARK.md`, `LIMITATIONS.md`, `D365_FO.md`, `D365_POSITIONING.md`,
  `ROADMAP.md`, `COVERAGE.md`, `MARKETING.md`.)
- **X++ / Dynamics 365 F&O query range injection detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-QRANGE` (**CWE-89**), closing the "but I used the safe typed query API" gap. In D365 the
  `Query`/`QueryBuildRange`/`QueryFilter` API is Microsoft's recommended alternative to dynamic SQL, but a range
  is only safe when its value is escaped: user input placed straight into `queryBuildRange.value(...)` (on an
  `addRange` / `findOrCreateRange` / `addQueryFilter` result or a declared `QueryBuildRange` variable) lets the
  attacker inject range operators, wildcards and `((...))` expression syntax that widen or rewrite the filter.
  The detector models `queryValue()` / `SysQuery::value()` as the escaping sanitizers (inline or laundered
  through a variable) and `SysQuery::valueUnlimited()` as *not* one; it flags only an input-derived, unescaped
  range value (pure data-flow, high precision) and keeps the X++ escaping global `queryValue()` distinct from the
  HTTP getter `request.queryValue()`. `find_xpp_security` now aggregates eight families; the full corpus is
  **261 labelled cases across 85 files at 100% precision/recall**. (`cia/d365/rules.py`, `cia/d365/phase.py`;
  coverage catalogue `cia/coverage/reference.py`; tests in `tests/test_d365_xpp_cmd_path.py`,
  `tests/test_benchmark.py`; docs in `BENCHMARK.md`, `LIMITATIONS.md`, `D365_FO.md`, `D365_POSITIONING.md`,
  `ROADMAP.md`, `COVERAGE.md`, `MARKETING.md`.)
- **X++ / Dynamics 365 F&O cross-company detection as a security concern (roadmap: "unrivalled" X++ security
  slice)** — adds `XPP-SEC-XCOMPANY` (**CWE-284**), reframing the legal-entity (DataAreaId) isolation boundary as
  a confidentiality concern rather than only a performance one. Flags an unrestricted `crossCompany` select
  (reads across every legal entity the user can see — a *pattern* candidate) and a `changeCompany()` whose target
  derives from a user-input getter (the caller chooses whose company data is touched — a *data-flow* candidate),
  while treating a `crossCompany : <container>` / `dataAreaId` restriction and a literal `changeCompany("USMF")`
  (the existing `XPP-BP-004` hardcoded-company smell) as safe. A dynamic-but-not-input `changeCompany` is left
  unflagged to keep precision high. Every hit is a *candidate* to review against the user's granted companies —
  cross-company access is sometimes authorised — and the existing performance note (`XPP-BP-008`) is unchanged,
  so this is an added lens, not a replacement. `find_xpp_security` now aggregates the five injection families,
  XXE and cross-company; the full corpus is **257 labelled cases across 85 files at 100% precision/recall**.
  (`cia/d365/rules.py`, `cia/d365/phase.py`; coverage catalogue `cia/coverage/reference.py`; tests in
  `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`; docs in `BENCHMARK.md`, `LIMITATIONS.md`,
  `D365_POSITIONING.md`.)
- **X++ / Dynamics 365 F&O unsafe-XML (XXE) detection (roadmap: "unrivalled" X++ security slice)** — adds
  `XPP-SEC-XXE` (**CWE-611**): an XML reader or document configured to resolve DTDs / external entities —
  `DtdProcessing` set to `Parse` (setter or property assignment) or a non-null `XmlResolver` — is flagged, while
  the hardened forms (`DtdProcessing::Prohibit`/`Ignore`, `XmlResolver = null`) are not. Unlike the injection
  sinks this is a *configuration* check, not data-flow, so the hit carries `basis = pattern` and a new
  `tainted`/`detection` split in the X++ finder keeps it countable without pretending it was traced from a
  source; an `==` comparison and a bare property read are deliberately not flagged. A new `find_xpp_security`
  aggregates the five injection families plus XXE for the D365 phase and the benchmark. The X++ corpus gains XXE
  cases; the full corpus is now **253 labelled cases across 85 files at 100% precision/recall**.
  (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/benchmark/harness.py`; coverage catalogue
  `cia/coverage/reference.py`; tests in `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`; docs in
  `BENCHMARK.md`, `LIMITATIONS.md`, `D365_POSITIONING.md`.)
- **X++ / Dynamics 365 F&O SSRF taint + string-aware comment stripping (roadmap: "unrivalled" X++ security
  slice)** — adds a fifth X++ injection sink family: a URL built from, or passed directly as, user input reaching
  `System.Net.WebRequest::Create`, a `WebClient` download/upload method (`DownloadString`/`DownloadData`/...) or an
  `HttpClient` async method (`GetAsync`/`GetStringAsync`/`PostAsync`/...) — new **CWE-918** rule `XPP-SEC-SSRF`.
  Unlike the other sinks, the taint check also fires when the *whole* URL is a user-input getter with no
  concatenation (the classic SSRF shape), via a new `direct_source` mode in the shared finder. Fixes a real blind
  spot this surfaced: comment stripping was line-based and treated the `//` inside a `http://` string literal as the
  start of a line comment, truncating the rest of the line (and hiding the concatenation); it is now **string-aware**
  (`_blank_xpp_comments`), which also makes `shellExecute` command URLs detectable. The X++ benchmark corpus gains
  SSRF cases; the full corpus is now **249 labelled cases across 85 files at 100% precision/recall**.
  (`cia/d365/rules.py`, `cia/d365/phase.py`; coverage catalogue `cia/coverage/reference.py`; tests in
  `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`; docs in `BENCHMARK.md`, `LIMITATIONS.md`,
  `D365_POSITIONING.md`.)
- **X++ / Dynamics 365 F&O command-injection + path-traversal taint (roadmap: "unrivalled" X++ security slice)** —
  the `d365` phase already flagged dynamically built SQL (`executeQuery`/`executeUpdate`, `XPP-SEC-SQLI`) and X++
  code (`runBuf`/`evalBuf`, `XPP-SEC-EXEC`). It now also flags dynamically built **OS commands** reaching
  `WinAPI`/`WinAPIServer::createProcess`, `shellExecute` or `System.Diagnostics.Process::Start` (new **CWE-78**
  rule `XPP-SEC-CMDI`, all arguments scanned) and **file paths** reaching `TextIo`/`BinaryIo`/`CommaTextIo` or a
  `System.IO` class (new **CWE-22** rule `XPP-SEC-PATH`). The X++ user-input source list grew to cover data-contract
  getters, `HttpContext`/web request, `args().parm*`, OData/query parameters and URL-decode helpers. A finding is
  data-flow (`tainted`, higher confidence) when such a getter feeds the dynamic argument, else a dynamic-code
  pattern. The benchmark harness now scores `.xpp` corpus files against these same shipping detectors
  (`cia/benchmark/corpus/xpp/`); the full corpus is **246 labelled cases across 85 files at 100% precision/recall**.
  Building the corpus fixed a real variable-tracking bug: a bare sink argument resolved against *any* same-named
  assignment in the element, so a safe `executeQuery(sql)` could inherit a dynamic `sql` built in another method of
  the same class — it now uses the assignment nearest *before* the sink (flow order), which also models a later safe
  reassignment. (`cia/d365/rules.py`, `cia/d365/phase.py`, `cia/benchmark/harness.py`; coverage in
  `tests/test_d365_xpp_cmd_path.py`, `tests/test_benchmark.py`; docs in `BENCHMARK.md`, `LIMITATIONS.md`.)
- **C# / .NET insecure-deserialization taint + benchmark corpus (roadmap: C# taint, third slice)** — the C#
  taint engine now tracks request data into native .NET formatters that instantiate arbitrary types
  (`BinaryFormatter`, `SoapFormatter`, `NetDataContractSerializer`, `LosFormatter`, `ObjectStateFormatter`) named
  in the same statement as the deserialize call — a new **CWE-502** data-flow sink (rules
  `CIA-TAINT-CSHARP-DESER` same-file, `CIA-TAINT-CSHARP-XF-DESER` cross-file), both within a file and across files.
  Type-bound deserializers (`JsonConvert.DeserializeObject<T>`, `XmlSerializer(typeof(T))`,
  `JavaScriptSerializer().Deserialize<T>`) are deliberately not treated as data-flow sinks (the configuration-
  dependent cases stay with the `CIA-SEC-DESER-DOTNET` pattern rule). Fixed a shared-parser gap found while
  building this: a C# method whose **return type is `object`** (common for deserializers) was misclassified as a
  type rather than a function, so its body was never scanned — `object` is now treated as a type *reference*, not
  a declaration keyword, for C#/Java/JS/Python. The benchmark corpus gained a C# `deserialization.cs` and a
  `taint_flow.cs` (interpolation SQLi, EF raw vs `FromSqlInterpolated`, path traversal); the labelled corpus is
  now 238 cases across 84 files at precision 100% / recall 100%. Coverage matrix records CWE-502 under the taint
  detector. New unit tests for the sink, the `object`-return parser fix, and the cross-file flow.
- **C# / .NET cross-file (project-level) taint analysis (roadmap: C# taint, second slice)** — extends the
  `cia.security.taint_project` cross-file engine (already serving Java and JS/TS) to C#, following request input
  **across files**: input read in one `.cs` file that is passed into a method defined in another file which
  reaches an injection sink is reported on the caller side (rules `CIA-TAINT-CSHARP-XF-*`, low confidence, scanner
  `cia-taint`, `basis = cross_file_data_flow`). The engine gained a per-language `code_only` hook so the C# group
  uses the interpolation-aware `code_only_cs` (a value inside `$"... {x}"` is followed across files too); Java/JS
  behaviour is unchanged. Wired into `cia/security/phase.py` (`_regex_project_taint`, respecting the
  `analysis.interprocedural_taint` toggle); same-file flows stay per-file (no duplication). Coverage matrix
  (`cia/coverage/reference.py`) now records the taint detector as covering C# (and the reflected-XSS / path CWEs
  the engines actually assert). New unit + end-to-end pipeline tests in `tests/test_security_taint_project.py`.
- **C# / .NET cross-function (same-file) taint analysis (roadmap: C# taint, first slice)** — brings CIA's
  data-flow tracking to C#, the core of the Microsoft/.NET world and of D365 F&O extensions (previously C# was
  pattern-only). A new `cia/security/taint_csharp.py` engine (mirroring `taint_java`, on the regex + brace
  scanner — no Roslyn/parser runs) follows request input — `Request.*` / `Request["x"]` / `HttpContext.Request`
  and ASP.NET Core `[FromQuery]`/`[FromRoute]`/`[FromBody]`/`[FromForm]`/`[FromHeader]` parameters — into SQL
  (ADO.NET `new SqlCommand`/`cmd.CommandText=`, Dapper `Query`/`Execute`, EF Core `FromSqlRaw`/`ExecuteSqlRaw`),
  OS command (`Process.Start`/`ProcessStartInfo`/`psi.Arguments=`), file path (`File.*`/`Directory.*`/`new
  FileStream`), SSRF (`new Uri`/`WebRequest.Create`/`HttpClient.*Async`/`WebClient.Download*`) and reflected XSS
  (`Response.Write`/`Html.Raw`/`new HtmlString`) sinks — intra- and cross-function within a file. Rules
  `CIA-TAINT-CSHARP-*` (same-function, medium confidence) and `CIA-TAINT-CSHARP-IP-*` (cross-function, low);
  `metadata.basis = data_flow` drives the dashboard confidence badge, and the shared categories/CWEs mean
  suggested fixes, SARIF, triage, de-dup and calibration all apply automatically. A C#-aware `code_only_cs`
  understands **string interpolation** (`$"SELECT ... {userInput}"`, the dominant C# SQLi shape) and **verbatim**
  strings (`@"..."`); EF Core's parameterising APIs (`FromSqlInterpolated`/`FromSql`) are treated as safe (only
  the `*Raw` variants are sinks); universal coercion sanitizers (`int.Parse`/`Convert.To*`/`Enum.Parse`/…) and
  category-specific HTML encoders (`HttpUtility.HtmlEncode`/`HtmlEncoder.Default.Encode`/… — XSS sink only) are
  modelled. Honest limits: same-file only (cross-file is a later slice), name-based resolution, expression-bodied
  `=>` members not analysed, un-annotated parameters not treated as sources (favours precision), candidate not
  proof. Wired into `cia/security/scanner.py`; 21 new unit tests (`tests/test_security_taint_csharp.py`).
- **Native Microsoft Visio (`.vsdx`) architecture diagrams** — a new `vsdx` report format emits
  `CIA_Architecture_<RUN>.vsdx` alongside the `.drawio`, built from the same page model (`build_pages`:
  portfolio map + per-project component / ERD / DFD pages). Unlike exporting the diagram to SVG — which
  Visio imports as a single flat picture — this writes a real OPC package of Visio-2012 shapes (rectangles
  with text, right-angle connector lines) in Visio's inch coordinates, so the file opens directly in Visio as
  editable geometry. Relationships are self-contained right-angle connectors routed border-to-border between the
  two entity shapes (horizontal/vertical segments, a horizontal label on a white background), so each line
  visibly joins its boxes and reads cleanly in Visio. Each page is sized to its own content, so the whole
  diagram fits on the page instead of overflowing a fixed 10x10. Shape text is emitted as a single character
  run per shape (one size/style), because Visio renders multi-run text at a broken tiny size. The package
  carries the full part set Visio
  requires to open a file — a `document.xml`
  with the complete default stylesheet set and document sheet, a `windows.xml`, and
  shapes that declare their stylesheet references, object type and geometry — so it loads cleanly in desktop
  Visio rather than being
  rejected as "missing or invalid". Dependency-free (standard-library `zipfile` + hand-written XML; the fixed
  `document.xml`/`windows.xml` parts ship as templates under `cia/reporting/templates/`). Generated by default
  and selectable with `cia report <RUN> --formats vsdx`. New `cia/reporting/vsdx.py` (and `build_pages`
  factored out of `cia/reporting/drawio.py`); coverage in `tests/test_reporting.py`.
- **D365: two more X++ Best-Practice rules** — `XPP-BP-010` (low) flags leftover `print` / `pause` debugging
  statements, and `XPP-BP-011` (medium) flags a hardcoded file-system path (a Windows drive `C:\…` or a UNC
  `\\server\share`; bare POSIX-looking strings are deliberately not flagged, to avoid false positives). The X++
  tokenizer now emits a `debug` statement and a `path` literal kind (`cia/d365/xpp.py`), consumed by `evaluate_code`
  (`cia/d365/rules.py`). Covered by `tests/test_d365_xpp_bp.py` (parser unit + an end-to-end pipeline test). Docs in
  [D365_FO.md](docs/D365_FO.md) §4.
- **Risk board: portfolio risk index over many runs** — a new `GET /api/runs/<RUN>/risk-trend` endpoint and a chart on
  the Portfolio dashboard that plot the portfolio security risk index across every completed run of the same portfolio
  (grouped by the source archive's filename), oldest-first, so a trend over time is visible rather than only the A↔B
  delta of `cia compare`. Each point carries `run_id`, `created_at`, `portfolio_risk_index`, `band`, `total_findings`
  and `is_current`; the current run is always included even before it is marked completed. `risk_trend` in
  `cia/api/routes_data.py`; covered by `tests/test_risk_trend.py` (grouping, isolation between portfolios, current-run
  fallback). Same heuristic as the portfolio risk score; absence of findings is not evidence of security.
- **D365: X++ dynamic-code (code injection) taint — form/dialog/args → `runBuf`/`evalBuf`** — a new `XPP-SEC-EXEC`
  finding (high) for X++ that builds a code string dynamically (concatenation or `strFmt`) and passes it to
  `runBuf` / `evalBuf` (incl. `Global::runBuf`), which compile and execute X++ at runtime. Only the first (code)
  argument is analysed — `runBuf(code, params…)` parameters are ignored — and the finding is **data-flow** when a
  form control, dialog, `args` or request value feeds the code (the "X++ taint to forms" path), otherwise a
  dynamic-code **pattern**. Shares the SQL-injection engine: `find_dynamic_sql` / `find_dynamic_exec` now both call a
  common `_find_dynamic_calls` core (`cia/d365/rules.py`), wired into the `d365` phase next to the SQLi scan. Honest:
  intra-method and text-based, standard models skipped. Covered by `tests/test_d365_xpp_exec.py` (unit + an
  end-to-end pipeline test). Docs in [D365_FO.md](docs/D365_FO.md) §4.
- **Portfolio security risk score + trend over time** — a single, explainable **portfolio risk index** (0-100) with a
  band (low / medium / high / critical), computed by applying the existing per-project security risk heuristic
  (`raw = sum(severity_weight x confidence_factor)`, `index = 100 x (1 - exp(-raw / 25))`) across every security
  finding in the run; any critical finding forces the `critical` band. Returned by `GET /api/runs/<RUN>/portfolio`
  under `risk` (with `projects_at_risk`) and shown as a KPI on the Portfolio dashboard. `cia compare` and the
  comparison report now include a **risk trend**: the index for each run, the delta, and a direction
  (improved / worsened / unchanged), so you can see whether a codebase is getting riskier over time.
  `portfolio_risk` / `risk_band` in `cia/security/phase.py`; covered by `tests/test_portfolio_risk.py` plus extended
  API and compare tests. Honest: a deterministic heuristic, not a prediction, and absence of findings is not evidence
  of security. Docs in [USER_GUIDE.md](docs/USER_GUIDE.md).
- **D365: X++ dynamic-SQL (SQL injection) taint** — a new `XPP-SEC-SQLI` finding (high) for X++ that builds a SQL
  string dynamically (string concatenation or `strFmt`) and passes it to `Statement.executeQuery` / `executeUpdate`.
  The intra-method, text-based analysis runs over the extracted X++ source (CDATA) of custom models: it resolves a
  bare query variable back to its assignment, blanks comments/string literals so only real non-literal concatenation
  trips it, and marks the finding **data-flow** when a known user-input getter (`valueStr()`, `args.parm()`,
  `strFmt(...)` with a web/dialog value, …) feeds the SQL — otherwise a dynamic-SQL **pattern**. `find_dynamic_sql`
  in `cia/d365/rules.py`, wired into the `d365` phase (collected during parsing, emitted after the diagnostics sink is
  built). Honest: it is intra-method and text-based (not the X++ compiler), standard models are skipped, and the
  remediation points at bound parameters. Covered by `tests/test_d365_xpp_sqli.py` (unit positives/negatives + an
  end-to-end pipeline test). Docs in [D365_FO.md](docs/D365_FO.md) §4.
- **D365: OData / data-entity exposure analysis** — a public data entity is exposed over OData (and over DMF when
  `DataManagementEnabled`). CIA now flags a public **custom** entity that **no privilege secures** (`SEC-D365-008`,
  medium — it checks the privileges' `DataEntityPermissions` references, so an entity a privilege already covers is
  not flagged) and a public **writable** entity (`SEC-D365-009`, low — not `IsReadOnly`, an OData create/update/delete
  surface). Honest: only the security metadata present in the archive is considered, and standard Microsoft entities
  are skipped (custom models only). Counts are in `d365_summary.json.odata_exposure`. New
  `evaluate_odata_exposure` in `cia/d365/rules.py`, wired into the `d365` phase; covered by
  `tests/test_d365_odata_exposure.py` (unit + an end-to-end pipeline test where the secured entity is correctly not
  flagged). Docs in [D365_FO.md](docs/D365_FO.md) §4.
- **D365 report: dedicated Segregation-of-Duties section** — the Security Architecture Report (DOCX section 7) now
  has a "Segregation of Duties (data-driven)" subsection: a one-line status (rules evaluated, assigned users,
  role-level / user-level conflict counts, and any users whose roles are not in the archive) plus a focused table of
  the `SEC-D365-006` / `SEC-D365-007` conflicts, with the honest caveat. When no SoD matrix is supplied it says so and
  how to enable it. The generic security table no longer repeats the SoD findings, and the section intro no longer
  flatly claims SoD "was NOT performed" (it points at the subsection). Covered by `tests/test_d365_sod.py`.
- **D365: `cia check-sod` command** — validate the SoD files without running an analysis, mirroring `cia check-rules`
  / `cia check-processes`. It checks the `sod_rules_file` (each rule OK / NOTE for a non-fatal warning / ERROR, with
  SHA-256) and, with `--assignments <csv>` (or the configured `user_role_assignments_file`), the assignments export
  (user/pair counts), exiting non-zero when a file cannot be used; `--show` prints each rule's two sides. The SoD
  config keys are now documented in [CONFIGURATION.md](docs/CONFIGURATION.md) and [D365_FO.md](docs/D365_FO.md) §10.
  Covered by `tests/test_d365_sod.py`.
- **D365: ready dev-machine config example** — [config/cia.d365-dev.example.yaml](config/cia.d365-dev.example.yaml)
  turns on the two D365 capabilities that need the Microsoft dev tooling / standard metadata present locally:
  the Microsoft compiler / Best Practice diagnostics (`xppc`, `allow_compiler_runs: true`) and element-level
  overlayering (`packages_dir` pointing at a PackagesLocalDirectory with the standard models). A partial config —
  every other setting keeps its default — with the safety notes intact (CIA still never downloads the compiler or
  runs sync/deploy). Referenced from [D365_FO.md](docs/D365_FO.md) §5.
- **D365: data-driven Segregation of Duties (SoD)** — two optional declarative inputs turn the name-based SoD
  *candidate* (`SEC-D365-003`) into rule-based conflicts. `d365.sod_rules_file` is a business SoD matrix (pairs of
  conflicting duty/privilege name-pattern groups); `d365.user_role_assignments_file` is a `user,role` CSV export
  (e.g. `SysUserRole`). CIA then reports **`SEC-D365-006`** (a single role grants both sides of a rule) and, with the
  assignments, **`SEC-D365-007`** (a user whose assigned roles *together* grant both sides, even when no single role
  does — roles are expanded through sub-roles and the duties' privileges). Honest by design: results are only as
  complete as the matrix and the metadata present; roles a user holds that are not in the archive are counted, not
  expanded, and the limit is stated on every finding. New module `cia/d365/sod.py`, wired into the `d365` phase
  (load errors surface as run events; counts in `d365_summary.json.sod`); example files
  `config/d365_sod_rules.example.yaml` and `config/d365_user_role_assignments.example.csv`; docs in
  [D365_FO.md](docs/D365_FO.md) §10; covered by `tests/test_d365_sod.py` (loaders, role/user evaluation, and an
  end-to-end pipeline test on the synthetic repo).
- **D365: detect a deployable package and warn (point CIA at model source)** — when the input is a D365 FO
  *deployable package* (a compiled build/deployment artifact, e.g. `AXDeployablePackage_*.zip`) rather than model
  source, the `d365` phase now emits a clear `d365_deployable_package` warning instead of silently finding no X++.
  Such a package holds deployment runbooks (PowerShell), SQL and XML config plus *compiled* model binaries
  (`.netmodule`/`.dll`, only auto-generated `.xpp`) — not the hand-written X++ source CIA analyses. The warning
  names the compiled custom model packages it found and tells the user to supply the model **source** instead
  (a zip of the `PackagesLocalDirectory\<Model>` metadata tree, or a VS / source-control export). Detection keys
  on deployable-package markers (`AXUpdateInstaller.exe`, topology data, `AOSService/Scripts` + `AOSService/Packages`,
  `dynamicsax-*` model packages, compiled binaries); genuine model-source trees carry none of these, so a real
  source export does not trip it. Covered by `tests/test_d365_deployable_package.py`.
- **GTM working doc: D365 F&O positioning (roadmap Horizon 3)** — [docs/D365_POSITIONING.md](docs/D365_POSITIONING.md)
  frames the D365 module as the wedge/moat (no real competitor, understands X++ *and* the AOT metadata,
  local-first so NDA/bank/government buyers can say yes), with the concrete first-conversation outputs
  (extension/upgrade risk, performance, the role→duty→privilege security graph, BP suppressions), the sell motion
  (lead with D365 → sample-report demo → land the add-on → expand), and the honest limits to state up front. Docs
  only, grounded in the real module ([D365_FO.md](docs/D365_FO.md)); README + ROADMAP updated.
- **GTM working doc: pricing & packaging (roadmap Horizon 3)** — [docs/PRICING.md](docs/PRICING.md) drafts the
  tier story (free local CLI / paid dashboard + reports / D365 add-on / consultancy) and the
  "send one project, get a sample report" funnel, grounded in CIA's real capabilities and the measured OWASP
  number. It is an internal planning doc: all prices are owner-set placeholders, local-first is kept as the
  non-negotiable differentiator, and the honesty guardrails (never sold as a pen-test or proof of security) carry
  into the sales story. No product behaviour changes. README doc table + ROADMAP updated.
- **Capability banner: honest graceful degradation for optional scanners (roadmap Horizon 3)** — a new
  `cia capabilities` command, and a one-line banner at the end of every `cia analyze` run, name each optional
  third-party scanner (`osv-scanner`, `trivy`, `semgrep`, `gitleaks`, `checkov`, `syft`), whether it is installed,
  and the **exact coverage CIA falls back to without it** (e.g. "no live SCA database → embedded curated list,
  not a vulnerability database"). A missing tool is now an explained, bounded reduction rather than a silent gap;
  the core scan (CIA's own pattern + data-flow rules) always runs and a clean result is never called proof of
  security. Pure `capability_report()` / `live_sca_available()` in `cia.services.toolcheck` drive both surfaces.
  New [docs/CAPABILITIES.md](docs/CAPABILITIES.md) + README row; 2 new tests; CIA still downloads/installs nothing.
- **GitHub Actions starter workflow for code scanning (roadmap Horizon 2.2)** — a copy-paste
  [`examples/github/cia-code-scan.yml`](examples/github/cia-code-scan.yml) that installs CIA, scans the checkout
  (`cia analyze . --skip-phase reporting`), uploads findings to GitHub **code scanning** as SARIF (so they show on
  the Security tab and inline on PRs), and **fails the build** at a chosen severity (`cia findings --fail-on`). It
  documents new-findings-only gating via a baseline (`cia baseline` + `--baseline`) and `.ciaignore` suppression,
  and least-privilege permissions (`contents: read`, `security-events: write`). `cia findings` gained
  **`--output/-o`** so sarif/json is written to a file with stdout kept clean for CI (the status line goes to
  stderr). Adoption guide: [docs/GITHUB_ACTION.md](docs/GITHUB_ACTION.md); README doc table updated. End-to-end CLI
  test covers analyse → SARIF-to-file → severity gate; 769 tests pass. (SARIF, baseline and the gate already
  existed — this is the ~10-minute adoption wrapper.)
- **Wider validator / coercion modelling in the taint engines (roadmap Horizon 1)** — the data-flow engines now
  recognise more genuinely *value-transforming* validators as sanitisers, cutting taint false positives on real
  code: **numeric coercion** (`Integer.parseUnsignedInt`/`decode`, Apache `NumberUtils.toInt/toLong/…`, Guava
  `Ints.tryParse`/`Longs.tryParse`/`Doubles.tryParse`), **enum coercion** (`<Enum>.valueOf(x)` for a capitalised
  type — excluding `String.valueOf`, which only stringifies), and **allow-list strips**
  (`x.replaceAll("[^…]","")` in Java, `x.replace(/[^…]/g,"")` in JS: a negated character class stripped to empty,
  so the result can only hold allow-listed characters). A bare `.matches()` *guard* is deliberately **not**
  modelled (it only tests the value and gating it is flow-sensitive), nor is OWASP's opaque-predicate dead branch
  — both would risk real-world false negatives. Shared `blank_allowlist_strips` lives in `cia.security.taint_common`
  and is applied before string literals are blanked; the numeric list is now matched allowing a package qualifier.
  These validators do **not** appear in the OWASP Benchmark, so its numbers are unchanged (measured as a
  regression guard); the gain is real-world precision. 7 new unit tests, including deny-list and `String.valueOf`
  must-still-flag guards; in-repo benchmark unchanged at 100%/100%; 768 tests pass.
- **Confidence tiers in the dashboard: data-flow vs pattern evidence (roadmap Horizon 1)** — every security
  finding now carries an `analysis_basis` that tells the reader *how* it was found, so they can trust the right
  ones: `dataflow` (a value was traced from a request source into a sink by CIA's taint engines — within or
  across functions/files), `pattern` (a CIA pattern-rule match; a suspicious construct was seen but no data-flow
  was traced), or null (dependency/secret/file findings and external-tool findings, where the tier does not
  apply). It is derived purely from the finding's scanner, rule id and data-flow metadata (`analysis_basis()` in
  `cia.api.routes_data`), shown as a coloured badge in the dashboard findings table (new "Evidence · confidence"
  column) and included in the findings CSV export. 2 new tests (the pure tier mapping across taint/pattern/
  not-applicable cases, plus the API field being present). 761 tests pass.
- **Java weak-hash (CWE-328) and weak-PRNG (CWE-338) detectors (roadmap Horizon 1)** — two pattern rules for the
  crypto gaps the external OWASP Benchmark exposed (both categories had **no Java detector**, so both scored 0%
  recall). `CIA-SEC-CRYPTO-WEAK-HASH-JAVA` flags a broken **literal** hash algorithm
  (`MessageDigest.getInstance("MD5"/"MD2"/"MD4"/"SHA-1"/…)`, Apache commons-codec `DigestUtils.md5/sha1`, Guava
  `Hashing.md5/sha1`) — SHA-256/384/512 and config-driven algorithm names are deliberately not flagged.
  `CIA-SEC-CRYPTO-WEAK-RANDOM-JAVA` flags `java.util.Random`/`Math.random` used as a PRNG (excluding
  `SecureRandom`), at **LOW confidence / heuristic** with wording that it only matters for security-sensitive
  values. On the external OWASP Benchmark this took **weakrand 0% → 100%** recall/precision and **hash 0% →
  69%** recall at **100%** precision (the 40 misses are `.properties`-driven algorithm names CIA does not trace),
  lifting **overall recall 19.1% → 40.8%**, **precision 59.6% → 75.9%** and the **Benchmark score 5.3% → 27.0%**
  with **zero new false positives**. In-repo benchmark corpus extended (MD5/SHA-1 vs SHA-256, `java.util.Random`
  vs `SecureRandom`), still 100%/100%; 9 new rule unit tests (positive + must-not-flag negatives); 759 tests pass.
- **Category-specific sanitiser / validator modelling for taint analysis (roadmap Horizon 1)** — the taint
  engines now understand that an output encoder neutralises **one** sink family, not all. HTML/output encoders
  (`ESAPI.encoder().encodeForHTML`, `HtmlUtils.htmlEscape`, `StringEscapeUtils.escapeHtml`/`escapeHtml4`,
  `encodeForJavaScript`, …) are modelled as **XSS-only** sanitisers: a value HTML-encoded before a reflected
  output sink is no longer flagged, but the same encoder does **not** suppress a SQL / command / path sink
  (where it provides no protection). The Java same-file engine (`taint_java`) and the cross-file engine
  (`taint_project`) thread a sink *category* and a per-variable `safe_for` map through the data-flow, and
  `taint_common.blank_sanitizers` gained `allow_receiver=True` to blank a method called on any receiver. On the
  external OWASP Benchmark this raised **XSS precision 61.3% → 65.7%** and overall **precision 58.7% → 59.6%**
  (FPR 14.3% → 13.8%, Benchmark score 4.7% → 5.3%) **with recall unchanged — zero new false negatives**. We
  deliberately did *not* suppress OWASP's remaining opaque-predicate dead-branch false positives
  (`if (cond) bar="const"; else bar=param;`): there the tainted value genuinely can reach the sink, so
  suppressing it would be benchmark-gaming that introduces real-world false negatives (documented in
  [docs/OWASP_BENCHMARK.md](docs/OWASP_BENCHMARK.md)). 4 new Java unit tests including the category-specificity
  guard (an HTML encoder must not hide a SQLi/CMDi finding); 750 tests pass; in-repo benchmark unchanged at
  100%/100%.
- **Cross-file (project-level) taint analysis for JavaScript / TypeScript (roadmap Horizon 1)** — extends the
  `cia.security.taint_project` engine (added for Java) to JS/TS, following request input **across files**: a
  route handler that reads `req.query`/`req.body`/`process.argv` in one file and passes it into a helper defined
  in another file which reaches a command / SQL / SSRF / `eval` sink is now reported. JavaScript and TypeScript
  are analysed **together** as one project namespace, so a value can cross a `.js` ↔ `.ts` boundary. The one
  language-specific wrinkle is handled precisely: a command sink (`exec`/`execSync`) counts only when the file
  that *owns* the sink binds that name from `child_process`, so the engine resolves the sink set per file (via a
  `child_process` name map keyed by the callee's path) rather than globally — a helper's bare `exec(cmd)` is a
  sink only when its own module imported `exec` from `child_process`. Wired into the existing
  `_regex_project_taint` phase; findings (`CIA-TAINT-JS-XF-*`, scanner `cia-taint`) flow to the database,
  dashboard (`/runs/{id}/findings`) and SARIF like any other finding — covered by an **end-to-end pipeline
  test** that asserts the row lands in the DB the dashboard reads, plus the `interprocedural_taint` toggle. The
  shared `js_sinks_on` was factored out of the same-file engine so both paths use one sink definition. 8 new
  project-level unit tests (JS cross-file command/SQL injection, the no-`child_process` safe case, the `.js`↔`.ts`
  boundary, same-file-not-duplicated, end-to-end DB, toggle); 744 tests pass; in-repo benchmark unchanged at
  100%/100%.
- **Cross-file (project-level) taint analysis for Java + multi-line statement handling (roadmap Horizon 1)** —
  a new `cia.security.taint_project` engine follows tainted input **across files**: a Spring/servlet entry
  point in one file that reads request input and passes it into a helper defined in another file which reaches
  a SQL / command / path / SSRF / code / XSS sink is now reported, mirroring Python's `interproc` (summary
  fixpoint with name-based call resolution: same-file first, else a unique project-wide definition, else
  skipped — conservative by design). It is wired as its own project-level pass in `cia.security.phase`
  (`_regex_project_taint`, gated by `analysis.interprocedural_taint`), writing `cia-taint` findings alongside
  the existing Python cross-file pass. The same change taught the leaf scanner **multi-line statements**
  (`taint_common.split_logical_stmts`): a sink split across lines — e.g. `conn.prepareStatement(\n  sql, …)` —
  is now flattened before analysis, so same-file data-flow no longer misses the (common) case where the sink
  call wraps. **Measured impact on the external OWASP Benchmark: overall recall 14.8% → 19.1%** (cmdi to 28.6%,
  sqli 38.2%, xss 26.4%, pathtraver 24.1%) at ~59% precision — and the honest finding that the gain came from
  the multi-line fix, *not* cross-file (the Benchmark's real sinks are in-file multi-line; the cross-file engine
  adds 0 there but catches genuine cross-file flows our corpus exercises). 6 new project-level unit tests;
  in-repo benchmark held at 100%/100%; 738 tests pass. See [docs/OWASP_BENCHMARK.md](docs/OWASP_BENCHMARK.md)
  for the before/after and the `--helpers` reproduction.
- **Java cross-function (same-file) taint analysis (roadmap Horizon 1.1)** — brings CIA's data-flow tracking to
  Java, the language where the external OWASP Benchmark exposed near-zero pattern-only detection.
  `cia.security.taint_java` follows request input — servlet `request.getParameter`/`getHeader`/… and Spring
  controller parameters annotated `@RequestParam`/`@PathVariable`/`@RequestHeader`/`@RequestBody`/… — across
  methods in a file into JDBC (`executeQuery`/`prepareStatement`/`createQuery`/…), command
  (`Runtime.exec`/`ProcessBuilder`), file/path (`new File`/`Paths.get`/`Files.*`), SSRF (`new URL`/`RestTemplate`),
  `ScriptEngine.eval` and reflected-XSS (`response.getWriter().print*`) sinks. Mirrors the Python/JS engines on
  the regex + brace scanner (no Java parser); `Integer.parseInt`/… are sanitizers; same-file only.
  **Measured impact on the external OWASP Benchmark: overall recall 2.3% → 14.8%** (sqli/cmdi/pathtraver/xss each
  0% → ~20–26%) at steady ~56% precision — the roadmap's data-flow thesis, confirmed on an independent set
  ([docs/OWASP_BENCHMARK.md](docs/OWASP_BENCHMARK.md) updated with the before/after). Shared leaf helpers factored
  into `cia.security.taint_common` (JS engine refactored onto it, behaviour unchanged). 11 new Java unit tests;
  benchmark corpus adds cross-function Java cases (**222 cases / 82 files**, still 100%/100%). 732 tests pass; no
  new CWEs; coverage matrix unchanged.
- **External benchmark: CIA scored against the OWASP Benchmark (roadmap Horizon 2.1)** — a new
  `scripts/owasp_benchmark.py` runs CIA's real scanner over the public **OWASP Benchmark v1.2** (2 740 labelled
  Java cases authored by OWASP, not CIA) and scores it against that project's ground truth. We publish the
  number **even though it is low** — overall **recall 2.3% / precision 55% / Benchmark score 0.3%** — because an
  honest external figure beats a flattering internal one. The result is diagnostic, not disappointing: the OWASP
  Benchmark is effectively a *data-flow* benchmark (inputs reach sinks as bare variables built earlier), and CIA
  has **no Java data-flow yet**, so its Java *pattern* rules — which correctly fire only on a visible injection —
  can't reach those sinks. It is the clearest argument for the roadmap's depth investment (Java data-flow), and
  the yardstick we'll use to measure it. Full result, honest interpretation and reproduction in
  [docs/OWASP_BENCHMARK.md](docs/OWASP_BENCHMARK.md). (The GPL-licensed benchmark sources are not vendored; the
  doc shows the one-time fetch.)
- **JavaScript / TypeScript cross-function taint analysis (roadmap Horizon 1, first slice)** — where the JS/TS
  *pattern* rules match an injection on a single line, the new `cia.security.taint_js` follows a value **across
  function boundaries within one file**: a route handler that reads `req.query`/`req.body`/`process.argv` and
  passes it — directly, through a local variable, or via a helper's return — into a function that reaches a
  command-exec, SQL, SSRF or eval sink is now reported, even when no single line looks dangerous. It mirrors
  the existing Python interprocedural engine (summary fixpoint: `sink_params` / `returns_source` /
  `returns_params`) but runs on the project's regex + brace scanner (no JS parser is executed), and runs
  per-file inside `scan_text`, so it also flows to the dashboard, SARIF and the benchmark. Conservative by
  design (prefer false negatives to false positives): command sinks are only names actually bound from
  `child_process` (never `RegExp.prototype.exec`), numeric coercions (`Number`/`parseInt`/…) are sanitizers,
  string-literal text is ignored while `${…}` interpolation is followed, and cross-function findings are
  labelled lower confidence. 16 new unit tests; the benchmark corpus adds cross-function JS + TS cases
  (**218 labelled cases / 81 files**) and stays at **precision 100% / recall 100%**. Honest limits documented
  in the module: same-file only (cross-*file* JS is a later slice), name-based resolution, flow-insensitive,
  not a proof of exploitability. No new CWEs; the coverage matrix is unchanged (these CWEs were already
  data-flow + pattern covered).
- **Dashboard wiring for triage, SARIF, suggested fixes and the coverage matrix** — the capabilities that
  shipped as CLI commands are now in the local web UI too:
  - **Findings screen** gained a *Triage (security)* panel — pick a **baseline run** to show only findings a
    change added (new-only), and paste `.ciaignore` rules to suppress known false positives; a counts line
    reports `shown · suppressed · baselined · total`. Each finding now shows its **suggested fix** (summary +
    an illustrative before/after example). API: `/api/runs/{id}/findings` accepts `baseline_run`, `new_only`,
    `suppress` and returns `suggested_fix` per item.
  - **Reports screen** gained a **SARIF (code-scanning)** output checkbox.
  - **New Coverage page** (top-nav *Coverage*, `/coverage`) renders the CWE Top 25 / OWASP Top 10 matrix with
    per-row status and detectors — the `cia coverage` data, served run-independently at `/api/coverage`.

  No new detection or severity change; triage stays security-only and presentation-only. 6 new API tests.
- **Suggested fixes** — every security finding now carries a concrete, category-specific "do this instead"
  with a short illustrative before/after example, turning a finding from "here's a problem" into "here's the
  move". New `cia.security.fixes` registry (`suggest_fix()`), resolved most-specific-first by `rule_id` → rule
  KIND → `category` → `cwe`, falling back to the finding's stored remediation so nothing is ever blank. Shown
  three ways:
  - `cia fix [RUN]` — suggestions grouped by weakness class, worst first, with affected locations; honours
    `--new-only` / `--baseline` / `--ciaignore` like `cia findings`; `--format table|json`.
  - `cia findings --format json` — each finding gains a one-line `suggested_fix`.
  - SARIF — curated guidance becomes the rule `help` (shown on GitHub code-scanning alerts and in IDEs), and
    the summary becomes `result.properties.suggestedFix`.

  **Guidance, not an applied patch**: CIA never rewrites your code — the examples illustrate the safe pattern,
  they are not a mechanical transform of your line, and the one-click path is your own tool's "apply" on the
  SARIF suggestion. Curated suggestions cover every weakness class CIA's rules emit (a test fails the build if
  a category ever ships without one), plus hard-coded secrets and vulnerable dependencies. No new detection,
  no severity change, no accuracy claim; coverage matrix unchanged. 10 new tests; docs in
  [docs/FIXES.md](docs/FIXES.md).
- **SARIF 2.1.0 export** — CIA findings now export to SARIF, the format GitHub **code-scanning** ingests and
  most IDEs read, so findings surface as code-scanning alerts and inline editor markers with no custom glue.
  New pure `cia.reporting.sarif.build_sarif` (DB-free, testable) feeds two surfaces:
  - `cia findings --format sarif` — triage-aware, so `--baseline` / `.ciaignore` apply and CI can upload only
    the findings a PR *added*; `--fail-on` still sets the exit code alongside the SARIF output.
  - `sarif` report format (`cia report <run> --formats sarif`, or `reports.formats`) — a full-run
    `CIA_Findings_<run>.sarif` artifact; **not** in the default set, so existing output is unchanged.

  Severity maps 1:1 to SARIF `level` **and** GitHub's numeric `security-severity` (critical→error/9.5 …
  info→note/0.0 — nothing inflated); CWEs become a `helpUri` plus an `external/cwe/cwe-<n>` tag; remediation
  becomes rule `help`; and each result carries CIA's **drift-resistant fingerprint** as `partialFingerprints`,
  so code-scanning tracks the same alert across runs when line numbers move. Evidence in messages is the
  masked snippet — secret values are never emitted. Output only: no new detection, no accuracy claim, coverage
  matrix unchanged. 13 new tests; docs in [docs/SARIF.md](docs/SARIF.md).
- **Triage: baseline / diff and `.ciaignore`** — makes CIA usable repeatedly and in CI by separating *new*
  findings from the inherited backlog and letting a team permanently silence reviewed false positives, without
  ever deleting a finding. New `cia.triage` package (pure, no DB/IO) and two CLI commands:
  - `cia baseline [RUN] [--out cia-baseline.json]` snapshots a run's security findings as **stable
    fingerprints** — `sha256("<rule_id>|<path>|<normalised-evidence>")[:32]`, keyed on the *code* not the line
    number, so a finding keeps its identity when surrounding code shifts (a line-number diff would mark every
    downstream finding "new" after a one-line edit). Schema `cia-baseline/1`.
  - `cia findings [RUN]` lists a run after triage, with `--baseline <file>` (implies `--new-only`, shows only
    findings absent from the baseline), `--ciaignore <file>` (auto-detects `./.ciaignore`), `--severity`
    floor, `--format table|json` (JSON includes each fingerprint), and `--fail-on <severity>` which exits `1`
    when any shown finding is at/above that severity — a drop-in CI gate so a PR fails on the weaknesses *it*
    adds, not on the backlog it inherited.
  - `.ciaignore` format: `RULE_ID` (everywhere), `RULE_ID glob` (under a path), `path: glob` (every rule under
    a path, for generated/vendored code), and `fp: <hex>` (one exact finding). `fnmatch` globs; `#` comments.
    Fingerprint suppression is deliberately narrow — it stops matching once the code changes, so a silenced
    snippet re-surfaces if later edited instead of staying muted forever.
  - **Honest by construction**: nothing is removed from the database and detection is unchanged — triage is
    presentation only, applied *after* the scan. The counts line always prints `shown · suppressed ·
    baselined · total`, so a silenced finding is accounted for, never hidden. No new CWEs and no change to the
    coverage matrix. 18 new tests; docs in [docs/TRIAGE.md](docs/TRIAGE.md).
- **TypeScript and Groovy security coverage** — rounding out the mainstream languages. **TypeScript needed no
  new rule**: the JavaScript rules already apply to `.ts`/`.tsx` (template-literal injection), and a corpus file
  now proves it (command injection, SQLi, SSRF all caught). **Groovy** did surface gaps — its GString idioms are
  missed by the inherited Java rules — closed with three rules: `CIA-SEC-CMDI-GROOVY`
  (`"...${}".execute()` / Jenkins `sh "...${}"`), `CIA-SEC-SQLI-GROOVY` (`groovy.sql` query with `${}`) and
  `CIA-SEC-SSRF-GROOVY` (`new URL("...${}")`). Safe look-alikes (argument-list `.execute()`, a parameterised
  query, a static URL) are not flagged. The corpus is now **207 labelled cases across 79 files and 22
  languages** (adds TypeScript, Groovy) at **precision 100% / recall 100%**.
- **Lua and PowerShell security coverage** — growing the benchmark corpus to the scripting side surfaced the
  same injection gap again: Lua builds commands/SQL/URLs with `..` concatenation, and PowerShell with
  `Invoke-Expression`/`iex` and `$var` interpolation. Lua was wired as a first-class language (added to `CODE`
  and the benchmark); PowerShell was already in `CODE` and needed its own interpolation rules. Five precise
  rules close the gaps: `CIA-SEC-CMDI-LUA` (`os.execute`/`io.popen` with `..`), `CIA-SEC-SQLI-LUA` /
  `CIA-SEC-SSRF-LUA` (`..`-built SQL / URL), `CIA-SEC-CMDI-POWERSHELL` (`Invoke-Expression`/`iex` on a
  variable), `CIA-SEC-SQLI-POWERSHELL` / `CIA-SEC-SSRF-POWERSHELL` (`$var`-interpolated SQL / URL). Safe
  look-alikes (a literal `os.execute("…")`, a parameterised query, a static URL) are not flagged. The corpus is
  now **196 labelled cases across 75 files and 20 languages** (adds Lua, PowerShell) at **precision 100% /
  recall 100%**.
- **Elixir and Haskell security coverage** — growing the benchmark corpus to the functional side surfaced the
  same gap in two more forms: Elixir builds commands/SQL/URLs with `#{…}` interpolation, and Haskell by `++`
  concatenation of a shell/SQL string. Both were wired as first-class languages (added to `CODE` and the
  benchmark). Five precise rules close the gaps: `CIA-SEC-CMDI-ELIXIR` (`System.shell`/`:os.cmd`/shell
  `System.cmd`), `CIA-SEC-SQLI-ELIXIR` (raw SQL with `#{…}`), `CIA-SEC-SSRF-ELIXIR` (`HTTPoison`/`Req`/… URL
  with `#{…}`), `CIA-SEC-CMDI-HASKELL` (`system`/`callCommand`/`shell` with `++`) and `CIA-SEC-SQLI-HASKELL`
  (SQL string with `++`). Safe look-alikes (list-argument `System.cmd`/`callProcess`, a parameterised
  `SQL.query("… $1", […])` / `run conn "… ?" […]`, a static URL) are not flagged. The corpus is now **182
  labelled cases across 69 files and 18 languages** (adds Elixir, Haskell) at **precision 100% / recall 100%**.
- **Dart and Perl security coverage** — growing the benchmark corpus to Dart and Perl surfaced the same
  interpolation gap: Dart builds commands/SQL/URLs with `$…`/`${…}` interpolation, and Perl with `"… $var"`
  interpolation and backticks. Dart was wired as a first-class language (added to `CODE` and the benchmark);
  Perl was already in `CODE` and just needed benchmark wiring plus interpolation rules. Five precise rules close
  the gaps: `CIA-SEC-CMDI-DART` (`Process.run` shell/interpolation), `CIA-SEC-SQLI-DART` (sqflite `rawQuery`
  interpolation), `CIA-SEC-SSRF-DART` (`Uri.parse` interpolation), `CIA-SEC-CMDI-PERL` (`system`/`exec`/
  backticks with `$` interpolation) and `CIA-SEC-SQLI-PERL` (DBI `do`/`prepare` with `$` interpolation). Safe
  look-alikes (argument-list `Process.run`/`system`, a parameterised `rawQuery("… ?", [...])` / `do("… ?", …)`,
  a static URL) are not flagged. The corpus is now **171 labelled cases across 64 files and 16 languages**
  (adds Dart, Perl) at **precision 100% / recall 100%**.
- **Swift and Scala security coverage** — growing the benchmark corpus to Swift and Scala surfaced the same
  interpolation-template gap seen with Kotlin: Swift builds commands/SQL/URLs with `\(…)` interpolation, and
  Scala uses `s"…$…"` (Scala inherited the Java rules, which match `+`/`String.format`, not `s"…"`). Swift was
  wired as a first-class language (added to `CODE` and the benchmark). Five precise rules close the gaps:
  `CIA-SEC-CMDI-SWIFT`, `CIA-SEC-SQLI-SWIFT`, `CIA-SEC-SSRF-SWIFT` (Swift `\(…)` command/SQL/URL interpolation)
  and `CIA-SEC-CMDI-SCALA`, `CIA-SEC-SQLI-SCALA` (Scala `s"…$…"` command/SQL injection). Safe look-alikes
  (argument-list `Process`/`ProcessBuilder`, a bound `sqlite3_bind_text` / parameterised `prepareStatement`, a
  static URL) are not flagged. The corpus is now **160 labelled cases across 59 files and 14 languages** (adds
  Swift, Scala) at **precision 100% / recall 100%**.
- **C and C++ security coverage (pattern-level, not memory analysis)** — growing the corpus to C/C++ wired in
  three pattern categories that do not require buffer-bounds analysis: command injection (`system`/`popen` with
  a non-literal argument, `CIA-SEC-CMDI-C`), uncontrolled **format string** (`printf`-family with a non-literal
  format, `CIA-SEC-FORMAT-STRING-C`, CWE-134) and a **dangerous-function** banned-API lint
  (`gets`/`strcpy`/`strcat`/`sprintf`/`scanf("%s")`, `CIA-SEC-DANGEROUS-FUNC-C`, CWE-676). **This does not change
  CIA's memory-safety stance:** CIA performs no buffer-bounds or data-flow analysis, so out-of-bounds
  read/write (CWE-125/787), use-after-free (CWE-416) and the rest of memory safety remain out of scope — the
  dangerous-function rule is a name-based lint tagged CWE-676, not CWE-787, so the coverage matrix is unchanged.
  Safe look-alikes (`system("…")`, `printf("%s", x)`, `strncpy`/`snprintf`) are not flagged. Corpus is now
  **150 labelled cases across 54 files and 12 languages** (adds C, C++) at **precision 100% / recall 100%**.
- **Kotlin and Rust security coverage** — growing the benchmark corpus to Kotlin and Rust surfaced that Kotlin
  inherited the Java rules but those match `+`/`String.format`, **not Kotlin string templates**
  (`exec("ping $host")`, `executeQuery("… $id")`), and **Rust was not wired at all** (`.rs` unsupported by the
  benchmark; Rust absent from the rule language set). Rust is now a first-class language (added to `CODE` and
  the benchmark), and five precise rules close the gaps: `CIA-SEC-CMDI-KOTLIN` and `CIA-SEC-SQLI-KOTLIN`
  (Kotlin string-template command/SQL injection), `CIA-SEC-CMDI-RUST` (`std::process::Command` with a
  `format!` argument), `CIA-SEC-SQLI-RUST` (SQL built with `format!()`) and `CIA-SEC-SSRF-RUST`
  (`reqwest::get`/`post` to a `format!`/concatenated URL). Safe look-alikes (argument-list `ProcessBuilder` /
  `exec.Command`, a parameterised `prepareStatement("… ?")` / sqlx `bind`, a static URL) are not flagged. The
  corpus is now **139 labelled cases across 50 files and 10 languages** (adds Kotlin, Rust) at **precision
  100% / recall 100%**.
- **Go and Ruby security coverage** — growing the benchmark corpus to Go and Ruby surfaced that CIA had **no
  command-injection, code-injection or SSRF rules** for those languages (recall 50–85% on the new cases). Five
  precise rules were added: `CIA-SEC-CMDI-GO` (`os/exec` running a shell or a concatenated command),
  `CIA-SEC-SSRF-GO` (`net/http` request to a URL built by concatenation/`fmt.Sprintf`), `CIA-SEC-CMDI-RUBY`
  (shell command via `#{}` interpolation, backticks or `%x`), `CIA-SEC-SQLI-RUBY` (ActiveRecord
  `where("… #{…}")` interpolation) and `CIA-SEC-CODE-RUBY` (`eval`/`instance_eval` of non-literal input). Safe
  look-alikes (argument-list `exec.Command(...)`, a static URL, a parameterised `User.where("… ?", x)`) are not
  flagged. The corpus is now **128 labelled cases across 45 files and 8 languages** (Python, JavaScript, PHP,
  Java, C#, Shell, Go, Ruby) at **precision 100% / recall 100%**.
- **Benchmark corpus grown to the previously-unmeasured categories (XSS, XXE, debug exposure)** — the corpus now
  holds **113 labelled cases across 39 files and 6 languages** (Python, JavaScript, PHP, Java, C#, Shell),
  covering every category the coverage matrix reports as covered for code files. Adding XSS/XXE/debug cases
  surfaced a real gap — CIA flagged `innerHTML`/`dangerouslySetInnerHTML`/`document.write` but **not PHP
  reflected XSS** (`echo $_GET[...]` / `print $_POST[...]`), the most common reflected case — now **fixed** with
  a new rule (`CIA-SEC-XSS-PHP-ECHO`) for request input echoed without an output encoder; a safe look-alike
  (`echo htmlspecialchars($_GET[...])`) is correctly not flagged. Corpus is back to **precision 100% / recall
  100%**. See `docs/BENCHMARK.md`.
- **Privilege / permission coverage (CWE-269 / 276)** — the last two partial auth-family rows on the CWE Top 25
  are now *covered* with precise pattern rules that flag an **explicit insecure action**: improper privilege
  management (`CWE-269` — a role/privilege attribute such as `is_staff`/`is_superuser`/`role` assigned from
  request input; a Django model mass-assigned from `**request.*`) and incorrect default permissions (`CWE-276`
  — world-writable `chmod` / `umask(0)`; an `Everyone` full-control or wildcard ACL; Java
  `setWritable(true, false)` / world Posix permissions). Benchmark corpus gained Python, Shell, Java and C#
  cases; `privilege_management` and `insecure_permissions` score **100% / 100%**, with least-privilege
  look-alikes (`0o640`, `chmod 750`, `setWritable(true, true)`, a named-user ACL, a server-side `is_staff =
  False`) correctly **not** flagged. The coverage matrix now reports **CWE Top 25: 16 covered, 1 partial, 8 out
  of scope** — the one remaining partial is the broad parent class *Improper Input Validation* (`CWE-20`), and
  the 8 out-of-scope rows are memory-safety / concurrency weaknesses outside a static non-C analyzer. Positive
  and negative rule tests added.
- **Broadened authentication / authorization coverage (CWE-287 / 306 / 862 / 863)** — moved these CWE Top 25
  rows from *partial* to *covered* with precise, high-signal pattern rules, each flagging an **explicit insecure
  configuration** (never the mere absence of a check, which keeps precision high): improper authentication
  (`CWE-287` — empty DRF `authentication_classes`; a password/token/key compared against a hard-coded literal),
  missing authentication for a critical function (`CWE-306` — Spring management/actuator exposed by wildcard or
  with security disabled), missing authorization (`CWE-862` — DRF `AllowAny`/empty `permission_classes`; a
  whole-application `"/**"` `permitAll()`), and incorrect authorization (`CWE-863` — an always-true
  `@PreAuthorize("permitAll()")`/`"true"`). Benchmark corpus gained Python and Java cases; `weak_authentication`
  and `weak_authorization` score **100% / 100%** with safe look-alikes (env-var comparison, `IsAuthenticated`,
  `/public/**`, `hasRole(...)`) correctly **not** flagged. The coverage matrix now reports **CWE Top 25: 14
  covered, 3 partial, 8 out of scope** (remaining partials: input validation `CWE-20`, privilege/default
  permissions `CWE-269`/`CWE-276`). Positive and negative rule tests added.
- **SSRF detection (CWE-918)** — closes the biggest in-scope gap the coverage matrix surfaced on the CWE Top
  25. Two complementary detectors: (1) the Python **taint engine** (intra- and interprocedural) now treats HTTP
  client calls — `requests`/`httpx`/`urllib3`/`aiohttp` verb methods, `requests.request(method, url)`, and
  `urllib.request.urlopen` — as request sinks, so request input flowing into an outbound URL is flagged with
  full source→sink evidence; (2) **pattern rules** for Python, JavaScript, PHP, Java and C# flag a request-URL
  built from request input or by concatenation/interpolation. A bare constant URL (literal or config variable)
  is deliberately **not** pattern-flagged — that case is left to the taint engine — to keep precision high. The
  benchmark corpus gained SSRF cases across all five languages (precision 100% / recall 100%, no safe
  look-alike mis-flagged). This lifts the coverage matrix to **CWE Top 25: 10 covered** and **OWASP Top 10: 9
  covered** (only A04 Insecure Design remains out of scope). Tests added for taint sinks and pattern rules.
- **Security coverage matrix (`cia coverage`)** — maps CIA's detectors to the **CWE Top 25 (2023)** and the
  **OWASP Top 10 (2021)** so the question "does CIA have a check for this weakness class?" has a straight,
  auditable answer. The matrix is built by **introspecting the live code** (every `PatternRule`'s CWE, the
  hard-coded-secret rules, plus a declared table for taint / committed-file / APK / SCA / IaC detectors), so it
  tracks the rules rather than a hand-kept spreadsheet — removing a rule removes its coverage (guarded by a
  test). It is deliberately framed as a **catalogue map, not a quality score**: "covered" means a detector
  exists and is mapped, *not* that CIA catches every instance; detection quality stays the job of `cia
  benchmark`, which the report cross-links. Child weaknesses credit their Top 25 parent (e.g. `CWE-95`→`CWE-94`,
  `CWE-78`→`CWE-77`). Out-of-scope families — memory safety (`CWE-787/416/125/476/190/119`), concurrency
  (`CWE-362`), insecure design (A04), SSRF (`CWE-918`/A10) and unrestricted upload (`CWE-434`) — are shown as
  *not covered on purpose*, each with the honest reason. Current snapshot: CWE Top 25 — 9 covered, 7 partial, 9
  out of scope; OWASP Top 10 — 8 covered, 2 out of scope. Markdown + JSON output (`--md`/`--json`). See
  `docs/COVERAGE.md`. Pure-mapping tests included (`tests/test_coverage.py`).
- **Security-detection benchmark (`cia benchmark`)** — so any accuracy claim CIA makes is measured, not asserted.
  A new harness (`cia/benchmark/`) runs CIA's real per-file security scan over a labelled corpus and reports
  **precision / recall / F1** per category and overall, with the methodology, date and version in the report.
  Ground truth lives inline in the corpus files (`BENCH-VULN:` / `BENCH-SAFE:` markers, so line numbers never
  drift), scoring follows the standard SAST-benchmark model (vuln cases → recall, safe look-alike cases →
  precision), and every report carries the scope disclaimer ("this corpus, this version, this date; absence of
  findings is not evidence of security"). A corpus ships with CIA — 47 labelled cases across 8 categories (SQLi,
  command/code injection, deserialization, insecure crypto, insecure transport, path traversal, weak auth) and 5
  languages (Python, JavaScript, PHP, Java, C#). It has already surfaced two real gaps, both now fixed (see
  below): Python SQL-injection rules missed queries whose SQL string contains a quote (recall 25% → 100%), and the
  C# rule missed a namespace-qualified `new System.Data.SqlClient.SqlCommand(...)`. Current score: precision 100%,
  recall 100%. See `docs/BENCHMARK.md`. Pure scoring and harness tests included.

### Fixed
- **Python SQL-injection rules missed queries whose SQL string contains a quote** (surfaced by the new
  benchmark). `CIA-SEC-SQLI-PY-FSTRING` and `CIA-SEC-SQLI-PY-FORMAT` used a quote-free body (`[^"']*`), so a
  realistic query like `cur.execute("… WHERE name = '" + name + "'")` or `cur.execute(f"… '{name}'")` went
  unflagged. They now scan up to the first interpolation brace (f-strings) and match a full string literal before
  the `%` / `.format(` / `+` operator, so SQL that embeds quotes is caught while safe parameterised queries are
  still not flagged. `sql_injection` recall on the seed corpus went 25% → 100%.
- **C# SQL-injection rule missed a namespace-qualified command type** (surfaced by the expanded benchmark).
  `CIA-SEC-SQLI-CS` matched `new SqlCommand(...)` but not `new System.Data.SqlClient.SqlCommand(...)`. It now
  allows an optional `<namespace>.` before the command type, so fully-qualified constructors are caught too.
- **Database ERD (in the per-project architecture diagram): tables came out tiny and relationships were not
  drawn, especially for Odoo projects.** Odoo models inherit `models.Model` (the same base as Django) but declare
  their columns with `fields.Char(...)` / `fields.Many2one(...)` and identify themselves with `_name`, none of
  which the Python analyzer recognised - so Odoo tables were detected with **no columns** (hence tiny boxes) and
  **no relations** (hence no edges). The analyzer now understands Odoo: it reads `_name`/`_inherit` as the table
  identity, `fields.*` as columns, and `Many2one`/`One2many`/`Many2many` (positional or `comodel_name=`) as
  relations. The ERD renderer now also (a) matches a relation's endpoints to a table node by **model name or
  table name**, normalised (so a Django FK to `Customer` connects to the `customers` table, and Odoo dotted names
  like `sale.order` resolve), and (b) **sizes the boxes to their content** so tables are readable. Relations to
  tables outside the analysed project (e.g. framework/core models) are simply not drawn. Regression tests for the
  Odoo analyzer and the ERD endpoint matching.
- **Arabic (and other right-to-left) text was garbled in the PDF reports** - letters appeared disconnected and
  in reversed order (e.g. project names from Arabic source trees). ReportLab does not reshape Arabic into its
  connected presentation forms or apply the Unicode bidirectional algorithm, so RTL text is now reshaped and
  reordered (via `arabic-reshaper` + `python-bidi`, both pure-Python). Crucially, in **wrapping** contexts (table
  cells, paragraphs) the text is wrapped in *logical* order first and only then reshaped + reordered **per line**:
  reordering the whole string to visual order before letting ReportLab wrap it reverses the *line order* (the last
  words end up on the first line), which looked fixed on one-line values but was still garbled in wrapped cells
  such as the Project inventory "Name" column. Single-line contexts (chart titles/axis labels) reshape directly.
  RTL cells are right-aligned. English text is unaffected; if the libraries are missing, text is rendered unchanged
  rather than failing. DOCX/HTML already render RTL correctly (Word and browsers shape it themselves). Verified
  against a browser-rendered reference; regression tests for both the single-line shaper and the logical-order
  wrapper.
- **Windows: an optional tool installed in CIA's venv could fail with "[WinError 193] %1 is not a valid Win32
  application"** (seen with checkov). A pip console script is installed both as ``name.exe`` (a real launcher)
  and as an extension-less ``name`` (a plain Python entry-point script); when CIA's venv was not on ``PATH`` the
  tool lookup probed the extension-less ``name`` first, which Windows cannot execute. The lookup now tries the
  executable forms (``.exe`` / ``.cmd`` / ``.bat``) before the extension-less name on Windows. Regression test
  for the candidate ordering.
- **Deleting a large run appeared to hang / the row kept coming back.** Deleting a run cascades through every
  `files` / `security_findings` / `imports` row (hundreds of thousands for a multi-GB codebase) and then removes
  the extracted workspace from disk - all of which ran *inside* the HTTP request. For big runs the DELETE request
  stayed pending (the dashboard row never disappeared, and a refresh during the delete showed it again); small runs
  deleted instantly. The dashboard now **flags the run as `deleting` in one fast write** (so it leaves the listing
  immediately) and performs the heavy cascade delete + workspace/report/log removal **in the background**; a run
  left mid-delete by a closed dashboard is finished on next startup (`sweep_deleting_runs`). The `cia delete` CLI
  command still deletes synchronously. Regression tests cover the instant flag, the active-run guard and the
  startup sweep.
- **Starting or deleting a run could fail with "database is locked"** when another CIA window or an active
  analysis held the SQLite write lock. Both `create_run` and `delete_run` now go through a shared retry helper
  (`_with_lock_retry`) that retries the transient lock briefly and, if it persists, raises a clear message (shown
  as a 400/409 in the dashboard) telling the user to close the other CIA window / wait for active runs - instead of
  surfacing a 500 traceback. Run one dashboard per database.
- **Windows: a phase could crash on non-Latin text** (`UnicodeEncodeError: 'charmap' codec ...`). Progress and
  event lines were printed to a cp1252 stream, so a project name or symbol with Arabic (or other non-cp1252)
  characters aborted the phase (e.g. architecture). Progress printing is now encoding-safe (`_safe_print`) and the
  background worker is started with UTF-8 stdio (`PYTHONIOENCODING`/`PYTHONUTF8`). Regression test
  `test_safe_print_survives_cp1252_stream`.
- **Diagrams would not open in Microsoft Visio** ("some parts are missing or invalid"). A programmatically
  assembled `.vsdx` package proved too fragile for Visio to open reliably, even after correcting the shape
  definitions, so the architecture and documentation diagrams are now emitted as **draw.io `.drawio`** files
  instead. A `.drawio` opens for free in [diagrams.net](https://app.diagrams.net/), the draw.io desktop app and
  the VS Code extension, and exports to a Visio `.vsdx` in one click (**File → Export as → VSDX**) using
  draw.io's own exporter. Applies to both the per-run `CIA_Architecture_<RUN>.drawio` and
  `docs/diagrams/CIA_Documentation.drawio` (regenerated); the old `.vsdx` emitter was removed.

### Performance
- **Report generation at scale**: the findings workbook (XLSX) issued one SQLite query per identical-content
  duplicate group and one per architecture component to resolve its file path - tens of thousands of queries on a
  large portfolio (~62% of the workbook's time). Both are now single bulk queries, and the JSON export uses the same
  component-path preload. On an 80,720-file benchmark the workbook dropped from **232 s to 44 s (~5.3x)** with
  byte-for-byte identical sheet contents (only the generation timestamp differs). See `docs/ACCEPTANCE_TEST_REPORT.md`.
- **Technical report (DOCX) tables**: tables are now allocated once and filled through the flat cell list instead of a
  per-row `add_row()` with repeated `.cells` lookups. Output is identical (verified: only the generation timestamp
  differs). The gain is modest (~5%) - unlike the workbook, the DOCX cost is python-docx's per-element XML insertion
  spread across the whole report, with no single hotspot, so a larger speedup would need bypassing python-docx's API.

### Added
- **Interprocedural / cross-file taint analysis for Python - security roadmap P3-2**: a new whole-program pass
  (`cia/security/interproc.py`, scanner `cia-taint`, rules `CIA-TAINT-IP-{SQLI,CMDI,CODE}`) follows request input
  (`request.*` / `input()`) **across function calls and across files** within a project, in two read-only AST
  passes (nothing is executed). It first computes conservative per-function summaries in a fixpoint - can the
  function return request input, which parameters flow to its return value, and which parameters reach an injection
  sink - then reports two shapes the per-function pass (P2-1) cannot see: a value **returned** by a (possibly
  distant) function that reaches a sink in the caller, and request input **passed into** a function that reaches a
  sink with that argument. Each finding names both ends of the flow with `file:line`. Call resolution is
  name-based (a same-file definition, or the *only* project-wide definition of that name; ambiguous names are
  skipped), so confidence is **medium** when both ends are in one file and **low** when the flow crosses files;
  dynamic dispatch, monkey-patching and `getattr` are not followed, and a finding is a high-signal *candidate*, not
  a proof of exploitability. Findings run under the `cia-taint` scanner (re-runs are idempotent; cross-tool
  calibration can merge them with a corroborating finding at the same place). New settings
  `analysis.interprocedural_taint` (default `true`) and `analysis.interproc_max_files` (default 2000). This
  completes every planned security-roadmap item (P1-P3). Tests in `tests/test_security_interproc.py` (unit +
  end-to-end through the pipeline).
- **SCA reachability filtering - security roadmap P3-1**: a dependency-vulnerability finding for a **direct**
  pypi/npm package that the declaring project never imports is now **down-ranked** (confidence lowered one notch and
  tagged `reachability: declared_not_imported`, with a note), so real exposure is prioritised over declared-but-
  unused packages. The check compares the package against the modules the project actually imports (`ImportRecord`),
  with a package→module alias map (e.g. `PyYAML`→`yaml`, `beautifulsoup4`→`bs4`). It **only ever down-ranks - never
  drops a finding and never changes its severity** - is skipped when the project records no imports or for
  ecosystems where the package→module mapping is unreliable (maven/go/nuget/…), and applies only to direct
  dependencies (a transitive dependency is used via its parent). Dynamic imports mean "unused" is uncertain, so the
  finding stays, just at lower confidence, with a clear note to verify.
- **Intraprocedural data-flow (taint) analysis for Python - security roadmap P2-1**: `cia/security/taint.py` reads
  each Python file's AST and, within a single function (or the module top level), tracks values from request input
  (`request.*` / `input()`) through assignments, f-strings, `%`/`+`/`.format()`/`.join()` and flags when one reaches
  an injection sink - SQL `execute`/`raw` (CWE-89), `os.system`/`os.popen`/`subprocess(..., shell=True)`/
  `subprocess.getoutput` (CWE-78) or `eval`/`exec`/`compile` (CWE-95). A finding means CIA saw the value *flow* from
  source to sink in the same function, so a parameterised `cur.execute("… %s", (user,))`, an `int()`-coerced or
  `shlex.quote()`-escaped value, and reassignment to a constant are **not** flagged, while a query built over several
  statements **is**. Findings carry "intraprocedural data-flow evidence" at medium confidence. It is intraprocedural
  (does not follow values across function calls - that is the future P3-2), request/`input()` are the only sources,
  and it never executes the code. This completes the P2 tier of the security roadmap.
- **Delete previous runs from the dashboard**: the "Previous analyses" list on the dashboard home page now has a
  per-run **Delete** button (with a confirmation) that calls the existing `DELETE /api/runs/{id}` endpoint, so a run
  and its findings, reports, worker log and extracted workspace files can be removed without the CLI (`cia delete <RUN-ID>`
  still works too). Deleting an active run is refused until it is cancelled.
- **IaC / container misconfiguration scanning - security roadmap P2-2**: `checkov` is now a supported external
  scanner. When installed it scans Dockerfiles, Compose, Kubernetes, Terraform, CloudFormation and more against its
  bundled policies and records each failed check as a `misconfiguration` finding with the check id and remediation
  guideline. It runs offline (`--skip-download`), and Trivy's existing `misconfig` scanner feeds the same category.
  New setting `tools.checkov` (default on); verified end to end against Dockerfile and Terraform fixtures.
- **Cross-tool finding calibration & de-duplication - security roadmap P2-3**: when CIA's own static rules and
  external tools (Semgrep, Trivy, gitleaks, …) report the same issue at the same `path:line:CWE`, the findings are
  merged into one. CIA keeps a single survivor (preferring the static `cia` finding, which the security phase does
  not re-create, so the merge is idempotent), sets its severity to the group's maximum and raises its confidence to
  high when at least two distinct scanners corroborate it, and records `corroborated_by` and `merged_count` in the
  finding's metadata; only the re-creatable duplicate rows are removed. Reports stop double-counting the same issue,
  and tool agreement now raises confidence instead of adding noise. (Dependency findings keep the separate SCA
  de-duplication from P1-1.)
- **Expanded Semgrep rule packs - security roadmap P1-2**: `config/semgrep/cia-rules.yml` grew from 10 to 27
  curated rules across Python, JavaScript/TypeScript, Java, C#, PHP and Go - weak cryptography (CWE-327), disabled
  TLS verification (CWE-295), command/code injection (CWE-78/CWE-95), unsafe deserialization (CWE-502),
  reflected-markup/XSS (CWE-79), disabled JWT signature verification (CWE-347), debug-mode exposure (CWE-489) and
  insecure temp files (CWE-377). Each rule carries a named CWE, severity, confidence and remediation and uses
  `pattern-not` guards to limit false positives; the rules run locally only (`--metrics=off`, no registry/network).
  A structural test guards the metadata and, where semgrep is installed, a scan test proves the rules parse and
  fire without flagging safe code. This completes the P1 tier of the security roadmap.
- **Verified secret detection (offline) - security roadmap P1-3**: hard-coded-secret findings are now split into
  "confirmed format" vs "heuristic" by checking a candidate's shape **entirely offline** (`verify_secret_shape`):
  the GitHub classic-token CRC32 checksum, JWT structure (header/payload decode to JSON with an `alg`) and the
  SendGrid key structure. A positive check upgrades the finding to `confirmed` verification at high confidence; a
  deterministic structural failure (e.g. a value that matches the JWT pattern but does not decode) downgrades it to
  `heuristic`/low and the description says why, cutting false positives. A checksum check only ever raises
  confidence and never downgrades on mismatch (the issuer's algorithm may differ). CIA never contacts the provider
  to validate a secret, and the raw value is never logged, stored or transmitted (masked everywhere).
- **Live-database dependency scanning (SCA) - security roadmap P1-1**: `osv-scanner` is now a supported external
  scanner alongside Trivy, checking dependencies against the live **OSV.dev** vulnerability database. It runs in
  offline-database mode (`--offline-vulnerabilities`, `--no-resolve`), refreshing the cached OSV database only when
  `tools.allow_network` is true (`--download-offline-databases`); the per-ecosystem cache timestamp is recorded.
  When a live-database scanner (osv-scanner or trivy) runs, CIA's small embedded curated advisory list drops to an
  **offline fallback** and curated matches the live scanner already reported are removed (de-duplicated by package +
  advisory id), so reports stop double-counting and state which live database was used. New setting
  `tools.osv_scanner` (default on); findings carry the OSV/CVE/GHSA ids and the fixed version. Verified end to end
  against the live OSV database. This is separate from CIA's static checks and never executes or uploads the code.
- **Per-run architecture diagrams (draw.io)**: every analysis now also produces `CIA_Architecture_<RUN>.drawio` - an
  editable draw.io drawing with a **Portfolio** page (discovered projects + dashed cross-project similarity/reuse
  edges) and, for the largest projects: a per-project **architecture** page (components grouped by kind: entry points,
  APIs/endpoints, DB access/tables/relations, integrations, auth, jobs, UI, CI/IaC), a per-project **ERD** page
  (database tables with their columns and foreign-key edges, from `db_table` / `db_relation` evidence) and a
  per-project **level-1 DFD** page (the application process, its data stores - DB/queue/cache cylinders - and the
  external systems it calls, with clients inferred from HTTP endpoints). Pages appear only where the static analysis
  found the matching evidence. Rendered by the new dependency-free emitter `cia/reporting/drawio.py`; it is a new
  report format (`drawio`, on by default). Open it in diagrams.net / VS Code and export to Visio `.vsdx` with
  File → Export as → VSDX. Unlike `docs/diagrams/`, which documents CIA itself, this documents the **analysed** software.
- **Documentation diagrams** (`docs/diagrams/`): a generated draw.io drawing `CIA_Documentation.drawio` (5 pages:
  core database ERD, Dynamics 365 ERD, analysis-pipeline process flow, level-1 data-flow diagram, and report-
  generation flow) with PDF and SVG previews. Generated from the real schema and pipeline by
  `scripts/make_diagrams.py` (pure standard library), so they can be kept in sync with the code. Linked from the README.
- **Security analysis roadmap** (`docs/SECURITY_ROADMAP.md`): a prioritised, honest plan for strengthening CIA's
  security coverage (real SCA with a live vulnerability DB, expanded Semgrep packs, verified secret detection,
  data-flow/taint, IaC misconfiguration, …), the hard non-goals it must never claim ("finds all vulnerabilities",
  "complete audit"), and the "scope-bounded completeness" framing. Linked from the README.
- **Continuous integration for CIA**: a new GitHub Actions workflow (`.github/workflows/cia-ci.yml`) runs the full
  test suite and the documented static check (`ruff --isolated --select F,E9 cia tests scripts`) on Python 3.11 and
  3.13 for every pull request and every push to `main` that touches `CIA/`. It is separate from the repository-root
  `ci.yml` (the Node application) and does not affect it; the Python runtimes use the official `python:3.11` /
  `python:3.13` container images, and all actions are pinned by commit SHA.
- **5 GB scale measured**: CIA was run end to end on a synthetic **5.13 GB** archive (188,619 entries) - result
  COMPLETE, 100% inventory and content coverage (162,591 files analysed, 0 failed), peak **1,199 MB** resident
  memory (bounded, ~2.2x the 1.4 GB run's memory for 3.7x the bytes). Report generation was the dominant phase
  (1,246 s of 1,969 s total), driven by the 567 MB JSON export and 81 MB workbook - the main optimisation target
  for large archives. Measurements are in [docs/ACCEPTANCE_TEST_REPORT.md](docs/ACCEPTANCE_TEST_REPORT.md);
  `docs/LIMITATIONS.md` updated. A real production archive is still untested.
- **External scanners verified live**: Semgrep (1.189.0), Gitleaks (8.18.4) and Syft (1.0.1) were installed and run
  end to end against the sample portfolio - not just their parsers - and the CIA integration works (Semgrep found 2
  findings, Gitleaks ran clean, Syft produced a valid CycloneDX SBOM). Documented in `docs/TESTING.md` and
  `docs/LIMITATIONS.md`. Trivy could not be installed in that environment.
  - **Fix found during the live run**: `tool_version` recorded Syft's version as `Application: syft` (the first line
    of `syft version`) instead of the real version; it now reads the `Version:` line for Syft (`_pick_version`,
    covered by `test_pick_version_syft_multiline`).
- **D365 label translations**: label files are compared across their languages; missing or empty translations
  are reported per language file (MD-LBL-002). New setting `d365.required_label_languages` (empty by default)
  reports label files that lack a required language such as Arabic (MD-LBL-003). The D365 assessment's
  "Label files" table shows the number of missing translations per file.
- **D365 organisation rules**: `d365.custom_rules_file` now works (it was reserved and ignored before). It is a
  declarative YAML file with four rule kinds: `code_pattern`, `naming`, `metadata_property` and
  `forbidden_reference`. Filters cover element types, packages, models and exclusions; by default only custom
  models are checked.
  - Findings carry `source = org_rule` and appear in every report and in a new "Organisation rules" sub-section of
    the D365 assessment.
  - Invalid rules are skipped and reported; an unusable file never stops the run.
  - New command `cia check-rules` validates a rules file; example in `config/d365_custom_rules.example.yaml`.
- **D365 public-sector business processes**: seven new categories in the business-process map, named by function:
  Budget control and encumbrances, Budget reservations, Grants and project funding, Fiscal periods and year-end
  closing, Fund accounting, Requests for quotation and tendering, and Billing codes. They hold 57 standard tables,
  each checked against Microsoft's Common Data Model reference. Existing categories and their names are unchanged.
  A customisation is mapped only with implementation evidence, as before.
- **D365 organisation process catalog**: new setting `d365.process_catalog_file`, a YAML file that adds business
  processes, adds names to built-in processes and names the organisation's own elements (exact names or patterns
  such as `XYZLoan*`).
  - Custom elements named in the file are listed with the new basis `declared` ("declared by the organisation"),
    separate from mappings found in the code.
  - An exact name in the file moves a standard name from its built-in process; every move is shown.
  - Invalid entries are skipped and reported; an unusable file leaves the built-in list unchanged.
  - New command `cia check-processes` (`--show` prints every process and its names); example in
    `config/d365_processes.example.yaml`. The business-process tables in the reports have a new Basis column.
- **D365 Best Practice suppressions**: CIA now reads the suppression lists the developers keep in
  `AxIgnoreDiagnosticList` (root `IgnoreDiagnostics`). It lists every suppressed warning with its rule, path and
  justification (masked) in a new "BP suppressions" sheet of the D365 inventory and in section 11 of the assessment.
  One summary line counts the entries without a justification.

- **Android packages (APK)**: the security scan now inspects every `.apk` in the archive without decompiling or running it.
  - Reads the binary manifest (with a built-in reader), the file list, the signature and certificate (built-in DER
    reader), and the text files inside the APK.
  - Findings (scanner `cia-apk`):
    - debuggable build, debug certificate;
    - cleartext HTTP, backup allowed, old target SDK;
    - exported components without a permission;
    - secrets in text files.
  - A new "Android packages (APK)" section in every report: packages, permissions (runtime ones flagged), exported
    components, native libraries.
  - The reader was checked against a real third-party APK, giving the same values as pyaxmlparser and openssl.
- **Full backup and restore**: `backup_cia.bat` / `cia backup [folder]` and `restore_cia.bat` / `cia restore <folder>`.
  - The backup covers the database (consistent copy), configuration, reports, workspaces, uploads, the masking key
    and logs, in a folder with a manifest (`cia_backup.json`).
  - Restore is refused:
    - while the dashboard or an analysis is running;
    - into another CIA folder (the database stores absolute paths);
    - when the database copy does not match the manifest's SHA-256.
  - Restore saves the current database and configuration first and never deletes files.

### Fixed
- **D365 table index rules gave false findings on tables that use the platform defaults.** Found when CIA was run on
  Microsoft's own Tutorial package: all 8 of its tables were reported.
  - MD-TBL-001 (no primary index) is now reported only for a table with no unique index and `CreateRecIdIndex = No`.
    A table without an explicit `PrimaryIndex` still has one: the unique index with the lowest ID, normally the
    RecId index.
  - MD-TBL-002 (clustered index) is now a low-severity runtime-verification item, only for large tables (Main,
    Transaction, Worksheet groups).
  - The sample portfolio now gives 45 D365 findings instead of 46: the MD-TBL-001 finding on `CIAXRatingLine` is gone.
- **Configuration XML in `Ax*` folders is no longer counted as metadata elements** (for example `IgnoreDiagnostics`
  and `RuleSet`). These files are now named in section 3 of the D365 assessment.
- **Run comparison ignored D365 F&O.** Comparing two runs of D365 code showed "no change" even when D365 findings had
  changed. `cia compare` and the dashboard's "Compare runs" page now cover D365 whenever either run has D365 metadata:
  - the number of D365 elements and models;
  - D365 findings: new, resolved and unchanged, matched by fingerprint;
  - a per-rule table of D365 finding counts.
- **The dashboard's "Compare runs" page was hard to read**: it printed raw values such as `{"a":127,"b":127,"delta":0}`.
  It now shows each measure as a table: Run A, Run B and Change. Changes are coloured: red where findings increased,
  green where they decreased.
- **After an update the dashboard could keep running the old JavaScript/CSS** from the browser cache. The static file
  names never change, so a browser could reuse an old `app.js`: the new comparison data then showed in the old raw
  layout. Every static link now carries a version token (`?v=` + a fingerprint of the files' contents). The token
  changes whenever a file changes, so the browser fetches the new files.

## 1.0.0 - 2026-12-02

First release of the Codebase Intelligence Auditor.

### Added
- **Archive engine**: ZIP/ZIP64 validation from the central directory, streaming extraction with SHA-256 while
  writing, nested ZIP expansion (configurable depth/size), Zip Slip / absolute / drive / UNC path blocking,
  symlink blocking, zip-bomb protection (per-entry and total ratio, total size, overlapping entries, declared vs.
  actual size), encrypted-entry and unsupported-compression detection, duplicate-name and case-collision handling,
  Windows name sanitisation and long paths, free-space check, time limit, cancellation and resume.
- **Inventory**: every file with ID, project, path, type, language, size, SHA-256, timestamp, Git status (parsed
  from the index, no `git` execution), binary/text, encoding, line counts, eligibility, analysis status, reason.
  Directory input supported.
- **Project discovery**: 30+ marker types incl. .NET solutions, Maven/Gradle multi-module builds, monorepo
  workspaces, nested Git repositories, Odoo/abapGit, Dynamics 365 F&O packages/models; project hierarchy with
  relationship notes; unmarked source groups (low confidence); manifest names/versions; quoted stated purpose.
- **Static analysis**: Python (AST), JavaScript/TypeScript, C#, Java/Kotlin/Scala/Groovy, PHP, C/C++, SQL,
  configuration formats (JSON/YAML/XML/TOML/INI/MSBuild/Dockerfile/Compose/Terraform/CI), HTML/CSS/templates,
  shell/PowerShell/batch, X++, generic analysis for other languages; bounded spawn-based process pool,
  content-addressed result cache, crash/hang isolation.
- **Security**: secret detection with masking and keyed fingerprints, injection/deserialisation/crypto/TLS/debug/
  container rules, filename rules, embedded advisory list, optional Gitleaks/Semgrep/Trivy/Syft integration.
- **Dependencies**: ~25 manifest/lockfile formats, transitive dependencies from lockfiles, licences when present,
  hygiene findings, CycloneDX 1.5 SBOMs.
- **Quality**: complexity, size, nesting, parameters, TODO density, error handling, naming, tests and
  documentation indicators, duplication, dead-code and unused-dependency candidates, optional Ruff/ESLint/pylint/radon.
- **Architecture**: import resolution, module graph, layering and dependency-direction checks, technology stack,
  API/database/integration/messaging/caching/auth/background/deployment facts, entry points, Mermaid diagrams
  (context, component, module, API, ER) distinguishing observed from inferred relationships.
- **Cross-project intelligence**: exact and near-duplicate files, project similarity matrix, version/fork
  candidates, shared components, repeated schemas/APIs/configuration, common dependencies, technology map,
  activity/completeness evidence, reuse and consolidation recommendations.
- **Dynamics 365 F&O module**: model/package descriptors, metadata engine for tables, forms, data entities,
  queries, views, enums, EDTs, menus, security objects, SSRS, workflows, services, labels; X++ analyzer; extension
  and upgrade audit; best-practice and performance risk indicators; role-duty-privilege graph; integration catalog;
  business-process map; optional Microsoft compiler integration (explicit authorisation); 12 D365 deliverables.
- **AI layer** (optional, off by default): provider abstraction (none / Anthropic SDK), local evidence packets,
  CLAUDE_ANALYSIS_GUIDE.md, explicit confirmed transmission with disclosure and audit log.
- **Coverage and trust**: separate inventory/content/project-discovery coverage, seven completeness conditions,
  INCOMPLETE/COMPLETE banner on every report, basis labels and evidence references throughout.
- **Reports**: executive PDF, technical DOCX, 13-sheet XLSX (+ CSV), offline interactive HTML dashboard, JSON
  export, SBOMs, run comparison.
- **Dashboard**: local FastAPI + Bootstrap UI (home, run progress with resources and defensible ETA, projects,
  findings, evidence viewer, portfolio, reports, compare, D365), localhost-only with token-protected actions.
- **CLI**: `init, analyze, resume, cancel, runs, status, validate, report, compare, tools, delete, serve, stop,
  db backup|check|restore, ai packets|run, make-sample, doctor`.
- **Windows scripts**: `install.bat`, `run_cia.bat`, `stop_cia.bat`, `test_cia.bat`, `analyze_zip.bat`
  (drag-and-drop). Optional Dockerfile / docker-compose.
- **Samples**: synthetic sample portfolio and edge-case archives with generated reports.
