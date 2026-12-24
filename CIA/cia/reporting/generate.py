"""Report generation entry point (used by the CLI, the dashboard and the pipeline's reporting phase).

Each format is generated independently: a failure in one format is recorded (Report row with status
``failed`` + a run event) and never prevents the other formats.
"""

from __future__ import annotations

import logging
import shutil
import traceback
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import delete, func, select

from cia.core.config import CIASettings
from cia.database.models import AnalysisRun, Report, RunEvent
from cia.database.session import init_db, session_scope
from cia.reporting.common import file_sha256, safe_filename
from cia.reporting.context import ReportContext, build_context

log = logging.getLogger("cia.reporting")

MAIN_FORMATS = ["pdf", "docx", "xlsx", "html", "json", "sbom"]
ALL_FORMATS = MAIN_FORMATS + ["drawio", "vsdx", "d365", "ai_guide", "sarif"]


def report_dir(settings: CIASettings, run_id: str) -> Path:
    return settings.reports_dir / safe_filename(run_id)


def _register(session, run_id: str, kind: str, path: Path | None, complete: bool, status: str = "ok", error: str | None = None) -> None:
    if path is not None:
        session.execute(delete(Report).where(Report.run_id == run_id, Report.path == str(path)))
    else:
        session.execute(delete(Report).where(Report.run_id == run_id, Report.kind == kind, Report.status == "failed"))
    size = sha = None
    if path is not None and path.exists() and path.is_file():
        size = path.stat().st_size
        sha = file_sha256(path)
    session.add(Report(run_id=run_id, kind=kind, path=str(path) if path else "", size_bytes=size, sha256=sha, status=status,
                       error=(error or "")[:4000] or None, coverage_complete=complete))


def _has_d365(session, run_id: str) -> bool:
    try:
        from cia.database.models_d365 import D365Element, D365Model

        n = session.execute(select(func.count(D365Element.id)).where(D365Element.run_id == run_id)).scalar_one()
        m = session.execute(select(func.count(D365Model.id)).where(D365Model.run_id == run_id)).scalar_one()
        return bool(n or m)
    except Exception:
        return False


