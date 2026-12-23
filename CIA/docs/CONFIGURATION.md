# Configuration

CIA reads, in this order (later wins):

1. built-in defaults,
2. `config\cia.yaml` in the CIA folder (`cia init` writes it with every default; `config\cia.example.yaml` is a reference copy),
3. environment variables `CIA_<SECTION>__<KEY>` (double underscore), e.g. `$env:CIA_ANALYSIS__WORKERS = "3"`,
4. command-line flags (`--workers`, `--no-nested`, `--port`, ...) and dashboard options.

`CIA_HOME` sets the CIA folder (the batch files set it automatically). Relative paths are resolved against it.
Secrets are never stored in the configuration (the AI key is read from an environment variable at call time).

## Recommended profile for a 4-core / 32 GB Windows PC (the defaults)

```yaml
analysis:
  workers: 2            # analysis processes; 3 is fine on 4 cores if the PC is otherwise idle
  batch_size: 150       # files per worker task
  db_batch_size: 1000   # rows per SQLite transaction batch
  max_source_file_bytes: 2097152   # 2 MiB - larger files are inventoried and excluded (with reason)
  max_source_file_lines: 50000
tools:
  enabled: true         # external tools run one at a time, only if installed
```

## `server`
| Key | Default | Meaning |
|---|---|---|
| `host` | `127.0.0.1` | Bind address. Anything other than a loopback address requires `allow_remote: true`. |
| `port` | `8000` | Dashboard port. |
| `allow_remote` | `false` | Must be set explicitly to expose CIA on a network (not recommended). |
| `port_fallback_range` | `10` | If the port is busy, try the next N ports. |

## `paths`
`data_dir`, `database` (SQLite file), `workspace_dir` (default location for extraction; can be chosen per analysis), `uploads_dir`, `reports_dir`, `logs_dir`, `backups_dir`.

## `limits` (archive safety)
| Key | Default | Protects against |
|---|---|---|
| `max_archive_size_bytes` | 64 GiB | unexpectedly huge input |
| `max_total_uncompressed_bytes` | 120 GiB | zip bombs / disk exhaustion (whole archive incl. nested) |
| `max_file_size_bytes` | 4 GiB | single huge entries |
| `max_compression_ratio` | 250 | per-entry zip bombs (checked for entries >= `ratio_check_min_bytes`, 8 MiB) |
| `max_total_compression_ratio` | 150 | whole-archive zip bombs |
| `max_nested_depth` | 2 | ZIP-in-ZIP recursion |
| `process_nested_archives` | `true` | expand nested `.zip` files (`--no-nested` to disable) |
| `max_nested_archive_size_bytes` | 2 GiB | very large nested archives (recorded, not expanded) |
| `max_file_count` | 3,000,000 | entry-count exhaustion |
| `max_extraction_seconds` | 28,800 (8 h) | runaway extraction; the run stops and is resumable |
| `max_path_depth` / `max_path_length` | 64 / 1024 | path exhaustion |
| `free_space_margin_bytes` | 2 GiB | minimum free disk space that must remain after extraction |
| `chunk_size_bytes` | 1 MiB | streaming buffer size |

