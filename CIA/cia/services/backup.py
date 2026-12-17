"""Full backup and restore of a CIA installation's data.

A backup is a plain folder ``CIA-backup-<UTC timestamp>`` with:

* ``database/cia.db``  consistent copy made with SQLite's backup API (safe while the dashboard is open);
* ``config/``          every configuration file (cia.yaml, organisation rules, process catalogs, ...);
* ``reports/``         every generated report;
* ``data/workspaces/`` per-run workspaces: outputs, AI packets and the extracted archive contents
                       (``--no-sources`` leaves the extracted contents out; the evidence viewer then cannot show code);
* ``data/uploads/``    archives uploaded through the dashboard (``--no-uploads`` leaves them out);
* ``data/.cia_mask_key`` the key that makes secret fingerprints stable across runs;
* ``logs/``            log files (``--no-logs`` leaves them out; never restored over current logs);
* ``cia_backup.json``  manifest: what is included, sizes, the database SHA-256 and what is NOT included.

Not included: the dashboard's PID/info files and API token (recreated automatically), ``data/backups`` (earlier
database backups) and partially written ``*.cia-part`` files. Folders analysed in place (directory input) stay
where they are; the manifest lists them.

Restore copies the backup back into the same CIA home (the database stores absolute paths). It never deletes
files: newer files are kept. Before it changes anything it saves the current database and configuration under
``data/backups/pre-restore-<timestamp>/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cia import __version__
from cia.archive.safety import long_path
from cia.core.config import CIASettings
from cia.core.timeutil import iso, utcnow

MANIFEST = "cia_backup.json"
SCHEMA = "cia-backup/1"
MASK_KEY = ".cia_mask_key"
PARTIAL_SUFFIX = ".cia-part"


class BackupError(Exception):
    """A backup or restore was refused or failed; the message says why and what to do."""


def _parts(settings: CIASettings) -> dict[str, tuple[Path, str]]:
    """Folder parts: name -> (source folder, path inside the backup)."""
    return {
        "config": (settings.home_path / "config", "config"),
        "reports": (settings.reports_dir, "reports"),
        "workspaces": (settings.workspace_dir, "data/workspaces"),
        "uploads": (settings.uploads_dir, "data/uploads"),
        "logs": (settings.logs_dir, "logs"),
    }


def default_destination(settings: CIASettings) -> Path:
    """Windows: <drive of the CIA home>\\CIA-backups (outside the CIA folder). Elsewhere: a sibling folder."""
    home = settings.home_path.resolve()
    if os.name == "nt" and home.anchor:
        return Path(home.anchor) / "CIA-backups"
    return home.parent / "CIA-backups"


def _ro(db: Path) -> sqlite3.Connection:
    """Read-only connection (URI form works with Windows drive letters and spaces)."""
    return sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def dashboard_pid(settings: CIASettings) -> int | None:
    """PID of a running CIA dashboard of this home, or None."""
    from cia.services.server import _looks_like_cia, pid_file

    pf = pid_file(settings)
    if not pf.exists():
        return None
    try:
        import psutil

        pid = int(pf.read_text(encoding="ascii").strip())
        proc = psutil.Process(pid)
        return pid if proc.is_running() and _looks_like_cia(proc) else None
    except Exception:  # noqa: BLE001 - unreadable PID file or process gone: not running
        return None


def active_runs(settings: CIASettings) -> list[str]:
    """IDs of queued or running analyses (read without the ORM, so an old or damaged database still answers)."""
    db = settings.database_path
    if not db.exists():
        return []
    try:
        con = _ro(db)
        try:
            return [r[0] for r in con.execute("SELECT id FROM analysis_runs WHERE status IN ('queued', 'running')")]
        finally:
            con.close()
    except sqlite3.Error:
        return []


def _external_sources(db: Path) -> list[str]:
    try:
        con = _ro(db)
        try:
            return sorted({r[0] for r in con.execute("SELECT source_path FROM analysis_runs WHERE source_kind = 'directory'") if r[0]})
        finally:
            con.close()
    except sqlite3.Error:
        return []


def _db_facts(db: Path) -> dict[str, Any]:
    con = _ro(db)
    try:
        ok = con.execute("PRAGMA integrity_check").fetchone()
        runs = con.execute("SELECT count(*) FROM analysis_runs").fetchone()[0]
    finally:
        con.close()
    h = hashlib.sha256()
    with db.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return {"integrity": ok[0] if ok else "unknown", "runs": runs, "size_bytes": db.stat().st_size, "sha256": h.hexdigest()}


def _folder_size(src: Path, skip_dir: Callable[[str], bool]) -> int:
    total = 0
    if not src.is_dir():
        return 0
    base = long_path(src)
    for root, dirs, files in os.walk(base):
        rel = os.path.relpath(root, base)
        dirs[:] = [d for d in dirs if not skip_dir(os.path.normpath(os.path.join(rel, d)))]
        for f in files:
            if not f.endswith(PARTIAL_SUFFIX):
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    return total


def _copy_tree(src: Path, dst: Path, skip_dir: Callable[[str], bool] = lambda _rel: False) -> tuple[int, int]:
    """Copy every file of ``src`` into ``dst`` (merging, overwriting same-name files). Returns (files, bytes)."""
    files = size = 0
    if not src.is_dir():
        return 0, 0
    base, out_base = long_path(src), long_path(dst)
    for root, dirs, names in os.walk(base):
        rel = os.path.relpath(root, base)
        dirs[:] = [d for d in dirs if not skip_dir(os.path.normpath(os.path.join(rel, d)))]
        out_dir = out_base if rel == "." else os.path.join(out_base, rel)
        os.makedirs(out_dir, exist_ok=True)
        for name in names:
            if name.endswith(PARTIAL_SUFFIX):
                continue
            s = os.path.join(root, name)
            if os.path.islink(s):
                continue
            shutil.copy2(s, os.path.join(out_dir, name))
            files += 1
            size += os.path.getsize(s)
    return files, size


def _is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _fmt(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{n} B"


def create_backup(settings: CIASettings, dest_root: Path | None = None, *, include_uploads: bool = True, include_sources: bool = True,
                  include_logs: bool = True, allow_active: bool = False, log: Callable[[str], None] = print) -> Path:
    """Write a full backup folder under ``dest_root`` and return its path."""
    dest_root = Path(dest_root) if dest_root else default_destination(settings)
    home = settings.home_path
    if _is_inside(dest_root, home):
        raise BackupError(f"the backup folder {dest_root} is inside the CIA folder {home}; choose a folder outside it "
                          f"(for example {default_destination(settings)})")
    running = active_runs(settings)
    if running and not allow_active:
        raise BackupError(f"analysis {', '.join(running)} is still running; wait until it finishes or stop it, then back up again "
                          "(--allow-running backs up anyway, but that run's files may be incomplete)")

    def skip_sources(rel: str) -> bool:  # <RUN>/extracted at the first level of the workspaces folder
        parts = Path(rel).parts
        return not include_sources and len(parts) == 2 and parts[1] == "extracted"

    selected = {"config": True, "reports": True, "workspaces": True, "uploads": include_uploads, "logs": include_logs}
    parts = _parts(settings)
    needed = sum(_folder_size(src, skip_sources if name == "workspaces" else (lambda _r: False))
                 for name, (src, _rel) in parts.items() if selected[name])
    needed += settings.database_path.stat().st_size if settings.database_path.exists() else 0
    dest_root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(dest_root).free
    if free < needed * 1.05 + 50 * 1024 * 1024:
        raise BackupError(f"not enough free space in {dest_root}: about {_fmt(needed)} needed, {_fmt(free)} free")

    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    target = dest_root / f"CIA-backup-{stamp}"
    if target.exists():
        raise BackupError(f"{target} already exists; wait a second and try again")
    target.mkdir()
    manifest: dict[str, Any] = {"schema": SCHEMA, "created_at": iso(utcnow()), "cia_version": __version__, "home": str(home.resolve()),
                                "options": {"uploads": include_uploads, "sources": include_sources, "logs": include_logs,
                                            "allow_running": allow_active}, "running_at_backup": running, "parts": {}}
    # database: consistent online copy
    if settings.database_path.exists():
        from cia.database.session import backup_database

        log("Database: consistent copy ...")
        made = backup_database(settings.database_path, target / "database")
        db_copy = made.with_name("cia.db")
        made.rename(db_copy)
        manifest["database"] = {"file": "database/cia.db", **_db_facts(db_copy)}
        manifest["external_sources_not_included"] = _external_sources(db_copy)
    else:
        manifest["database"] = None
        manifest["external_sources_not_included"] = []
    # folders
    for name, (src, rel) in parts.items():
        if not selected[name]:
            manifest["parts"][name] = {"included": False}
            log(f"{name}: left out (option)")
            continue
        log(f"{name}: copying {src} ...")
        files, size = _copy_tree(src, target / rel, skip_sources if name == "workspaces" else (lambda _r: False))
        manifest["parts"][name] = {"included": True, "path": rel, "files": files, "bytes": size}
        if name == "workspaces" and not include_sources:
            manifest["parts"][name]["note"] = "extracted archive contents (<RUN>/extracted) left out"
    key = settings.data_dir / MASK_KEY
    if key.exists():
        (target / "data").mkdir(parents=True, exist_ok=True)
        shutil.copy2(key, target / "data" / MASK_KEY)
    manifest["mask_key"] = key.exists()
    manifest["not_included"] = ["dashboard PID/info files and API token (recreated automatically)", "data/backups (earlier database backups)",
                                "partially written *.cia-part files", "folders analysed in place (see external_sources_not_included)"]
    (target / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return target


def read_manifest(backup_dir: Path) -> dict[str, Any]:
    path = Path(backup_dir) / MANIFEST
    if not path.exists():
        raise BackupError(f"{backup_dir} is not a CIA backup folder (no {MANIFEST})")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"{path} cannot be read: {exc}") from exc
    if manifest.get("schema") != SCHEMA:
        raise BackupError(f"unsupported backup format {manifest.get('schema')!r} (expected {SCHEMA})")
    return manifest


def restore_backup(settings: CIASettings, backup_dir: Path, *, allow_other_home: bool = False, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Restore a backup made by ``create_backup`` into this CIA home. Returns a summary."""
    backup_dir = Path(backup_dir)
    manifest = read_manifest(backup_dir)
    home = settings.home_path.resolve()
    if os.path.normcase(str(manifest.get("home") or "")) != os.path.normcase(str(home)) and not allow_other_home:
        raise BackupError(f"this backup was made from {manifest.get('home')}, not {home}. The database stores absolute paths, so "
                          "restore it into the same folder (--other-home restores anyway; reports and evidence links may then not open)")
    pid = dashboard_pid(settings)
    if pid:
        raise BackupError(f"the CIA dashboard is running (PID {pid}); stop it first with stop_cia.bat")
    running = active_runs(settings)
    if running:
        raise BackupError(f"analysis {', '.join(running)} is running; wait until it finishes or stop it with stop_cia.bat")
    db_backup = backup_dir / "database" / "cia.db"
    if manifest.get("database") and not db_backup.exists():
        raise BackupError(f"{db_backup} is missing: the backup is incomplete")
    if db_backup.exists() and (manifest.get("database") or {}).get("sha256"):
        if _db_facts(db_backup)["sha256"] != manifest["database"]["sha256"]:
            raise BackupError(f"{db_backup} does not match the SHA-256 in {MANIFEST}: the backup was changed or damaged")

    # safety copy of what restore replaces: database and configuration
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    safety = settings.backups_dir / f"pre-restore-{stamp}"
    safety.mkdir(parents=True, exist_ok=True)
    if settings.database_path.exists():
        from cia.database.session import backup_database

        made = backup_database(settings.database_path, safety)
        made.rename(made.with_name("cia.db"))
    _copy_tree(settings.home_path / "config", safety / "config")
    log(f"Current database and configuration saved in {safety}")

    summary: dict[str, Any] = {"safety_copy": str(safety), "restored": {}}
    if db_backup.exists():
        from cia.database.session import restore_database

        log("Database: restoring ...")
        try:
            restore_database(db_backup, settings.database_path)
        except (ValueError, FileNotFoundError) as exc:
            raise BackupError(f"database not restored: {exc}") from exc
        summary["restored"]["database"] = (manifest.get("database") or {}).get("runs")
    for name, (dst, _rel) in _parts(settings).items():
        part = manifest.get("parts", {}).get(name) or {}
        if name == "logs" or not part.get("included"):
            continue
        log(f"{name}: restoring into {dst} ...")
        files, _size = _copy_tree(backup_dir / part["path"], dst)
        summary["restored"][name] = files
    if manifest.get("mask_key") and (backup_dir / "data" / MASK_KEY).exists():
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup_dir / "data" / MASK_KEY, settings.data_dir / MASK_KEY)
        summary["restored"]["mask_key"] = True
    return summary
