# Analysis methodology

CIA separates **what it observed**, **what static analysis derived**, **what is a hypothesis**, **what an AI
interpreted** and **what it recommends**. Every finding and insight carries one of these basis labels, a
confidence (high / medium / low) where interpretive, and evidence references (`path:line`).

| Basis label | Meaning | Examples |
|---|---|---|
| Observed fact | directly visible in the archive | a manifest names a dependency; a Dockerfile exists; Git reflog timestamp |
| Static analysis result | produced by a parser or pattern rule | 37 HTTP endpoints; function complexity 22; SQL concatenation pattern |
| Hypothesis | inferred, needs confirmation | "layered architecture" from folder names; "possibly inactive"; "likely versions of the same product" |
| AI interpretation | produced by the optional AI layer, never verified by CIA | answers in `ai_review` insights |
| Recommendation | deterministic rule output linked to evidence | rotate exposed credentials; add tests |

## 1. Coverage metrics (never conflated)

| Metric | Formula |
|---|---|
| Files discovered | file entries found in the archive and nested archives (or files walked for directory input) |
| Inventory coverage | files inventoried / files discovered |
| Content-analysis coverage | fully analysed files / eligible files |
| Content-analysis coverage incl. partial | (fully + partially analysed) / eligible files |
| Project-discovery coverage | detected expected roots / expected roots - only when a list of confirmed project roots is supplied (`cia analyze --expected-projects roots.txt`); otherwise reported as "not measurable" |

Each file is in exactly one analysis state: **Pending, Fully analysed, Partially analysed, Metadata only,
Excluded by policy, Failed**. Every non-analysed file has a reason (e.g. "binary content", "inside excluded
directory 'node_modules'", "size exceeds analysis.max_source_file_bytes", "encrypted archive entry",
"extraction blocked by safety policy").

- *Eligible* = text files of a type CIA has an analyser for, outside excluded/generated paths, within size limits.
- *Partially analysed* = the dedicated analyser could not process the whole file (e.g. Python 2 syntax handled by the pattern fallback, content truncated, an analyser stage failed). The reason is stored.
- *Metadata only* = binary, unknown type, or encrypted: size, hash and type are recorded, content is not analysed.

A report is stamped **COMPLETE - ALL COVERAGE CONDITIONS SATISFIED** only if all of these hold, otherwise
**INCOMPLETE - FULL COVERAGE NOT ACHIEVED** with the list of unmet conditions:
1. every discovered file is inventoried; 2. no extraction pending; 3. no extraction failures; 4. no encrypted
entries left unread; 5. no entries blocked by safety rules; 6. every eligible file fully analysed (partial does
not count); 7. all phases completed (except report generation itself).

## 2. Inventory
SHA-256, size, binary/text (NUL bytes / control-character ratio, BOMs), encoding (BOM, strict UTF-8 validation
across chunk boundaries, otherwise charset detection), line count, timestamp from the archive, Git status
(tracked / untracked / git_internal / not_in_repo from the parsed Git index), type and language from file names
and extensions, test-file detection, vendor/generated classification.

## 3. Project discovery
Markers: `package.json`, `pyproject.toml`, `setup.py`, `Pipfile`, `pom.xml`, `build.gradle(.kts)`,
`settings.gradle`, `*.sln`, `*.csproj`/`*.vbproj`/`*.fsproj`/`*.vcxproj`, `composer.json`, `Gemfile`, `go.mod`,
`Cargo.toml`, `CMakeLists.txt`, `mix.exs`, `pubspec.yaml`, `.git`, D365 F&O model descriptors (`Descriptor/*.xml`
with `AxModelInfo`) and `Ax*` metadata folders, `*.rnrproj`, Odoo manifests, abapGit. Weak markers
(`requirements.txt`, `Makefile`, `Dockerfile`, compose, Terraform, migrations, `tsconfig.json`) create a project
only when no stronger project encloses them. Nested CMake/Make/Ant directories belong to one build. Manifests
inside vendor directories never create projects.

