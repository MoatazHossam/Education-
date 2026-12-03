"""Known limitations stated in every report: standing limitations of the method + run-specific ones."""

from __future__ import annotations

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cia.core.constants import AnalysisStatus
from cia.database.models import AIAnalysis, AnalysisRun, FileRecord, ToolRun

STANDING_LIMITATIONS = [
    "CIA performs static analysis only. No analysed project is built, executed, installed or tested; runtime behaviour, "
    "performance and exploitability are not observed.",
    "Python is analysed with the Python AST parser; most other languages (JavaScript/TypeScript, C#, Java, PHP, C/C++, SQL, "
    "X++ and others) are analysed with structural pattern matching, which can miss or misattribute constructs. Each file "
    "records the method used (parser / pattern / config).",
    "Security findings are pattern- and rule-based. 'Confirmed issue' means a deterministic match (e.g. key material present), "
    "not a confirmed exploitable vulnerability. The absence of findings is not evidence that a project is secure.",
    "Detected secrets are never shown: only masked values and keyed fingerprints are stored and reported.",
    "The embedded dependency advisory list is a small curated reference, not a vulnerability database; it is not exhaustive "
    "and its freshness is limited to its curation date. Vulnerability data from external scanners is only as fresh as their "
    "databases, which CIA reports only when the tool exposes the update date.",
    "Quality, risk and maintainability indices are heuristic indicators computed from documented formulas, not objective "
    "measurements of software quality.",
    "Project purpose statements are quoted from README files or manifests; CIA does not infer business functionality. "
    "Where no stated description exists, the report says that evidence is insufficient.",
    "Architecture diagrams distinguish observed relationships (solid edges) from inferred ones (dashed edges); inferred "
    "relationships are hypotheses that require confirmation.",
    "Project discovery is marker-based (manifests, solution files, Git repositories, D365 descriptors). Discovery coverage can "
    "only be measured when an independent list of expected project roots is supplied.",
    "Statements about Windows behaviour or large-archive (multi-gigabyte) performance apply only where they were measured "
    "in the documented acceptance tests.",
]


def collect_limitations(session: Session, run_id: str, extra: list[str] | None = None) -> list[str]:
    out = list(STANDING_LIMITATIONS)
    run = session.get(AnalysisRun, run_id)
    if run is None:
        return out
    cfg = {}
    try:
        cfg = json.loads(run.config_json) if run.config_json else {}
    except ValueError:
        cfg = {}
    # External tools
    tool_rows = session.execute(
        select(ToolRun.tool, ToolRun.status, ToolRun.error).where(ToolRun.run_id == run_id).order_by(ToolRun.id)
    ).all()
    seen: dict[str, str] = {}
    for tool, status, err in tool_rows:
        seen.setdefault(tool, status)
        if status == "ok":
            seen[tool] = "ok"
    missing = sorted(t for t, s in seen.items() if s == "missing")
    disabled = sorted(t for t, s in seen.items() if s in ("disabled", "skipped"))
    failed = sorted(t for t, s in seen.items() if s in ("failed", "timeout"))
    if missing:
        out.append("Optional external tools not installed (their checks were not performed): " + ", ".join(missing) + ".")
    if disabled:
        out.append("Optional external tools disabled or skipped by configuration: " + ", ".join(disabled) + ".")
    if failed:
        out.append("External tools that failed or timed out (results incomplete): " + ", ".join(failed) + ".")
    if not tool_rows:
        tools_cfg = cfg.get("tools", {}) if isinstance(cfg, dict) else {}
        if tools_cfg and not tools_cfg.get("enabled", True):
            out.append("All optional external tools were disabled for this run (tools.enabled = false).")
        else:
            out.append("No external tool executions were recorded for this run; only CIA's built-in analyzers contributed findings.")
    # AI
    ai_cfg = cfg.get("ai", {}) if isinstance(cfg, dict) else {}
    ai_sent = session.execute(
        select(func.count(AIAnalysis.id)).where(AIAnalysis.run_id == run_id, AIAnalysis.status.in_(["sent", "completed"]))
    ).scalar_one()
    if not ai_cfg.get("enabled") or not ai_sent:
        out.append(
            "AI-assisted interpretation was not used for this run (default, local and deterministic). All findings come from "
            "deterministic analysis; AI analysis packets, if generated, were not sent anywhere."
        )
    # Analysis status counts
    counts = dict(
        session.execute(
            select(FileRecord.analysis_status, func.count(FileRecord.id)).where(FileRecord.run_id == run_id).group_by(FileRecord.analysis_status)
        ).all()
    )
    if counts.get(AnalysisStatus.PARTIAL):
        out.append(f"{counts[AnalysisStatus.PARTIAL]} files were only partially analysed (fallback analyzer, truncation or analyzer error).")
    if counts.get(AnalysisStatus.FAILED):
        out.append(f"{counts[AnalysisStatus.FAILED]} files could not be extracted, read or analysed (see 'Failed Analysis').")
    if counts.get(AnalysisStatus.PENDING):
        out.append(f"{counts[AnalysisStatus.PENDING]} files are still pending analysis (run interrupted or incomplete).")
    if counts.get(AnalysisStatus.EXCLUDED):
        out.append(
            f"{counts[AnalysisStatus.EXCLUDED]} files were excluded from content analysis by policy (vendor/build directories, "
            "generated files, size limits, blocked entries); they are inventoried and listed with reasons."
        )
    if counts.get(AnalysisStatus.METADATA_ONLY):
        out.append(f"{counts[AnalysisStatus.METADATA_ONLY]} files are binary or of types without a content analyzer (metadata only).")
    if not run.expected_projects_json:
        out.append("Project discovery coverage is not measurable for this run (no expected project list supplied).")
    # D365 tooling
    try:
        from cia.database.models_d365 import D365Diagnostic, D365Element

        has_d365 = session.execute(select(func.count(D365Element.id)).where(D365Element.run_id == run_id)).scalar_one()
        if has_d365:
            ms = session.execute(
                select(func.count(D365Diagnostic.id)).where(
                    D365Diagnostic.run_id == run_id, D365Diagnostic.source.in_(["ms_compiler", "ms_best_practice"])
                )
            ).scalar_one()
            if not ms:
                out.append(
                    "Dynamics 365 F&O: no Microsoft compiler or Best Practice diagnostics are included (Microsoft tooling not "
                    "configured/authorised for this run). X++ findings are CIA static-analysis results, not compiler output."
                )
    except Exception:  # D365 module/tables unavailable
        pass
    if run.source_kind == "directory":
        out.append("The input was an already-extracted directory; archive validation and extraction checks did not apply.")
    for e in extra or []:
        if e not in out:
            out.append(e)
    return out
