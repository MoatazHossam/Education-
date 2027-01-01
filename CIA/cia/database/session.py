"""Engine / session management, initialisation, backup, restore and integrity checks."""

from __future__ import annotations

import shutil
import sqlite3
import threading
from contextlib import contextmanager
from cia.core.timeutil import utcnow
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from cia.database.models import SCHEMA_VERSION, Base, SchemaMeta

_ENGINES: dict[str, Engine] = {}
_LOCK = threading.Lock()


def _set_pragmas(dbapi_conn, _record) -> None:  # pragma: no cover - exercised implicitly
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=60000")
    cur.execute("PRAGMA temp_store=FILE")
    cur.execute("PRAGMA cache_size=-65536")  # 64 MiB page cache max
    cur.close()


def get_engine(db_path: Path | str) -> Engine:
    key = str(Path(db_path).resolve())
    with _LOCK:
        eng = _ENGINES.get(key)
        if eng is None:
            Path(key).parent.mkdir(parents=True, exist_ok=True)
            eng = create_engine(
                f"sqlite:///{key}",
                future=True,
                connect_args={"timeout": 60, "check_same_thread": False},
            )
            event.listen(eng, "connect", _set_pragmas)
            _ENGINES[key] = eng
        return eng


def dispose_engine(db_path: Path | str) -> None:
    key = str(Path(db_path).resolve())
    with _LOCK:
        eng = _ENGINES.pop(key, None)
    if eng is not None:
        eng.dispose()


def init_db(db_path: Path | str) -> Engine:
    import cia.database.models_d365  # noqa: F401  (registers the D365 tables on Base)

    eng = get_engine(db_path)
    Base.metadata.create_all(eng)
    # create_all only builds a table's indexes when it first creates that table, so indexes added to the
    # models in a later version are missing from databases created by an earlier one. Create any such
    # missing indexes now (idempotent). This matters for the foreign-key indexes that keep a run delete
    # fast: without them SQLite does a full-table scan of files/components for every cascaded row, so
    # deleting a run from a large database takes minutes and holds the write lock (seen as the dashboard's
    # delete hanging and other operations failing with "database is locked").
    with eng.begin() as conn:
        for table in Base.metadata.tables.values():
            for index in table.indexes:
                index.create(bind=conn, checkfirst=True)
    with Session(eng) as s:
        meta = s.get(SchemaMeta, "schema_version")
        if meta is None:
            s.add(SchemaMeta(key="schema_version", value=str(SCHEMA_VERSION)))
            s.add(SchemaMeta(key="created_at", value=utcnow().isoformat()))
            s.commit()
    return eng


def session_factory(db_path: Path | str) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(db_path), expire_on_commit=False, future=True)


@contextmanager
def session_scope(db_path: Path | str) -> Iterator[Session]:
    """Transactional scope: commit on success, roll back on any exception."""
    s = session_factory(db_path)()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


def schema_version(db_path: Path | str) -> int | None:
    with session_scope(db_path) as s:
        row = s.execute(select(SchemaMeta).where(SchemaMeta.key == "schema_version")).scalar_one_or_none()
        return int(row.value) if row else None


def integrity_check(db_path: Path | str) -> dict[str, object]:
    """Run SQLite integrity and foreign-key checks."""
    eng = get_engine(db_path)
    with eng.connect() as conn:
        integrity = [r[0] for r in conn.execute(text("PRAGMA integrity_check")).fetchall()]
        fk = [tuple(r) for r in conn.execute(text("PRAGMA foreign_key_check")).fetchall()]
    ok = integrity == ["ok"] and not fk
    return {"ok": ok, "integrity_check": integrity[:50], "foreign_key_violations": len(fk)}


def backup_database(db_path: Path | str, backups_dir: Path | str, label: str | None = None) -> Path:
    """Online, consistent backup using SQLite's backup API (safe while CIA is running)."""
    src_path = Path(db_path)
    if not src_path.exists():
        raise FileNotFoundError(f"database not found: {src_path}")
    out_dir = Path(backups_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    dest = out_dir / f"cia-{stamp}{'-' + label if label else ''}.db"
    src = sqlite3.connect(str(src_path), timeout=60)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def restore_database(backup_path: Path | str, db_path: Path | str) -> Path:
    """Restore a backup over the live database. The current database is kept as ``*.pre-restore``."""
    backup = Path(backup_path)
    if not backup.exists():
        raise FileNotFoundError(f"backup not found: {backup}")
    # Validate the backup before touching the live database.
    con = sqlite3.connect(str(backup))
    try:
        res = con.execute("PRAGMA integrity_check").fetchone()
        if not res or res[0] != "ok":
            raise ValueError(f"backup failed integrity check: {res}")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "analysis_runs" not in tables:
            raise ValueError("file is not a CIA database backup (no analysis_runs table)")
    finally:
        con.close()
    target = Path(db_path)
    dispose_engine(target)
    if target.exists():
        keep = target.with_suffix(target.suffix + ".pre-restore")
        shutil.copy2(target, keep)
    for suffix in ("-wal", "-shm"):
        side = Path(str(target) + suffix)
        if side.exists():
            side.unlink()
    shutil.copy2(backup, target)
    return target
