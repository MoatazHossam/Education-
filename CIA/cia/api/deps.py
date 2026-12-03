"""Shared helpers for API routes."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from cia.core.config import CIASettings
from cia.database.models import AnalysisRun, Project
from cia.database.session import session_factory


def get_settings(request: Request) -> CIASettings:
    return request.app.state.settings


@contextmanager
def db(settings: CIASettings) -> Iterator[Session]:
    s = session_factory(settings.database_path)()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


def require_run(s: Session, run_id: str) -> AnalysisRun:
    run = s.get(AnalysisRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"unknown run {run_id}")
    return run


def project_by_uid(s: Session, run_id: str, uid: str) -> Project:
    from sqlalchemy import select

    p = s.execute(select(Project).where(Project.run_id == run_id, Project.uid == uid)).scalar_one_or_none()
    if p is None:
        raise HTTPException(status_code=404, detail=f"unknown project {uid}")
    return p


def loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


def iso(dt) -> str | None:
    return dt.replace(microsecond=0).isoformat() + "Z" if dt else None
