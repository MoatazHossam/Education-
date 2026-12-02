"""Pipeline runner: executes the phases of a run in order, with resume and cancellation.

A completed phase is never re-run on resume; an interrupted/failed phase is re-run (phases are
idempotent). Optional phases (external tools, AI, reports) failing does not invalidate the deterministic
analysis: the error is recorded, the phase is marked failed and the run ends as ``completed`` with the
failure listed in coverage conditions.
"""

from __future__ import annotations

import importlib
import json
import logging
import traceback
from typing import Callable

from sqlalchemy import select, text, update

from cia import __version__
from cia.core.cancel import CancelToken
from cia.core.config import CIASettings
from cia.core.constants import PHASE_NAMES, PhaseState, RunStatus
from cia.core.coverage import store_coverage
from cia.core.errors import AnalysisCancelled, ArchiveValidationError, ExtractionTimeout
from cia.core.timeutil import utcnow
from cia.database.models import AnalysisRun, PhaseStatus
from cia.services.context import PipelineContext

log = logging.getLogger("cia.pipeline")

# phase -> "module:function"
PHASE_FUNCTIONS: dict[str, str] = {
    "validation": "cia.archive.phase:run_validation",
    "extraction": "cia.archive.phase:run_extraction",
    "inventory": "cia.inventory.phase:run_inventory",
    "discovery": "cia.discovery.phase:run_discovery",
    "static_analysis": "cia.analyzers.phase:run_static_analysis",
    "d365": "cia.d365.phase:run_d365",
    "dependencies": "cia.dependencies.phase:run_dependencies",
    "security_scan": "cia.security.phase:run_security_scan",
    "quality": "cia.quality.phase:run_quality",
    "architecture": "cia.architecture.phase:run_architecture",
    "cross_project": "cia.similarity.phase:run_cross_project",
    "ai_analysis": "cia.ai.phase:run_ai_analysis",
    "reporting": "cia.reporting.phase:run_reporting",
}
# Phases whose failure stops the run (later phases depend on them).
CRITICAL_PHASES = {"validation", "extraction", "inventory", "discovery", "static_analysis"}


def _resolve(spec: str) -> Callable[[PipelineContext], None]:
    mod, fn = spec.split(":")
    return getattr(importlib.import_module(mod), fn)


def finalize_uids(ctx: PipelineContext) -> None:
    """Assign stable human-readable IDs to findings inserted by any phase."""
    with ctx.session() as s:
        s.execute(
            text("UPDATE security_findings SET uid = 'SEC-' || substr('000000' || id, -6, 6) WHERE run_id = :r AND uid IS NULL"),
            {"r": ctx.run_id},
        )
        s.execute(
            text("UPDATE quality_findings SET uid = 'QLT-' || substr('000000' || id, -6, 6) WHERE run_id = :r AND uid IS NULL"),
            {"r": ctx.run_id},
        )
        s.execute(
            text("UPDATE d365_diagnostics SET uid = 'D365-' || substr('000000' || id, -6, 6) WHERE run_id = :r AND uid IS NULL"),
            {"r": ctx.run_id},
        )


def ensure_phase_rows(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        have = set(s.execute(select(PhaseStatus.phase).where(PhaseStatus.run_id == ctx.run_id)).scalars())
        for i, name in enumerate(PHASE_NAMES):
            if name not in have:
                s.add(PhaseStatus(run_id=ctx.run_id, phase=name, order=i, status=PhaseState.PENDING))


def run_pipeline(
    settings: CIASettings,
    run_id: str,
    cancel: CancelToken | None = None,
    echo: bool = False,
    only_phases: list[str] | None = None,
    skip_phases: list[str] | None = None,
) -> str:
    """Run (or resume) a run. Returns the final run status."""
    import os

    if cancel is None:
        def _db_cancel() -> bool:
            with ctx.session() as s:
                return bool(s.execute(select(AnalysisRun.cancel_requested).where(AnalysisRun.id == run_id)).scalar_one_or_none())

        cancel = CancelToken(db_check=_db_cancel)
    ctx = PipelineContext(settings, run_id, cancel=cancel, echo=echo)
    ensure_phase_rows(ctx)
    with ctx.session() as s:
        run = s.get(AnalysisRun, run_id)
        run.status = RunStatus.RUNNING
        run.started_at = run.started_at or utcnow()
        run.finished_at = None
        run.error = None
        run.worker_pid = os.getpid()
        run.attempts = (run.attempts or 0) + 1
        run.cancel_requested = False
        run.cia_version = __version__
        run.config_json = json.dumps(settings.snapshot(), default=str)
    ctx.record_tool_version("cia", __version__)
    final = RunStatus.COMPLETED
    skip = set(skip_phases or [])
    for name in PHASE_NAMES:
        if only_phases and name not in only_phases:
            continue
        state = ctx.phase_state(name)
        if state in (PhaseState.COMPLETED, PhaseState.SKIPPED) and not (only_phases and name in only_phases):
            continue
        ctx.current_phase = name
        with ctx.session() as s:
            s.execute(update(AnalysisRun).where(AnalysisRun.id == run_id).values(current_phase=name))
        if name in skip:
            ctx.set_phase_state(name, PhaseState.SKIPPED, "skipped by request")
            continue
        ctx.set_phase_state(name, PhaseState.RUNNING)
        if echo:
            print(f"==> {name}", flush=True)
        try:
            cancel.check()
            _resolve(PHASE_FUNCTIONS[name])(ctx)
            ctx.flush_progress(name)
            finalize_uids(ctx)
            ctx.set_phase_state(name, PhaseState.COMPLETED)
        except AnalysisCancelled as exc:
            ctx.flush_progress(name)
            ctx.set_phase_state(name, PhaseState.CANCELLED, str(exc))
            ctx.event("warning", f"run cancelled during {name}: {exc}", code="cancelled")
            final = RunStatus.CANCELLED
            break
        except (ArchiveValidationError, ExtractionTimeout) as exc:
            ctx.flush_progress(name)
            ctx.set_phase_state(name, PhaseState.FAILED, str(exc))
            ctx.event("error", str(exc), code="phase_failed")
            final = RunStatus.FAILED
            _set_error(ctx, str(exc))
            break
        except Exception as exc:  # noqa: BLE001 - every failure is recorded, never swallowed
            tb = traceback.format_exc(limit=6)
            ctx.flush_progress(name)
            ctx.set_phase_state(name, PhaseState.FAILED, f"{type(exc).__name__}: {exc}")
            ctx.event("error", f"phase {name} failed: {type(exc).__name__}: {exc}", code="phase_failed")
            log.error("phase %s failed:\n%s", name, tb)
            if name in CRITICAL_PHASES:
                final = RunStatus.FAILED
                _set_error(ctx, f"{name}: {type(exc).__name__}: {exc}")
                break
    ctx.current_phase = None
    with ctx.session() as s:
        store_coverage(s, run_id)
        run = s.get(AnalysisRun, run_id)
        run.status = final
        run.finished_at = utcnow()
        run.current_phase = None
        run.worker_pid = None
    return final


def _set_error(ctx: PipelineContext, msg: str) -> None:
    with ctx.session() as s:
        s.execute(update(AnalysisRun).where(AnalysisRun.id == ctx.run_id).values(error=msg[:4000]))
