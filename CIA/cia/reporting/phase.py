"""Pipeline phase: report generation (PDF, DOCX, XLSX, HTML, JSON, SBOM, D365 deliverables, AI guide)."""

from __future__ import annotations

from sqlalchemy import select

from cia.database.models import Report
from cia.reporting.generate import generate_reports
from cia.services.context import PipelineContext


def run_reporting(ctx: PipelineContext) -> None:
    ctx.progress(message="building report context", force=True)
    # None = configured formats (reports.formats) plus D365 deliverables and the AI guide when applicable.
    outputs = generate_reports(ctx.settings, ctx.run_id, None, progress=lambda m: ctx.progress(message=m, force=True))
    with ctx.session() as s:
        failed = s.execute(select(Report.kind, Report.error).where(Report.run_id == ctx.run_id, Report.status == "failed")).all()
    ctx.progress(done=len(outputs), total=len(outputs), message=f"{len(outputs)} report files written" + (f", {len(failed)} formats failed" if failed else ""), force=True)
