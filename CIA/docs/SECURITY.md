# Security

CIA processes **untrusted input** (archives of other people's code). Its security model:

## 1. Nothing from the archive is executed
- No build, install, test run, script, macro or installer from the archive is ever executed.
- Python code is parsed with `ast` (never imported); other languages are tokenised/pattern-matched; XML is parsed with `defusedxml`; YAML with `safe_load`; TOML with `tomllib`. `setup.py` is read with regular expressions.
- Git metadata is read from the on-disk format (index, refs, reflog, config). `git` is never run inside an extracted repository because repository configuration (`core.fsmonitor`, hooks, filters) can execute commands.
- External linters run only with CIA's own configuration (`ruff --isolated`; ESLint with `config/eslint.cia.config.mjs` and config lookup disabled; pylint with an empty rcfile) because project configuration files of those tools can load plugins (code execution).
- Optional Microsoft D365 tooling (`xppc.exe`) runs only when explicitly configured **and** authorised (`d365.allow_compiler_runs: true`); database synchronisation and deployment are never executed.

## 2. Archive extraction defences
| Threat | Defence |
|---|---|
| Zip Slip / `../` traversal | entry names containing `..` are blocked; final paths are re-checked with `realpath` containment |
| Absolute / UNC / drive paths (`/etc`, `\\server`, `C:\`) | blocked (not silently re-rooted) |
| Symbolic links | link entries are never materialised; symlinks in directory input are not followed |
| Zip bombs | per-entry ratio limit, whole-archive ratio limit, total uncompressed size limit, actual bytes written are checked against the declared size, overlapping-entry detection |
| Excessive nesting / counts / time | `max_nested_depth`, `max_file_count`, `max_path_depth`, `max_extraction_seconds` |
| Disk exhaustion | free-space check before extraction with a safety margin |
| Windows-hostile names | reserved names (`CON`, `NUL`, `COM1` ...), invalid characters and trailing dots/spaces are sanitised; case-only collisions are renamed instead of overwritten; long paths use the `\\?\` prefix |
| Misleading names | bidirectional-override characters and double extensions (`invoice.pdf.exe`) are flagged |
| Encrypted entries | detected and reported (never brute-forced) |

Every blocked, encrypted, failed or skipped entry is recorded with its reason (database, dashboard, XLSX "Excluded Files"/"Failed Analysis" sheets and run events). Partially written files (`*.cia-part`) are removed on resume.

## 3. Secrets are never exposed
- Detected secret values are never stored. Findings keep a **masked** evidence line (`AKIA****************`, `[REDACTED value, 24 chars]`) and an HMAC fingerprint keyed with a per-installation random key (`data\.cia_mask_key`) to correlate identical secrets without making them brute-forceable.
- Logs never contain secret values. The evidence viewer redacts credential-looking values in every displayed line and masks lines that carry secret findings.
- Reports only use masked evidence. Redaction is idempotent (already-masked text is not re-masked).
- Detection is not exhaustive: absence of findings does not mean absence of secrets.

## 4. Local-only dashboard
- Binds to `127.0.0.1` by default; any other address requires `server.allow_remote: true`.
- Only loopback `Host` headers are accepted (DNS-rebinding protection); foreign `Origin` headers are refused; no CORS.
- Every state-changing request needs the per-installation token (`X-CIA-Token`, stored in `data\.cia_api_token`) that the dashboard pages carry; other websites cannot obtain it (cross-site request forgery protection).
- Strict Content-Security-Policy, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`; all data is inserted as text, never as HTML.
- File access through the API is limited to the run's extraction root (evidence viewer) and to registered report files (downloads).
- Uploads accept `.zip` only (signature checked), are size-limited and written with sanitised names.

## 5. No data leaves the machine by default
- The AI layer is disabled by default (`ai.enabled: false`, `provider: none`). The pipeline only builds local packets.
- Sending requires: enabling the layer, a configured provider and credential, and an explicit per-project confirmation (`cia ai run ... --confirm-send` or the dashboard dialog) after a disclosure listing exactly which excerpts (paths, line ranges, sizes) would be sent.
- Packets exclude files matching `ai.never_send_patterns` and every file with a secret finding; excerpts are redacted twice. Every transmission is recorded in the `ai_analyses` table and `ai_audit.jsonl` (hash of the request, sizes, files, model, timestamps).
- External tools are told not to use the network (`tools.allow_network: false`): trivy `--skip-db-update --offline-scan`, semgrep with local rules and `--metrics=off`, osv-scanner `--offline-vulnerabilities` (uses its cached OSV database and does not refresh it), checkov `--skip-download` (bundled policies only). Set `tools.allow_network: true` to let trivy/osv-scanner download or refresh their vulnerability databases; the database date/cache timestamp is then recorded in the report.
- Live-database SCA: when trivy or osv-scanner runs, dependencies are checked against a real, dated vulnerability database, and CIA's embedded curated advisory list is used only as an offline fallback for packages the scanner did not report. osv-scanner runs with `--no-resolve` (no network transitive resolution); CIA never sends source or dependency data to an external API.
- Secret verification is **offline only**: CIA checks a candidate secret's shape locally (e.g. GitHub token CRC32 checksum, JWT structure) to split "confirmed format" from "heuristic". It never calls the issuing provider to test a secret, and the raw secret value is never logged, stored or transmitted — only a masked form and a keyed fingerprint are kept.

## 6. Reporting a vulnerability in CIA
Treat CIA's workspace and database as sensitive: they contain the extracted source code. Keep them on an encrypted disk, delete runs you no longer need (`cia delete <RUN-ID>`), and do not expose the dashboard on a network.
