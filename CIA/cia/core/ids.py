"""Identifier helpers."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone


def new_run_id(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return f"RUN-{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def project_uid(n: int) -> str:
    return f"P{n:04d}"


def file_uid(file_id: int) -> str:
    return f"F{file_id:07d}"


def security_uid(n: int) -> str:
    return f"SEC-{n:06d}"


def quality_uid(n: int) -> str:
    return f"QLT-{n:06d}"
