# Installation

CIA runs natively on Windows 10/11 with Python 3.11 or newer. Docker and WSL2 are optional and not needed.

## 1. Requirements

| Item | Requirement |
|---|---|
| Operating system | Windows 10/11 (also works on Linux; macOS untested) |
| Python | 3.11, 3.12 or 3.13 (64-bit) from <https://www.python.org/downloads/windows/> - tick **Add python.exe to PATH** |
| RAM | 8 GB minimum; 32 GB recommended for multi-GB archives |
| Disk | Free space of at least **3x the archive size** on the workspace drive (archive + extracted files + database + reports). CIA refuses to extract when free space minus the planned extraction size would fall below `limits.free_space_margin_bytes` (2 GiB by default). |
| Network | Only needed once, to download Python packages during installation. Analysis is fully offline. |

Optional tools that CIA uses **if they are already installed** (it never downloads or installs them):
`ruff`, `eslint`, `pylint`, `semgrep`, `gitleaks`, `trivy`, `syft`, and the Microsoft D365 F&O compiler `xppc.exe`.
`cia tools` shows which ones were found.

## 2. Install (double-click)

1. Copy the `CIA` folder to a local disk, e.g. `D:\CIA` (avoid very deep paths and OneDrive-synchronised folders).
2. Double-click **`install.bat`**. It:
   - finds Python 3.11+ (`py -3.13/3.12/3.11` or `python`),
   - creates `.venv` inside the CIA folder,
   - installs the pinned dependencies from `requirements-dev.txt` (runtime + test packages),
   - installs CIA itself (`pip install -e .`),
   - runs `cia init` (folders, SQLite database, `config\cia.yaml`) and `cia doctor`.
3. Read the `cia doctor` output: it shows Python, CPU/RAM, free disk space, database health, whether port 8000 is free and which optional tools were found.

## 3. Install (PowerShell, manual)

```powershell
cd D:\CIA
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
$env:CIA_HOME = "D:\CIA"
.\.venv\Scripts\cia.exe init
.\.venv\Scripts\cia.exe doctor
```

If your network needs a proxy, set it before installing: `$env:HTTPS_PROXY = "http://proxy.example:8080"`.

## 4. Start and stop

| Action | Double-click | PowerShell |
|---|---|---|
| Start the dashboard | `run_cia.bat` | `.\.venv\Scripts\cia.exe serve --open` |
| Stop the dashboard (and pause running analyses) | `stop_cia.bat` | `.\.venv\Scripts\cia.exe stop` |
| Analyse a ZIP without the dashboard | drag the ZIP onto `analyze_zip.bat` | `.\.venv\Scripts\cia.exe analyze "D:\Archives\software_portfolio.zip"` |
| Run the tests | `test_cia.bat` | `.\.venv\Scripts\python.exe -m pytest -q` |
| Back up everything (database, config, reports, workspaces, uploads, logs) | `backup_cia.bat` | `.\.venv\Scripts\cia.exe backup "E:\CIA-backups"` |
| Restore a backup (stop the dashboard first) | drag the `CIA-backup-...` folder onto `restore_cia.bat` | `.\.venv\Scripts\cia.exe restore "E:\CIA-backups\CIA-backup-<date>-<time>"` |

The dashboard listens on <http://127.0.0.1:8000> (localhost only). If port 8000 is already used by another program, CIA tries the next ports (8001-8010) and prints the actual URL in the console window.

## 5. Optional components

- **AI layer** (off by default): `.\.venv\Scripts\python.exe -m pip install -r requirements-ai.txt`, then see [USER_GUIDE.md](USER_GUIDE.md#optional-ai-assisted-analysis).
- **External scanners**: install them yourself (e.g. `pip install ruff semgrep` inside `.venv`, or the official gitleaks/trivy/syft Windows binaries on `PATH`, or set `tools.paths` in `config\cia.yaml`).
- **Docker** (optional): `docker compose up --build` in the CIA folder; put archives into `.\input` and open <http://127.0.0.1:8000>.

## 6. Update / uninstall

- Update: replace the folder contents (keep `data\`, `reports\`, `config\cia.yaml`), then run `install.bat` again.
- Uninstall: stop CIA and delete the folder. CIA writes nothing outside its folder except the workspace you choose for an analysis.
