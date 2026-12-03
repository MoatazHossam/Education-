"""Coverage metrics - kept strictly separate so inventory coverage is never confused with analysis coverage.

Definitions (also in docs/ANALYSIS_METHODOLOGY.md):
  files_discovered           = file entries found in the archive(s) incl. nested archives, or files walked
  inventory_coverage         = files_inventoried / files_discovered
  content_analysis_coverage  = fully analysed / eligible files
  content_analysis_coverage_incl_partial = (fully + partially analysed) / eligible files
  project_discovery_coverage = detected expected roots / expected roots (only when expected roots are supplied)

A run is COMPLETE only if every condition in ``completeness_conditions`` holds; otherwise every report
is stamped "INCOMPLETE - FULL COVERAGE NOT ACHIEVED" with the list of unmet conditions.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cia.core.constants import AnalysisStatus, Eligibility, ExtractionStatus, InventoryStatus, PhaseState
from cia.database.models import AnalysisRun, FileRecord, PhaseStatus, Project

INCOMPLETE_BANNER = "INCOMPLETE – FULL COVERAGE NOT ACHIEVED"
COMPLETE_BANNER = "COMPLETE – ALL COVERAGE CONDITIONS SATISFIED"


def _pct(num: int, den: int) -> float | None:
    if den == 0:
        return None
    return round(100.0 * num / den, 2)


def compute_coverage(session: Session, run_id: str, required_phases: list[str] | None = None) -> dict[str, Any]:
    q = select(FileRecord.extraction_status, func.count(FileRecord.id)).where(FileRecord.run_id == run_id).group_by(FileRecord.extraction_status)
    extraction = {k: v for k, v in session.execute(q).all()}
    discovered = sum(extraction.values())
    inv = {
        k: v
        for k, v in session.execute(
            select(FileRecord.inventory_status, func.count(FileRecord.id)).where(FileRecord.run_id == run_id).group_by(FileRecord.inventory_status)
        ).all()
    }
    status_counts = {
        k: v
        for k, v in session.execute(
            select(FileRecord.analysis_status, func.count(FileRecord.id)).where(FileRecord.run_id == run_id).group_by(FileRecord.analysis_status)
        ).all()
    }
    eligible_counts = {
        k: v
        for k, v in session.execute(
            select(FileRecord.analysis_status, func.count(FileRecord.id))
            .where(FileRecord.run_id == run_id, FileRecord.analysis_eligibility == Eligibility.ELIGIBLE)
            .group_by(FileRecord.analysis_status)
        ).all()
    }
    eligible = sum(eligible_counts.values())
    analyzed = eligible_counts.get(AnalysisStatus.ANALYZED, 0)
    partial = eligible_counts.get(AnalysisStatus.PARTIAL, 0)
    failed_eligible = eligible_counts.get(AnalysisStatus.FAILED, 0)
    pending_eligible = eligible_counts.get(AnalysisStatus.PENDING, 0)
    inventoried = inv.get(InventoryStatus.DONE, 0)
    inv_failed = inv.get(InventoryStatus.FAILED, 0)
    total_bytes = session.execute(select(func.coalesce(func.sum(FileRecord.size_bytes), 0)).where(FileRecord.run_id == run_id)).scalar_one()

    run = session.get(AnalysisRun, run_id)
    expected = json.loads(run.expected_projects_json) if run and run.expected_projects_json else None
    project_cov: dict[str, Any]
    if expected:
        roots = set(session.execute(select(Project.root_path).where(Project.run_id == run_id)).scalars())
        exp = {e.strip("/").replace("\\", "/") for e in expected}
        hit = len(exp & roots)
        project_cov = {"measurable": True, "expected": len(exp), "detected": hit, "coverage": _pct(hit, len(exp)), "missing": sorted(exp - roots)[:200]}
    else:
        project_cov = {
            "measurable": False,
            "note": "not measurable: no independently confirmed list of project roots was supplied (cia analyze --expected-projects FILE)",
        }
    phases = {p.phase: p.status for p in session.execute(select(PhaseStatus).where(PhaseStatus.run_id == run_id)).scalars()}
    required = required_phases or [p for p in phases if p not in ("reporting",)]
    incomplete_phases = [p for p in required if phases.get(p) not in (PhaseState.COMPLETED, PhaseState.SKIPPED)]

    conditions: list[dict[str, Any]] = []

    def cond(name: str, ok: bool, detail: str) -> None:
        conditions.append({"condition": name, "satisfied": bool(ok), "detail": detail})

    blocked = extraction.get(ExtractionStatus.BLOCKED, 0)
    encrypted = extraction.get(ExtractionStatus.ENCRYPTED, 0)
    x_failed = extraction.get(ExtractionStatus.FAILED, 0)
    x_pending = extraction.get(ExtractionStatus.PENDING, 0)
    cond("all discovered files inventoried", discovered > 0 and inventoried == discovered,
         f"{inventoried} of {discovered} inventoried ({inv_failed} failed, {inv.get(InventoryStatus.PENDING, 0)} pending)")
    cond("no extraction pending", x_pending == 0, f"{x_pending} entries not yet extracted")
    cond("no extraction failures", x_failed == 0, f"{x_failed} entries failed to extract (corrupt/unsupported)")
    cond("no encrypted entries left unread", encrypted == 0, f"{encrypted} encrypted entries could not be read")
    cond("no entries blocked by safety rules", blocked == 0, f"{blocked} entries blocked (unsafe paths, links, limits)")
    cond("every eligible file fully analysed", eligible == analyzed,
         f"{analyzed} of {eligible} eligible files fully analysed ({partial} partial, {failed_eligible} failed, {pending_eligible} pending)")
    cond("all required phases completed", not incomplete_phases,
         "incomplete phases: " + (", ".join(incomplete_phases) if incomplete_phases else "none"))
    complete = all(c["satisfied"] for c in conditions)
    return {
        "run_id": run_id,
        "complete": complete,
        "banner": COMPLETE_BANNER if complete else INCOMPLETE_BANNER,
        "files_discovered": discovered,
        "files_inventoried": inventoried,
        "inventory_failed": inv_failed,
        "inventory_pending": inv.get(InventoryStatus.PENDING, 0),
        "total_extracted_files": extraction.get(ExtractionStatus.EXTRACTED, 0),
        "files_read_in_place": extraction.get(ExtractionStatus.NOT_APPLICABLE, 0),
        "total_bytes": int(total_bytes),
        "extraction": {
            "extracted": extraction.get(ExtractionStatus.EXTRACTED, 0),
            "not_applicable_directory_input": extraction.get(ExtractionStatus.NOT_APPLICABLE, 0),
            "blocked": blocked,
            "encrypted": encrypted,
            "failed": x_failed,
            "duplicate_path": extraction.get(ExtractionStatus.DUPLICATE_PATH, 0),
            "pending": x_pending,
        },
        "eligible_files": eligible,
        "fully_analyzed": analyzed,
        "partially_analyzed": partial,
        "metadata_only": status_counts.get(AnalysisStatus.METADATA_ONLY, 0),
        "excluded": status_counts.get(AnalysisStatus.EXCLUDED, 0),
        "failed": status_counts.get(AnalysisStatus.FAILED, 0),
        "pending": status_counts.get(AnalysisStatus.PENDING, 0),
        "status_counts": {AnalysisStatus.LABELS.get(k, k): v for k, v in status_counts.items()},
        "inventory_coverage_pct": _pct(inventoried, discovered),
        "content_analysis_coverage_pct": _pct(analyzed, eligible),
        "content_analysis_coverage_incl_partial_pct": _pct(analyzed + partial, eligible),
        "project_discovery_coverage": project_cov,
        "phases": phases,
        "conditions": conditions,
    }


def store_coverage(session: Session, run_id: str) -> dict[str, Any]:
    cov = compute_coverage(session, run_id)
    run = session.get(AnalysisRun, run_id)
    if run is not None:
        run.coverage_json = json.dumps(cov)
    return cov
