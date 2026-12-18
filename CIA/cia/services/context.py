"""PipelineContext: everything a phase needs (settings, DB access, paths, progress, events, cancel).

Every phase is a function ``run(ctx: PipelineContext) -> None`` and must be idempotent: when a run
is resumed, an interrupted phase is executed again and must skip work that is already recorded.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from cia.core.cancel import CancelToken
from cia.core.config import CIASettings
from cia.core.constants import PhaseState
from cia.core.timeutil import utcnow
from cia.database.models import AnalysisRun, PhaseStatus, RunEvent
from cia.database.session import session_factory


def _safe_print(text: str) -> None:
    """Print progress without ever raising on a stream whose encoding can't represent the text.

    On Windows a redirected or console stream is often cp1252; printing a non-Latin project name or a
    special character then raises UnicodeEncodeError. Progress output must never crash a run, so fall
    back to a lossy re-encoding for the current stream.
    """
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        try:
            print(text.encode(enc, "replace").decode(enc, "replace"), flush=True)
        except Exception:  # noqa: BLE001 - never let logging break a run
            pass


class PipelineContext:
    def __init__(
        self,
        settings: CIASettings,
        run_id: str,
        cancel: CancelToken | None = None,
        echo: bool = False,
    ) -> None:
        self.settings = settings
        self.run_id = run_id
        self.db_path = settings.database_path
        self._sf = session_factory(self.db_path)
        self.cancel = cancel or CancelToken()
        self.log = logging.getLogger("cia.pipeline")
        self.echo = echo
        self.tool_versions: dict[str, str] = {}
        self._last_progress_write: dict[str, float] = {}
        self._pending_progress: dict[str, dict[str, Any]] = {}
        with self.session() as s:
            run = s.get(AnalysisRun, run_id)
            if run is None:
                raise ValueError(f"unknown run {run_id}")
            self.workspace = Path(run.workspace_path)
            self.extraction_root = Path(run.extraction_path)
            self.source_path = Path(run.source_path)
            self.source_kind = run.source_kind
            if run.tool_versions_json:
                self.tool_versions.update(json.loads(run.tool_versions_json))
        self.current_phase: str | None = None

    # ------------------------------------------------------------------ DB
    @contextmanager
    def session(self) -> Iterator[Session]:
        s = self._sf()
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    def bulk_insert(self, session: Session, model: type, rows: list[dict[str, Any]]) -> None:
        if rows:
            session.execute(insert(model), rows)

    # ------------------------------------------------------------- paths
    def abs_path(self, rel_path: str) -> Path:
        return self.extraction_root / Path(*rel_path.split("/")) if rel_path else self.extraction_root

    @property
    def tmp_dir(self) -> Path:
        p = self.workspace / "tmp"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def outputs_dir(self) -> Path:
        p = self.workspace / "outputs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    # ----------------------------------------------------------- events
    def event(self, level: str, message: str, code: str | None = None, path: str | None = None, phase: str | None = None) -> None:
        phase = phase or self.current_phase
        with self.session() as s:
            s.add(RunEvent(run_id=self.run_id, level=level, phase=phase, code=code, message=message[:4000], path=path))
            if phase and level in ("warning", "error"):
                col = PhaseStatus.errors if level == "error" else PhaseStatus.warnings
                s.execute(
                    update(PhaseStatus)
                    .where(PhaseStatus.run_id == self.run_id, PhaseStatus.phase == phase)
                    .values({col: col + 1})
                )
        log_level = {"error": logging.ERROR, "warning": logging.WARNING}.get(level, logging.INFO)
        self.log.log(log_level, "[%s/%s] %s%s", self.run_id, phase, message, f" ({path})" if path else "")
        if self.echo and level in ("warning", "error"):
            _safe_print(f"  {level.upper()}: {message}{' (' + path + ')' if path else ''}")

    def events_bulk(self, session: Session, events: list[dict[str, Any]]) -> None:
        """Insert many events inside an existing transaction (used by high-volume phases)."""
        if not events:
            return
        rows = []
        warn = err = 0
        for e in events:
            rows.append(
                {
                    "run_id": self.run_id,
                    "level": e.get("level", "warning"),
                    "phase": e.get("phase", self.current_phase),
                    "code": e.get("code"),
                    "message": str(e.get("message", ""))[:4000],
                    "path": e.get("path"),
                    "created_at": utcnow(),
                }
            )
            if rows[-1]["level"] == "warning":
                warn += 1
            elif rows[-1]["level"] == "error":
                err += 1
        session.execute(insert(RunEvent), rows)
        if self.current_phase and (warn or err):
            session.execute(
                update(PhaseStatus)
                .where(PhaseStatus.run_id == self.run_id, PhaseStatus.phase == self.current_phase)
                .values(warnings=PhaseStatus.warnings + warn, errors=PhaseStatus.errors + err)
            )

    # --------------------------------------------------------- progress
    def progress(
        self,
        phase: str | None = None,
        *,
        done: int | None = None,
        total: int | None = None,
        bytes_done: int | None = None,
        bytes_total: int | None = None,
        message: str | None = None,
        force: bool = False,
    ) -> None:
        """Record phase progress. Writes are throttled to one per second per phase."""
        phase = phase or self.current_phase
        if phase is None:
            return
        pend = self._pending_progress.setdefault(phase, {})
        if done is not None:
            pend["items_done"] = done
        if total is not None:
            pend["items_total"] = total
        if bytes_done is not None:
            pend["bytes_done"] = bytes_done
        if bytes_total is not None:
            pend["bytes_total"] = bytes_total
        if message is not None:
            pend["message"] = message[:1000]
        now = time.monotonic()
        if not force and now - self._last_progress_write.get(phase, 0.0) < 1.0:
            return
        self.flush_progress(phase)

    def flush_progress(self, phase: str | None = None) -> None:
        phase = phase or self.current_phase
        if phase is None:
            return
        pend = self._pending_progress.pop(phase, None)
        self._last_progress_write[phase] = time.monotonic()
        now = utcnow()
        with self.session() as s:
            values: dict[str, Any] = dict(pend or {})
            values["updated_at"] = now
            s.execute(update(PhaseStatus).where(PhaseStatus.run_id == self.run_id, PhaseStatus.phase == phase).values(**values))
            s.execute(update(AnalysisRun).where(AnalysisRun.id == self.run_id).values(heartbeat_at=now))
        if self.echo and pend and ("items_done" in pend or "message" in pend):
            total = pend.get("items_total")
            done = pend.get("items_done")
            msg = pend.get("message", "")
            if done is not None and total:
                _safe_print(f"  [{phase}] {done}/{total} ({100.0 * done / total:.1f}%) {msg}")
            elif msg:
                _safe_print(f"  [{phase}] {msg}")

    def phase_state(self, phase: str) -> str | None:
        with self.session() as s:
            row = s.execute(
                select(PhaseStatus.status).where(PhaseStatus.run_id == self.run_id, PhaseStatus.phase == phase)
            ).scalar_one_or_none()
            return row

    def set_phase_state(self, phase: str, state: str, message: str | None = None) -> None:
        now = utcnow()
        values: dict[str, Any] = {"status": state, "updated_at": now}
        if state == PhaseState.RUNNING:
            values["started_at"] = now
            values["finished_at"] = None
        elif state in (PhaseState.COMPLETED, PhaseState.FAILED, PhaseState.SKIPPED, PhaseState.CANCELLED):
            values["finished_at"] = now
        if message is not None:
            values["message"] = message[:1000]
        with self.session() as s:
            s.execute(update(PhaseStatus).where(PhaseStatus.run_id == self.run_id, PhaseStatus.phase == phase).values(**values))

    # ------------------------------------------------------ tool versions
    def record_tool_version(self, tool: str, version: str) -> None:
        self.tool_versions[tool] = version
        with self.session() as s:
            s.execute(
                update(AnalysisRun).where(AnalysisRun.id == self.run_id).values(tool_versions_json=json.dumps(self.tool_versions, sort_keys=True))
            )
