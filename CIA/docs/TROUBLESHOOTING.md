# Troubleshooting

Start with `cia doctor` (or `.venv\Scripts\cia.exe doctor`): it checks Python, packages, disk space, the database, the port and optional tools. Logs are in `logs\cia.log` (rotating) and `logs\worker-<RUN-ID>.log` (one per background analysis).

| Symptom | Cause / fix |
|---|---|
| `install.bat`: "Python 3.11 or newer was not found" | Install Python from python.org and tick "Add python.exe to PATH", or install the `py` launcher. Open a new window afterwards. |
| `install.bat`: dependency installation failed | No internet / proxy. Set `HTTPS_PROXY` and retry. Corporate TLS interception: `pip config set global.cert <path-to-corporate-ca.pem>`. |
| Dashboard does not open | Check the console window for the actual URL - if port 8000 was busy CIA uses 8001-8010. Or start with another port: `cia serve --port 8765`. |
| "Host not allowed" (400) | Open CIA via `http://127.0.0.1:<port>` or `http://localhost:<port>`, not via the machine name/IP. |
| 403 "missing or invalid token" | The page is stale (the token is per installation). Reload the page. |
| After an update a dashboard page still looks or behaves like the old version | The browser kept the old CSS/JS. Since 2026-12-17 every static link carries a version token (`?v=...`) that changes with the files, so this should no longer happen once the server has been restarted after the update. If it does, press Ctrl+F5 on the page. |
| "Browse..." button says no display / tkinter missing | Use the server-side folder browser, paste the path, or drag-and-drop the ZIP onto the page. |
| Validation fails: "not enough free disk space" | Choose a workspace on a bigger drive (dashboard "Workspace" field or `cia analyze --workspace E:\cia-work`), or free space. |
| Validation fails: "exceeds limits.max_total_uncompressed_bytes" / "compression ratio" | Either the archive really is a zip bomb or it is unusually large/compressible. Inspect with `cia validate <zip>`; raise the limit in `config\cia.yaml` only if you trust the archive. |
| Entries "blocked" / "encrypted" / "failed" | Listed with reasons in the dashboard (run page, events), XLSX "Excluded Files"/"Failed Analysis" and `cia status <RUN-ID>`. Encrypted entries need the password outside CIA (extract them yourself, then analyse the folder: `cia analyze D:\extracted\folder`). |
| Path-too-long errors on Windows | CIA uses `\\?\` long paths for extraction; tools you open the files with may not. Use a short workspace path such as `D:\w`. Enable Windows long paths (Group Policy "Enable Win32 long paths") if needed. |
| Analysis was interrupted (PC restart, window closed, Ctrl+C) | `cia runs` shows it as `interrupted`/`cancelled`. Resume with `cia resume <RUN-ID>` or the dashboard's Resume button. Extraction, inventory and analysis continue where they stopped; completed phases are not repeated. |
| Run shows "running" but nothing happens | The worker process died. Restarting the dashboard (or `cia runs`) marks it `interrupted`; then resume it. Look at `logs\worker-<RUN-ID>.log`. |
| Analysis is slow / the PC is sluggish | Lower `analysis.workers` to 1; disable heavy external tools (`tools.semgrep: false`, `tools.trivy: false`). Keep the workspace on an SSD and exclude it from real-time antivirus scanning if your policy allows (antivirus scanning every extracted file is the most common cause of slow extraction on Windows). |
| Many files "excluded" | By design for vendor/generated directories and files over the size limit; see `exclusion_reason`. Change `analysis.excluded_dir_names`, `analyze_excluded_dirs`, `max_source_file_bytes` if you need them analysed. |
| Report says INCOMPLETE | The banner lists every unmet condition (partially analysed / failed files, blocked or encrypted entries, failed phases). This is intentional: CIA never claims full coverage it did not achieve. |
| An external tool shows "missing" | It is not installed (CIA never installs tools). Install it and make sure it is on `PATH` or set `tools.paths`. `cia tools` lists what was found. |
| Organisation rules (`d365.custom_rules_file`) produced no findings | Run `cia check-rules` (`.\.venv\Scripts\cia.exe check-rules`): it shows each rule as OK or ERROR (unknown key, bad regular expression, reserved id prefix ...). Rules check only custom models by default (`custom_only: true`). The run log has a `d365_custom_rules` warning when the file could not be used. |
| A process from `d365.process_catalog_file` is missing, or a standard process lost components | Run `cia check-processes --show` (`.\.venv\Scripts\cia.exe check-processes --show`): it shows each process as OK or ERROR and every standard name that the file moves to another process. A process appears in the reports only when a custom element is named in it or references one of its names. The run log has a `d365_process_catalog` warning when the file could not be used. |
| trivy reports no vulnerabilities | Without network access trivy cannot download its database (`tools.allow_network: false`). Check the tool run details in the report: the database date is shown only when trivy reported it. |
| Database problems | `cia db check`; restore the latest backup with `cia db restore data\backups\cia-<date>.db` (stop CIA first). Make regular backups with `cia db backup`. |
| AI analysis: "provider not available" | AI is off by default. Enable it in `config\cia.yaml`, install `requirements-ai.txt`, set `ANTHROPIC_API_KEY` (or `ant auth login`). A Claude Code subscription alone does not provide API access. |