Relationships are explained, not hidden: monorepo/solution members (`workspaces`, Maven modules, Gradle
includes, `.sln` entries), nested Git repositories, D365 packages and models. Files belong to the innermost
project. Source files that belong to no project are grouped by top-level folder as **unmarked** projects with
low confidence. Names/versions come from manifests; the *stated purpose* is quoted verbatim from the manifest
description or the README's first paragraph with `path:lines` - CIA never writes a purpose of its own.

## 4. Static analysis (per file)
| Language | Method |
|---|---|
| Python | **parser** (`ast`): classes, functions, methods, imports, exact McCabe complexity, nesting, params, routes, ORM/DB, config refs, HTTP clients, logging, error handling, tests, entry points; pattern fallback for Python 2 (partial) |
| JSON, YAML, XML, TOML, INI, MSBuild | **parser** for validity/structure; components (compose services, CI pipelines, k8s/Terraform resources, connection-string *names*) |
| JavaScript/TypeScript, C#, Java/Kotlin/Scala/Groovy, PHP, C/C++, SQL, shell/PowerShell, HTML/CSS/templates | **pattern** analysis on comment/string-aware token streams with brace matching; complexity is a keyword-count estimate (labelled) |
| X++ (D365 F&O) | dedicated tokenizer + structural pattern analysis of X++ embedded in AOT XML (line numbers mapped back to the XML file); never claims compiler-level semantics |
| Other languages, docs, text | generic pattern analysis / metrics |

All analysers are defensive: a failing stage marks the file *partially analysed* with the reason instead of
losing the other results; a crashing or hanging file is isolated in its own process and recorded as *failed*.

## 5. Security
Rules run on every eligible file; filename rules run on every inventoried file (keys, keystores, `.env`).
Each finding has a rule id, severity (Critical/High/Medium/Low/Informational), confidence, verification status,
CWE, masked evidence, remediation and scanner source:

| Verification | Meaning |
|---|---|
| Confirmed issue (deterministic match) | the artefact definitely exists (private key material, `DEBUG = True` literally set). Exploitability is **not** claimed. |
| Potential vulnerability | strong pattern or a dependency version inside a known advisory range |
| Heuristic warning | weak signal needing review |

Dependency advisories come from a small **embedded reference list** (curation date stated) and from trivy /
osv-scanner against a live vulnerability database when installed - the embedded list is not presented as a complete
or current database and is only a fallback once a live scanner runs. When installed, checkov (and trivy's misconfig
scanner) add infrastructure-as-code `misconfiguration` findings for Dockerfiles, Compose, Kubernetes and Terraform.