## `analysis`
| Key | Default | Meaning |
|---|---|---|
| `workers` | 2 | analysis worker processes (spawned, bounded) |
| `excluded_dir_names` | node_modules, vendor, dist, build, bin, obj, target, .git, venv, ... | inventoried but not content-analysed (each file gets the reason). Python virtualenvs (`pyvenv.cfg`) and NuGet `packages\` folders are also detected by content. |
| `generated_file_patterns` | `*.min.js`, `*.map`, `*.designer.cs`, lock files, ... | inventoried, not analysed (lock files are still parsed for dependencies) |
| `analyze_excluded_dirs` / `analyze_generated_files` | `false` | include them in deep analysis |
| `use_analysis_cache` | `true` | content-addressed result cache: unchanged files are not re-parsed in later runs |
| `per_file_time_budget_seconds` / `batch_timeout_seconds` | 20 / 600 | hang protection; a hung file is isolated and recorded as failed |
| `interprocedural_taint` / `interproc_max_files` | `true` / 2000 | Python-only cross-file taint (security P3-2): follows request input across function calls within a project (read-only AST). Set `false` to skip it; `interproc_max_files` caps how many Python files per project are analysed |
| `similarity_enabled`, `similar_file_threshold` (0.80), `project_similarity_threshold` (0.30), `max_lsh_bucket_size` | | cross-project intelligence |
| `long_function_lines` (80), `high_complexity` (15), `very_high_complexity` (30), `deep_nesting` (5), `long_file_lines` (1000), `max_function_params` (7) | | quality thresholds |

## `tools`
`enabled`, per-tool switches (`ruff`, `eslint`, `radon`, `pylint` (off), `semgrep`, `gitleaks`, `trivy`, `osv_scanner`, `checkov`, `syft`), `timeout_seconds`, `allow_network` (default `false`: tools are told not to download databases/rules), `paths` (explicit executable locations, e.g. `{gitleaks: "C:/tools/gitleaks.exe"}`).

**IaC / container misconfiguration (`checkov`).** When Checkov is installed, CIA scans Dockerfiles, Compose, Kubernetes, Terraform, CloudFormation and more against Checkov's bundled policies and records each failed check as a `misconfiguration` finding with its check id and remediation guideline. It runs offline (`--skip-download`). Trivy's misconfiguration scanner feeds the same category when Trivy is installed.

**Live dependency-vulnerability scanning (SCA).** `trivy` and `osv-scanner` check dependencies against a real, dated vulnerability database; when either runs, CIA's embedded curated advisory list becomes an offline fallback (duplicates removed). `osv-scanner` uses its cached OSV database and only downloads/refreshes it when `allow_network: true`, so run once with `allow_network: true` to fetch the database (it is then reused offline). The database date / cache timestamp is recorded in each run's report. If neither tool is installed, dependency vulnerability coverage falls back to the small curated list, which is **not** a vulnerability database.

## `ai` (optional, off by default)
| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | master switch |
| `provider` | `none` | `none` or `anthropic` |
| `model` | `claude-opus-5-5` | model id |
| `effort` | `high` | reasoning effort |
| `use_refusal_fallbacks` | `true` | server-side refusal fallback |
| `api_key_env` | `ANTHROPIC_API_KEY` | environment variable holding the key (an `ant auth login` profile also works with the default) |
| `require_confirmation` | `true` | every transmission needs `--confirm-send` / dashboard confirmation |
| `max_file_bytes`, `max_excerpt_lines`, `max_files_per_project`, `max_packet_chars`, `max_output_tokens` | | size limits |
| `never_send_patterns` | `*.env`, `*.pem`, `*.key`, `*secret*`, `appsettings*.json`, ... | files never included in packets |

## `reports`
`formats` (`pdf, docx, xlsx, html, json, sbom`), `max_excel_rows` (1,000,000 - the full inventory is also written as CSV), `max_html_findings`, `max_docx_findings_per_project`, `organization_name`.

## `d365` (Dynamics 365 Finance & Operations)
| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | run the D365 phase when D365 content is present |
| `xppc_path`, `packages_dir`, `reference_packages_dir`, `build_tools_path` | empty | locations of Microsoft tooling on a D365 development VM |
| `allow_compiler_runs` | `false` | external compiler / best-practice runs must be explicitly authorised. Database synchronisation and deployment are never executed. |
| `compiler_timeout_seconds` | 3600 | |
| `custom_rules_file` | empty | YAML file with organisational rules (naming, metadata properties, X++ patterns, forbidden references), resolved against the CIA folder. Empty: only the built-in rules run. Format and example: [D365_FO.md section 8](D365_FO.md) and `config/d365_custom_rules.example.yaml`; check a file with `cia check-rules` (Windows: `.\.venv\Scripts\cia.exe check-rules`). |
| `process_catalog_file` | empty | YAML file that adds business processes, adds names to built-in processes and names the organisation's own elements (patterns allowed), resolved against the CIA folder. Empty: only the built-in process list. Format and example: [D365_FO.md section 9](D365_FO.md) and `config/d365_processes.example.yaml`; check a file with `cia check-processes` (`--show` lists every process). |
| `sod_rules_file` | empty | YAML business SoD matrix (pairs of conflicting duty/privilege name patterns), resolved against the CIA folder. Enables rule-based role-level SoD conflicts (SEC-D365-006). Empty: only the name-based candidate (SEC-D365-003) runs. Format and example: [D365_FO.md section 10](D365_FO.md) and `config/d365_sod_rules.example.yaml`; check with `cia check-sod` (`--show` prints each rule's sides). |
| `user_role_assignments_file` | empty | `user,role` CSV export (e.g. `SysUserRole`), resolved against the CIA folder. Adds user-level SoD conflicts (SEC-D365-007) on top of `sod_rules_file`. Example: `config/d365_user_role_assignments.example.csv`; check with `cia check-sod --assignments <csv>`. |
| `required_label_languages` | empty | languages every label file must provide, e.g. `[ar]` (matches `ar` and any `ar-*` such as `ar-EG`) or `[ar-EG]` (exactly that). Each label file without one of them is reported as MD-LBL-003. Empty: only gaps between languages a label file already has are reported (MD-LBL-002). |
| `standard_publishers`, `standard_packages` | Microsoft defaults | used to tell standard from custom models |
