"""Shared pytest fixtures. All fixtures are synthetic: no real code, credentials or customer data."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Callable

import pytest

from cia.core.config import CIASettings, load_settings
from cia.database.session import dispose_engine, init_db


@pytest.fixture
def cia_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CIASettings:
    """An isolated CIA home (database, workspaces, reports) under tmp_path."""
    home = tmp_path / "cia_home"
    home.mkdir()
    monkeypatch.setenv("CIA_HOME", str(home))
    monkeypatch.setenv("CIA_MASK_KEY_DIR", str(home / "data"))
    for k in list(__import__("os").environ):
        if k.startswith("CIA_") and "__" in k:
            monkeypatch.delenv(k, raising=False)
    import cia.core.masking as masking

    masking._MASK_KEY = None
    settings = load_settings(home=home)
    settings.analysis.workers = 1
    settings.tools.enabled = False  # unit tests never depend on optional external tools
    settings.ensure_dirs()
    init_db(settings.database_path)
    yield settings
    dispose_engine(settings.database_path)


def build_zip(path: Path, files: dict[str, bytes | str], compression: int = zipfile.ZIP_DEFLATED) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression) as zf:
        for name, data in files.items():
            zf.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return path


def zip_bytes(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return buf.getvalue()


@pytest.fixture
def make_zip(tmp_path: Path) -> Callable[..., Path]:
    def _make(files: dict[str, bytes | str], name: str = "input.zip", compression: int = zipfile.ZIP_DEFLATED) -> Path:
        return build_zip(tmp_path / "inputs" / name, files, compression)

    return _make


@pytest.fixture
def run_pipeline_for(cia_home: CIASettings) -> Callable[..., str]:
    """Create a run for ``source`` and execute the given phases (default: all)."""
    from cia.services.pipeline import run_pipeline
    from cia.services.runs import create_run

    def _run(source: Path, phases: list[str] | None = None, skip: list[str] | None = None, **kw) -> str:
        run_id = create_run(cia_home, source, **kw)
        run_pipeline(cia_home, run_id, only_phases=phases, skip_phases=skip)
        return run_id

    return _run