For **Python, JavaScript/TypeScript, Java and C#**, injection findings are additionally backed by **data-flow
(taint) analysis**: CIA tracks values from request input (`request.*` / `input()` for Python; `req`/`request`/
`process.argv` for JS/TS; `request.get*` and Spring `@RequestParam`-style parameters for Java; `Request.*` /
`Request["x"]` and ASP.NET Core `[FromQuery]`-style parameters for C#) to SQL/command/path/SSRF/code-evaluation
sinks, so a parameterised or sanitised query is not flagged while a query built from request data over several
statements is. Within a file the analysis is cross-function (Python via `ast`; JS/TS, Java and C# via the regex +
brace scanner, no language parser is executed); it does not prove exploitability. For C# the engine also
understands string interpolation (`$"... {userInput} ..."`, the dominant C# SQLi shape) and treats EF Core's
parameterising APIs (`FromSqlInterpolated` / `FromSql`) as safe while flagging only the `*Raw` variants. The C#
engine additionally tracks request data into **insecure-deserialization** sinks (CWE-502) — the native .NET
formatters that can instantiate arbitrary types (`BinaryFormatter`, `SoapFormatter`, `NetDataContractSerializer`,
`LosFormatter`, `ObjectStateFormatter`) — while type-bound deserializers (`JsonConvert.DeserializeObject<T>`,
`XmlSerializer(typeof(T))`) are left to the pattern layer. C# taint runs both within a file and, like Java and
JS/TS, across files (a request read in one file reaching a sink in another).

An additional **cross-file taint** pass then follows the same request input *across files* within a project and
writes `cia-taint` findings. For Python this is `cia/security/interproc.py` (rules `CIA-TAINT-IP-*`, two
read-only AST passes); for Java, JS/TS and C# it is `cia/security/taint_project.py` (rules
`CIA-TAINT-JAVA-XF-*` / `CIA-TAINT-JS-XF-*` / `CIA-TAINT-CSHARP-XF-*`, the regex engine's project-level
counterpart, with JS and TS analysed together). They all
compute conservative per-function summaries in a fixpoint (can the function return request input? which
parameters flow to its return value, and which reach a sink?), then report request input that is **returned** by
one function and reaches a sink in another, or **passed into** a function that reaches a sink with that argument
— naming both ends with `file:line`. Call resolution is name-based (a same-file definition, or the only
project-wide definition of that name; ambiguous names are skipped), so confidence is **medium** when both ends
are in one file and **low** when the flow crosses files; dynamic dispatch and monkey-patching are not followed,
and a finding is a high-signal candidate, not a proof. It can be disabled with
`analysis.interprocedural_taint=false`.

When CIA's own rules and external tools report the same issue at one `path:line:CWE`, the findings
are merged into one calibrated finding (agreement raises confidence).

A dependency-vulnerability finding for a **direct** pypi/npm package the project declares but never imports is
**down-ranked** (confidence lowered, tagged `declared_not_imported`) to prioritise real exposure - never dropped,
because dynamic imports make "unused" uncertain. No findings ≠ secure.

## 6. Dependencies and SBOM
Direct and (from lockfiles) transitive dependencies, version specs and resolved versions, dev/test scope,
pinning, licences when the archive contains them (composer.lock, vendored package manifests), purls,
CycloneDX 1.5 SBOM per project and for the portfolio. Hygiene findings (unpinned, conflicting versions,
internal version drift, end-of-life frameworks from a dated list) are heuristic.

## 7. Architecture
Import resolution per language (internal file vs. external package), module graph with adaptive depth,
layer classification from folder names (presentation / application / domain / data / infrastructure /
shared / test), dependency-direction violations, technology stack from dependencies and imports, API style,
database, integrations (hosts from URL literals), messaging, caching, auth, background processing,
deployment (Dockerfile, compose, IaC, CI), entry points and import paths from them ("main execution paths"
= static import paths, not runtime traces). Five Mermaid diagrams: system context, components (layers),
module dependencies, API integration, database ER (only with schema evidence). Solid arrows = observed;
dashed arrows = inferred.

## 8. Cross-project intelligence
- Exact duplicates: SHA-256 groups (files >= 64 bytes, vendor excluded), redundant bytes, cross-project groups.
- Near-duplicate files: one-permutation MinHash (32 bins) over token 5-shingles, LSH with 8 bands; estimated Jaccard >= `similar_file_threshold`.
- Project similarity matrix: content Jaccard and containment (shared file hashes), structure Jaccard (relative paths), near-duplicate file ratio, dependency Jaccard; `combined = 0.5 content + 0.2 structure + 0.15 near-dup + 0.15 dependencies`. Classifications require content/structure evidence - **name similarity is reported but never used alone**.
- Shared components: identical directory subtrees (Merkle hash, >= 3 files) in >= 2 projects.
- Repeated schemas (table names), repeated APIs (normalised endpoints), similar container/CI configuration.
- Common dependencies and a technology portfolio map.
- Activity/completeness: Git reflog or file timestamps older than two years relative to the newest activity, missing sources, missing README - always labelled as hypotheses.

## 9. Recommendations
Deterministic rules with priorities 1-4 and evidence: exposed credentials (P1), advisory-matching dependency
versions, high-risk code patterns, misconfigurations, missing tests, complexity hotspots, dependency hygiene,
consolidation of duplicate projects, extraction of shared components, documentation gaps, and a P1 item
whenever coverage is incomplete. Effort (S/M/L) is a rough heuristic.

## 10. Heuristic indices
Quality and security risk indices are **heuristic**, documented with their formula and inputs in each project's
`quality_json` / `risk_json`, and must not be read as objective measurements.