def generate_reports(
    settings: CIASettings,
    run_id: str,
    formats: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[tuple[str, Path]]:
    """Generate the requested report formats for ``run_id``. Returns [(kind, path)] of files written."""
    init_db(settings.database_path)
    explicit = formats is not None
    fmts = [f.strip().lower() for f in (formats if explicit else list(settings.reports.formats))]
    if not explicit:
        fmts += [f for f in ("drawio", "vsdx", "d365", "ai_guide") if f not in fmts]
    unknown = [f for f in fmts if f not in ALL_FORMATS]
    fmts = [f for f in fmts if f in ALL_FORMATS]
    out_dir = report_dir(settings, run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    rid = safe_filename(run_id)
    outputs: list[tuple[str, Path]] = []
    failures: list[tuple[str, str]] = []
    with session_scope(settings.database_path) as session:
        run = session.get(AnalysisRun, run_id)
        if run is None:
            raise ValueError(f"unknown run {run_id}")
        workspace = Path(run.workspace_path)
        ctx: ReportContext = build_context(session, run_id, settings)
        complete = ctx.complete
        for u in unknown:
            ctx.note(f"Unknown report format '{u}' ignored.")
        has_d365 = _has_d365(session, run_id)

        def attempt(kind: str, fn: Callable[[], list[Path] | Path | None]) -> None:
            if progress:
                progress(f"generating {kind}")
            session.execute(delete(Report).where(Report.run_id == run_id, Report.kind == kind, Report.status == "failed"))
            try:
                res = fn()
                paths = res if isinstance(res, list) else ([res] if res else [])
                for p in paths:
                    outputs.append((kind, p))
                    _register(session, run_id, kind, p, complete)
                session.commit()
            except Exception as exc:  # noqa: BLE001 - recorded and reported, never swallowed
                session.rollback()
                msg = f"{type(exc).__name__}: {exc}"
                log.error("report %s failed for %s:\n%s", kind, run_id, traceback.format_exc(limit=8))
                failures.append((kind, msg))
                _register(session, run_id, kind, None, complete, status="failed", error=msg)
                session.add(RunEvent(run_id=run_id, level="error", phase="reporting", code="report_failed", message=f"{kind} report failed: {msg}"))
                session.commit()

        if "pdf" in fmts:
            from cia.reporting.pdf import write_executive_pdf

            attempt("pdf", lambda: write_executive_pdf(ctx, out_dir / f"CIA_Executive_Report_{rid}.pdf"))
        if "docx" in fmts:
            from cia.reporting.docx_report import write_technical_docx

            attempt("docx", lambda: write_technical_docx(ctx, session, out_dir / f"CIA_Technical_Report_{rid}.docx"))
        if "xlsx" in fmts:
            from cia.reporting.xlsx import write_findings_xlsx

            def _xlsx() -> list[Path]:
                x, csv_path = write_findings_xlsx(ctx, session, out_dir / f"CIA_Findings_Inventory_{rid}.xlsx")
                return [x] + ([csv_path] if csv_path else [])

            attempt("xlsx", _xlsx)
        if "html" in fmts:
            from cia.reporting.html import write_dashboard_html

            attempt("html", lambda: write_dashboard_html(ctx, session, out_dir / f"CIA_Dashboard_{rid}.html"))
        if "json" in fmts:
            from cia.reporting.json_export import write_json_export

            attempt("json", lambda: write_json_export(ctx, session, out_dir / f"CIA_Export_{rid}.json"))
        if "sarif" in fmts:
            from cia.reporting.sarif import write_sarif

            attempt("sarif", lambda: write_sarif(ctx, session, out_dir / f"CIA_Findings_{rid}.sarif"))
        if "drawio" in fmts:
            from cia.reporting.drawio import build_architecture_drawio

            attempt("drawio", lambda: build_architecture_drawio(session, ctx, out_dir / f"CIA_Architecture_{rid}.drawio"))
        if "vsdx" in fmts:
            from cia.reporting.vsdx import build_architecture_vsdx

            attempt("vsdx", lambda: build_architecture_vsdx(session, ctx, out_dir / f"CIA_Architecture_{rid}.vsdx"))
        if "sbom" in fmts:
            def _sbom() -> list[Path]:
                try:
                    from cia.dependencies.sbom import write_sboms
                except ImportError:
                    ctx.note("SBOM generation unavailable (dependencies module not installed).")
                    return []
                return list(write_sboms(session, run_id, out_dir / "sbom") or [])

            attempt("sbom", _sbom)
        if "d365" in fmts and has_d365:
            def _d365() -> list[Path]:
                try:
                    from cia.d365.report import generate_d365_reports
                except ImportError:
                    return []
                return list(generate_d365_reports(session, run_id, out_dir / "d365", settings) or [])

            attempt("d365", _d365)
        if "ai_guide" in fmts:
            def _guide() -> list[Path]:
                src = workspace / "outputs" / "ai" / "CLAUDE_ANALYSIS_GUIDE.md"
                if not src.exists():
                    return []
                dest = out_dir / "CLAUDE_ANALYSIS_GUIDE.md"
                shutil.copy2(src, dest)
                return [dest]

            attempt("ai_guide", _guide)
    if failures and len(failures) == len([f for f in fmts if f not in ("d365", "ai_guide", "sbom")]) and not outputs:
        raise RuntimeError("all report formats failed: " + "; ".join(f"{k}: {m}" for k, m in failures))
    return outputs


def last_failures(settings: CIASettings, run_id: str) -> list[dict[str, Any]]:
    with session_scope(settings.database_path) as s:
        rows = s.execute(select(Report).where(Report.run_id == run_id, Report.status == "failed")).scalars().all()
        return [{"kind": r.kind, "error": r.error} for r in rows]
