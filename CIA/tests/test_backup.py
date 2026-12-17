"""Full backup and restore (cia backup / cia restore, backup_cia.bat / restore_cia.bat)."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cia.d365.sample import write_synthetic_d365_repo
from cia.services import backup as bk
from cia.services.backup import BackupError, create_backup, read_manifest, restore_backup

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]


def _runs(db: Path) -> int:
    con = sqlite3.connect(str(db))
    try:
        return con.execute("SELECT count(*) FROM analysis_runs").fetchone()[0]
    finally:
        con.close()


@pytest.fixture
def populated_home(cia_home, run_pipeline_for, tmp_path):
    src = write_synthetic_d365_repo(tmp_path / "src" / "CIAXDynamics")
    z = tmp_path / "in" / "p.zip"
    z.parent.mkdir(parents=True)
    with zipfile.ZipFile(z, "w") as f:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                f.write(p, "portfolio/" + p.relative_to(src.parent).as_posix())
    run_id = run_pipeline_for(z, phases=PHASES)
    home = cia_home.home_path
    (home / "config").mkdir(exist_ok=True)
    (home / "config" / "cia.yaml").write_text("d365:\n  required_label_languages: [ar]\n", encoding="utf-8")
    (home / "config" / "govx_rules.yaml").write_text("version: 1\nrules: []\n", encoding="utf-8")
    (cia_home.reports_dir / run_id).mkdir(parents=True, exist_ok=True)
    (cia_home.reports_dir / run_id / "report.txt").write_text("report", encoding="utf-8")
    (cia_home.uploads_dir / "upload.zip").write_bytes(b"PK-upload")
    (cia_home.logs_dir / "cia.log").write_text("log line\n", encoding="utf-8")
    (cia_home.data_dir / ".cia_mask_key").write_text("ab" * 32, encoding="ascii")
    (cia_home.data_dir / ".cia_api_token").write_text("x" * 40, encoding="ascii")
    (cia_home.workspace_dir / run_id / "extracted" / "half.cia-part").write_bytes(b"partial")
    return cia_home, run_id


def test_backup_contains_everything_and_a_manifest(populated_home, tmp_path):
    settings, run_id = populated_home
    target = create_backup(settings, tmp_path / "backups", log=lambda _m: None)
    assert target.parent == tmp_path / "backups" and target.name.startswith("CIA-backup-")
    m = read_manifest(target)
    assert m["schema"] == "cia-backup/1" and m["home"] == str(settings.home_path.resolve())
    assert m["database"]["runs"] == 1 and m["database"]["integrity"] == "ok"
    assert _runs(target / "database" / "cia.db") == 1
    assert (target / "config" / "govx_rules.yaml").read_text(encoding="utf-8").startswith("version: 1")
    assert (target / "reports" / run_id / "report.txt").exists()
    ws = target / "data" / "workspaces" / run_id
    assert (ws / "outputs" / "d365_summary.json").exists() and any((ws / "extracted").rglob("*.xml"))
    assert not list(ws.rglob("*.cia-part"))  # partially written files are skipped
    assert (target / "data" / "uploads" / "upload.zip").read_bytes() == b"PK-upload"
    assert (target / "logs" / "cia.log").exists() and (target / "data" / ".cia_mask_key").exists()
    assert not (target / "data" / ".cia_api_token").exists() and not (target / "data" / "backups").exists()
    assert all(m["parts"][p]["included"] for p in ("config", "reports", "workspaces", "uploads", "logs"))
    assert m["parts"]["workspaces"]["files"] > 40


def test_backup_options_and_refusals(populated_home, tmp_path, monkeypatch):
    settings, run_id = populated_home
    target = create_backup(settings, tmp_path / "b2", include_uploads=False, include_sources=False, include_logs=False, log=lambda _m: None)
    ws = target / "data" / "workspaces" / run_id
    assert (ws / "outputs").is_dir() and not (ws / "extracted").exists()
    assert not (target / "data" / "uploads").exists() and not (target / "logs").exists()
    m = read_manifest(target)
    assert not m["parts"]["uploads"]["included"] and "left out" in m["parts"]["workspaces"]["note"]

    with pytest.raises(BackupError, match="inside the CIA folder"):
        create_backup(settings, settings.home_path / "backups-here", log=lambda _m: None)
    monkeypatch.setattr(bk, "active_runs", lambda _s: [run_id])
    with pytest.raises(BackupError, match="still running"):
        create_backup(settings, tmp_path / "b3", log=lambda _m: None)
    assert create_backup(settings, tmp_path / "b3", allow_active=True, log=lambda _m: None).exists()


def test_restore_brings_everything_back_and_keeps_newer_files(populated_home, run_pipeline_for, tmp_path):
    settings, run_id = populated_home
    target = create_backup(settings, tmp_path / "backups", log=lambda _m: None)
    # after the backup: a second run, a changed config, a lost report, a new report, a lost mask key
    src_zip = next((tmp_path / "in").glob("*.zip"))
    run_pipeline_for(src_zip, phases=PHASES)
    assert _runs(settings.database_path) == 2
    (settings.home_path / "config" / "cia.yaml").write_text("changed: true\n", encoding="utf-8")
    (settings.reports_dir / run_id / "report.txt").unlink()
    (settings.reports_dir / "newer.txt").write_text("newer", encoding="utf-8")
    (settings.data_dir / ".cia_mask_key").unlink()

    summary = restore_backup(settings, target, log=lambda _m: None)
    assert _runs(settings.database_path) == 1 and summary["restored"]["database"] == 1
    assert "required_label_languages" in (settings.home_path / "config" / "cia.yaml").read_text(encoding="utf-8")
    assert (settings.reports_dir / run_id / "report.txt").read_text(encoding="utf-8") == "report"
    assert (settings.reports_dir / "newer.txt").exists()  # restore never deletes
    assert (settings.data_dir / ".cia_mask_key").read_text(encoding="ascii") == "ab" * 32
    safety = Path(summary["safety_copy"])
    assert _runs(safety / "cia.db") == 2 and (safety / "config" / "cia.yaml").read_text(encoding="utf-8") == "changed: true\n"


def test_restore_refusals(populated_home, tmp_path, monkeypatch):
    settings, run_id = populated_home
    target = create_backup(settings, tmp_path / "backups", log=lambda _m: None)
    with pytest.raises(BackupError, match="not a CIA backup"):
        restore_backup(settings, tmp_path, log=lambda _m: None)
    monkeypatch.setattr(bk, "dashboard_pid", lambda _s: 4242)
    with pytest.raises(BackupError, match="dashboard is running"):
        restore_backup(settings, target, log=lambda _m: None)
    monkeypatch.setattr(bk, "dashboard_pid", lambda _s: None)
    monkeypatch.setattr(bk, "active_runs", lambda _s: [run_id])
    with pytest.raises(BackupError, match="is running"):
        restore_backup(settings, target, log=lambda _m: None)
    monkeypatch.setattr(bk, "active_runs", lambda _s: [])

    m = json.loads((target / "cia_backup.json").read_text(encoding="utf-8"))
    m["home"] = str(tmp_path / "elsewhere")
    (target / "cia_backup.json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(BackupError, match="same folder"):
        restore_backup(settings, target, log=lambda _m: None)
    m["home"] = str(settings.home_path.resolve())
    (target / "cia_backup.json").write_text(json.dumps(m), encoding="utf-8")
    with open(target / "database" / "cia.db", "ab") as fh:  # damaged / changed database copy
        fh.write(b"x")
    with pytest.raises(BackupError, match="does not match the SHA-256"):
        restore_backup(settings, target, log=lambda _m: None)
    assert _runs(settings.database_path) == 1  # nothing was changed


def test_cli_backup_and_restore(populated_home, tmp_path):
    from cia.cli import app

    settings, _run_id = populated_home
    runner = CliRunner()
    res = runner.invoke(app, ["backup", str(tmp_path / "cli-backups"), "--no-uploads"])
    assert res.exit_code == 0, res.output
    assert "Backup written to:" in res.output and "uploads    left out" in res.output and "protected place" in res.output
    target = next((tmp_path / "cli-backups").glob("CIA-backup-*"))
    res = runner.invoke(app, ["restore", str(target)], input="n\n")
    assert res.exit_code == 1 and "1 analysis run(s)" in res.output
    res = runner.invoke(app, ["restore", str(target), "--yes"])
    assert res.exit_code == 0, res.output
    assert "Restore finished: database (1)" in res.output
    res = runner.invoke(app, ["restore", str(tmp_path), "--yes"])
    assert res.exit_code == 1 and "not a CIA backup folder" in res.output


@pytest.mark.parametrize("name, command", [("backup_cia.bat", "-m cia backup %*"), ("restore_cia.bat", "-m cia restore %*")])
def test_batch_files(name, command):
    """The batch files call the CLI like the other .bat files; no bare parenthesis inside an if ( ... ) block."""
    text = (Path(__file__).resolve().parents[1] / name).read_text(encoding="ascii")
    assert 'cd /d "%~dp0"' in text and 'set "CIA_HOME=%~dp0"' in text and command in text
    assert 'if not exist ".venv\\Scripts\\python.exe"' in text and "if errorlevel 1 (" in text
    depth = 0
    for line in text.splitlines():
        s = line.strip()
        if depth and s.lower().startswith("echo"):
            assert "(" not in s and ")" not in s, f"{name}: parenthesis inside a block breaks cmd.exe: {s}"
        if s.endswith("("):
            depth += 1
        elif s == ")":
            depth -= 1
    assert depth == 0
