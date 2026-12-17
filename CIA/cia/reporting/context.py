"""Report data model: everything the report writers need, gathered from the database once per run.

Memory stays bounded for very large runs: totals are aggregated in SQL, detail lists are capped and every
cap is recorded in ``notes`` ("showing N of M"). Full lists are available through the iterator helpers
(used by the XLSX/CSV/JSON writers, which stream).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from cia import __version__
from cia.core.constants import AnalysisStatus, ExtractionStatus, Severity
from cia.core.coverage import compute_coverage
from cia.core.timeutil import utcnow
from cia.database.models import (
    AIAnalysis,
    AnalysisRun,
    Archive,
    Component,
    Dependency,
    DuplicateCandidate,
    FileRecord,
    Insight,
    Project,
    ProjectLanguage,
    ProjectSimilarity,
    QualityFinding,
    Recommendation,
    RunEvent,
    SecurityFinding,
    Symbol,
    ToolRun,
)
from cia.reporting.limitations import collect_limitations

SEV_RANK = case(
    (SecurityFinding.severity == Severity.CRITICAL, 0),
    (SecurityFinding.severity == Severity.HIGH, 1),
    (SecurityFinding.severity == Severity.MEDIUM, 2),
    (SecurityFinding.severity == Severity.LOW, 3),
    else_=4,
)
CONF_RANK = case((SecurityFinding.confidence == "high", 0), (SecurityFinding.confidence == "medium", 1), else_=2)
QSEV_RANK = case(
    (QualityFinding.severity == Severity.CRITICAL, 0),
    (QualityFinding.severity == Severity.HIGH, 1),
    (QualityFinding.severity == Severity.MEDIUM, 2),
    (QualityFinding.severity == Severity.LOW, 3),
    else_=4,
)


def j(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


@dataclass
class ReportContext:
    run_id: str
    generated_at: datetime
    identity: dict[str, Any]
    archive: dict[str, Any] | None
    config: dict[str, Any]
    tool_versions: dict[str, str]
    tool_runs: list[dict[str, Any]]
    coverage: dict[str, Any]
    projects: list[dict[str, Any]]
    languages: list[dict[str, Any]]
    ecosystems: dict[str, int]
    security: dict[str, Any]
    quality: dict[str, Any]
    dependencies: dict[str, Any]
    duplicates: dict[str, Any]
    components: dict[str, Any]
    events: dict[str, Any]
    ai: list[dict[str, Any]]
    insights: list[dict[str, Any]]
    recommendations: list[dict[str, Any]]
    exclusions: dict[str, Any]
    d365: dict[str, Any] | None
    limitations: list[str]
    caps: dict[str, int]
    notes: list[str] = field(default_factory=list)
    android: dict[str, Any] | None = None

    @property
    def banner(self) -> str:
        return self.coverage.get("banner", "")

    @property
    def complete(self) -> bool:
        return bool(self.coverage.get("complete"))

    def project(self, project_id: int | None) -> dict[str, Any] | None:
        if project_id is None:
            return None
        for p in self.projects:
            if p["id"] == project_id:
                return p
        return None

    def project_uid(self, project_id: int | None) -> str:
        p = self.project(project_id)
        return p["uid"] if p else ""

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


# --------------------------------------------------------------------------------------------- builders


def _identity(run: AnalysisRun, archive: Archive | None) -> dict[str, Any]:
    return {
        "analysis_id": run.id,
        "label": run.label,
        "status": run.status,
        "source_kind": run.source_kind,
        "archive_filename": run.source_filename or (archive.filename if archive else None),
        "archive_path": run.source_path,
        "archive_sha256": run.source_sha256 or (archive.sha256 if archive else None),
        "archive_size_bytes": run.source_size_bytes or (archive.size_bytes if archive else None),
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "cia_version": run.cia_version or __version__,
        "error": run.error,
        "parent_run_id": run.parent_run_id,
    }


def _archive(archive: Archive | None, nested: int) -> dict[str, Any] | None:
    if archive is None:
        return None
    v = j(archive.validation_json, {}) or {}
    return {
        "filename": archive.filename,
        "sha256": archive.sha256,
        "size_bytes": archive.size_bytes,
        "is_zip64": archive.is_zip64,
        "entry_count": archive.entry_count,
        "file_entries": archive.file_entry_count,
        "dir_entries": archive.dir_entry_count,
        "declared_uncompressed_bytes": archive.declared_uncompressed_bytes,
        "validation_status": archive.validation_status,
        "nested_archives_expanded": nested,
        "warnings": v.get("warnings", []),
        "errors": v.get("errors", []),
        "blocked": v.get("blocked", 0),
        "encrypted": v.get("encrypted", 0),
        "duplicates": v.get("duplicates", 0),
        "suspicious_names": v.get("suspicious_names", 0),
        "symlinks": v.get("symlinks", 0),
        "unsupported_compression": v.get("unsupported_compression", 0),
        "unsupported_nested_archives": v.get("unsupported_nested_archives", 0),
    }


def _projects(session: Session, run_id: str) -> list[dict[str, Any]]:
    rows = session.execute(select(Project).where(Project.run_id == run_id).order_by(Project.uid)).scalars().all()
    id_to_uid = {p.id: p.uid for p in rows}
    sec = defaultdict(lambda: defaultdict(int))
    for pid, sev, n in session.execute(
        select(SecurityFinding.project_id, SecurityFinding.severity, func.count(SecurityFinding.id))
        .where(SecurityFinding.run_id == run_id)
        .group_by(SecurityFinding.project_id, SecurityFinding.severity)
    ).all():
        sec[pid][sev] += n
    qual = defaultdict(lambda: defaultdict(int))
    for pid, cat, n in session.execute(
        select(QualityFinding.project_id, QualityFinding.category, func.count(QualityFinding.id))
        .where(QualityFinding.run_id == run_id)
        .group_by(QualityFinding.project_id, QualityFinding.category)
    ).all():
        qual[pid][cat] += n
    deps = defaultdict(lambda: {"total": 0, "direct": 0, "unpinned": 0, "dev": 0})
    for pid, n, direct, unpinned, dev in session.execute(
        select(
            Dependency.project_id,
            func.count(Dependency.id),
            func.sum(case((Dependency.is_direct.is_(True), 1), else_=0)),
            func.sum(case((Dependency.is_pinned.is_(False), 1), else_=0)),
            func.sum(case((Dependency.is_dev.is_(True), 1), else_=0)),
        )
        .where(Dependency.run_id == run_id)
        .group_by(Dependency.project_id)
    ).all():
        deps[pid] = {"total": n, "direct": int(direct or 0), "unpinned": int(unpinned or 0), "dev": int(dev or 0)}
    comps = defaultdict(lambda: defaultdict(int))
    for pid, kind, n in session.execute(
        select(Component.project_id, Component.kind, func.count(Component.id))
        .where(Component.run_id == run_id)
        .group_by(Component.project_id, Component.kind)
    ).all():
        comps[pid][kind] += n
    syms = defaultdict(lambda: defaultdict(int))
    for pid, kind, n in session.execute(
        select(Symbol.project_id, Symbol.kind, func.count(Symbol.id)).where(Symbol.run_id == run_id).group_by(Symbol.project_id, Symbol.kind)
    ).all():
        syms[pid][kind] += n
    cx: dict[Any, dict[str, Any]] = {}
    for pid, avg, mx, n, long_fn in session.execute(
        select(
            Symbol.project_id,
            func.avg(Symbol.complexity),
            func.max(Symbol.complexity),
            func.count(Symbol.complexity),
            func.max(Symbol.length),
        )
        .where(Symbol.run_id == run_id, Symbol.complexity.is_not(None))
        .group_by(Symbol.project_id)
    ).all():
        cx[pid] = {"avg_complexity": round(float(avg), 2) if avg is not None else None, "max_complexity": mx, "measured_symbols": n,
                   "longest_symbol_lines": long_fn}
    langs = defaultdict(list)
    for pl in session.execute(select(ProjectLanguage).where(ProjectLanguage.run_id == run_id)).scalars():
        langs[pl.project_id].append({"language": pl.language, "files": pl.file_count, "lines": pl.line_count, "code_lines": pl.code_lines, "bytes": pl.bytes})
    status_counts = defaultdict(lambda: defaultdict(int))
    for pid, st, n in session.execute(
        select(FileRecord.project_id, FileRecord.analysis_status, func.count(FileRecord.id))
        .where(FileRecord.run_id == run_id)
        .group_by(FileRecord.project_id, FileRecord.analysis_status)
    ).all():
        status_counts[pid][st] += n
    out = []
    for p in rows:
        lang_list = sorted(langs.get(p.id, []), key=lambda x: -(x["code_lines"] or x["lines"] or 0))
        out.append(
            {
                "id": p.id,
                "uid": p.uid,
                "name": p.name,
                "root_path": p.root_path,
                "parent_uid": id_to_uid.get(p.parent_id) if p.parent_id else None,
                "depth": p.depth,
                "kind": p.kind,
                "relationship_note": p.relationship_note,
                "markers": j(p.markers_json, []),
                "ecosystems": j(p.ecosystems_json, []),
                "frameworks": j(p.frameworks_json, []),
                "primary_language": p.primary_language,
                "is_git_repo": p.is_git_repo,
                "git": j(p.git_json, None),
                "readme_path": p.readme_path,
                "stated_description": p.stated_description,
                "description_source": p.description_source,
                "manifest_name": p.manifest_name,
                "manifest_version": p.manifest_version,
                "file_count": p.file_count,
                "source_file_count": p.source_file_count,
                "test_file_count": p.test_file_count,
                "total_lines": p.total_lines,
                "code_lines": p.code_lines,
                "total_bytes": p.total_bytes,
                "entry_points": j(p.entry_points_json, {}),
                "architecture": j(p.architecture_json, {}) or {},
                "quality": j(p.quality_json, {}) or {},
                "risk": j(p.risk_json, {}) or {},
                "last_activity": p.last_activity,
                "last_activity_source": p.last_activity_source,
                "confidence": p.confidence,
                "status": p.status,
                "languages": lang_list,
                "security_counts": {s: sec[p.id].get(s, 0) for s in Severity.ORDER},
                "security_total": sum(sec[p.id].values()),
                "quality_counts": dict(qual[p.id]),
                "quality_total": sum(qual[p.id].values()),
                "dependencies": deps[p.id] if p.id in deps else {"total": 0, "direct": 0, "unpinned": 0, "dev": 0},
                "components": dict(comps[p.id]),
                "symbols": dict(syms[p.id]),
                "complexity": cx.get(p.id, {}),
                "analysis_status": dict(status_counts[p.id]),
            }
        )
    return out


def _languages(session: Session, run_id: str) -> list[dict[str, Any]]:
    rows = session.execute(
        select(
            ProjectLanguage.language,
            func.sum(ProjectLanguage.file_count),
            func.sum(ProjectLanguage.line_count),
            func.sum(ProjectLanguage.code_lines),
            func.sum(ProjectLanguage.bytes),
            func.count(func.distinct(ProjectLanguage.project_id)),
        )
        .where(ProjectLanguage.run_id == run_id)
        .group_by(ProjectLanguage.language)
    ).all()
    if not rows:  # discovery has not run: fall back to the file inventory
        rows = session.execute(
            select(
                FileRecord.language,
                func.count(FileRecord.id),
                func.coalesce(func.sum(FileRecord.line_count), 0),
                func.coalesce(func.sum(FileRecord.code_lines), 0),
                func.coalesce(func.sum(FileRecord.size_bytes), 0),
                func.count(func.distinct(FileRecord.project_id)),
            )
            .where(FileRecord.run_id == run_id, FileRecord.language.is_not(None), FileRecord.is_vendor.is_(False))
            .group_by(FileRecord.language)
        ).all()
    out = [
        {"language": lang, "files": int(f or 0), "lines": int(lines or 0), "code_lines": int(code or 0), "bytes": int(b or 0), "projects": int(np or 0)}
        for lang, f, lines, code, b, np in rows
    ]
    out.sort(key=lambda x: (-(x["code_lines"] or x["lines"]), x["language"]))
    return out


def _security(session: Session, run_id: str, cap: int, projects_by_id: dict[int, dict]) -> dict[str, Any]:
    base = SecurityFinding.run_id == run_id
    total = session.execute(select(func.count(SecurityFinding.id)).where(base)).scalar_one()

    def grp(col):
        return {k or "-": v for k, v in session.execute(select(col, func.count(SecurityFinding.id)).where(base).group_by(col)).all()}

    rows = session.execute(select(SecurityFinding).where(base).order_by(SEV_RANK, CONF_RANK, SecurityFinding.id).limit(cap)).scalars().all()
    top = [finding_dict(f, projects_by_id) for f in rows]
    by_rule = session.execute(
        select(SecurityFinding.rule_id, SecurityFinding.severity, func.count(SecurityFinding.id))
        .where(base)
        .group_by(SecurityFinding.rule_id, SecurityFinding.severity)
        .order_by(func.count(SecurityFinding.id).desc())
        .limit(50)
    ).all()
    return {
        "total": total,
        "by_severity": {s: grp(SecurityFinding.severity).get(s, 0) for s in Severity.ORDER},
        "by_class": grp(SecurityFinding.finding_class),
        "by_verification": grp(SecurityFinding.verification_status),
        "by_scanner": grp(SecurityFinding.scanner),
        "by_category": grp(SecurityFinding.category),
        "by_rule": [{"rule_id": r, "severity": s, "count": n} for r, s, n in by_rule],
        "top": top,
        "shown": len(top),
    }


def finding_dict(f: SecurityFinding, projects_by_id: dict[int, dict]) -> dict[str, Any]:
    p = projects_by_id.get(f.project_id) if f.project_id is not None else None
    return {
        "uid": f.uid or f"SEC-{f.id:06d}",
        "project_uid": p["uid"] if p else "",
        "project_name": p["name"] if p else "",
        "path": f.path,
        "line": f.line,
        "rule_id": f.rule_id,
        "category": f.category,
        "finding_class": f.finding_class,
        "severity": f.severity,
        "confidence": f.confidence,
        "verification_status": f.verification_status,
        "title": f.title,
        "description": f.description,
        "evidence": f.evidence,  # masked at analysis time; writers redact again
        "remediation": f.remediation,
        "scanner": f.scanner,
        "cwe": f.cwe,
        "fingerprint": f.fingerprint,
    }


def quality_dict(q: QualityFinding, projects_by_id: dict[int, dict]) -> dict[str, Any]:
    p = projects_by_id.get(q.project_id) if q.project_id is not None else None
    return {
        "uid": q.uid or f"QLT-{q.id:06d}",
        "project_uid": p["uid"] if p else "",
        "project_name": p["name"] if p else "",
        "path": q.path,
        "line": q.line,
        "rule_id": q.rule_id,
        "category": q.category,
        "severity": q.severity,
        "message": q.message,
        "symbol": q.symbol,
        "metric_name": q.metric_name,
        "metric_value": q.metric_value,
        "threshold": q.threshold,
        "basis": q.basis,
        "tool": q.tool,
        "fingerprint": q.fingerprint,
    }


def _quality(session: Session, run_id: str, cap: int, projects_by_id: dict[int, dict]) -> dict[str, Any]:
    base = QualityFinding.run_id == run_id
    total = session.execute(select(func.count(QualityFinding.id)).where(base)).scalar_one()
    by_cat = {k: v for k, v in session.execute(select(QualityFinding.category, func.count(QualityFinding.id)).where(base).group_by(QualityFinding.category)).all()}
    by_sev = {k: v for k, v in session.execute(select(QualityFinding.severity, func.count(QualityFinding.id)).where(base).group_by(QualityFinding.severity)).all()}
    by_tool = {k: v for k, v in session.execute(select(QualityFinding.tool, func.count(QualityFinding.id)).where(base).group_by(QualityFinding.tool)).all()}
    by_basis = {k: v for k, v in session.execute(select(QualityFinding.basis, func.count(QualityFinding.id)).where(base).group_by(QualityFinding.basis)).all()}
    rows = session.execute(select(QualityFinding).where(base).order_by(QSEV_RANK, QualityFinding.id).limit(cap)).scalars().all()
    top = [quality_dict(q, projects_by_id) for q in rows]
    return {"total": total, "by_category": by_cat, "by_severity": by_sev, "by_tool": by_tool, "by_basis": by_basis, "top": top, "shown": len(top)}


def _dependencies(session: Session, run_id: str, cap: int) -> dict[str, Any]:
    base = Dependency.run_id == run_id
    total = session.execute(select(func.count(Dependency.id)).where(base)).scalar_one()
    by_eco = {k: v for k, v in session.execute(select(Dependency.ecosystem, func.count(Dependency.id)).where(base).group_by(Dependency.ecosystem)).all()}
    unpinned = session.execute(select(func.count(Dependency.id)).where(base, Dependency.is_pinned.is_(False), Dependency.is_direct.is_(True))).scalar_one()
    direct = session.execute(select(func.count(Dependency.id)).where(base, Dependency.is_direct.is_(True))).scalar_one()
    with_license = session.execute(select(func.count(Dependency.id)).where(base, Dependency.license.is_not(None))).scalar_one()
    shared = session.execute(
        select(Dependency.ecosystem, Dependency.name, func.count(func.distinct(Dependency.project_id)), func.count(func.distinct(Dependency.resolved_version)))
        .where(base, Dependency.is_direct.is_(True))
        .group_by(Dependency.ecosystem, Dependency.name)
        .order_by(func.count(func.distinct(Dependency.project_id)).desc(), Dependency.name)
        .limit(cap)
    ).all()
    licenses = session.execute(
        select(Dependency.license, func.count(Dependency.id)).where(base, Dependency.license.is_not(None)).group_by(Dependency.license).order_by(func.count(Dependency.id).desc()).limit(30)
    ).all()
    return {
        "total": total,
        "direct": direct,
        "transitive": total - direct,
        "unpinned_direct": unpinned,
        "with_license": with_license,
        "by_ecosystem": by_eco,
        "shared": [{"ecosystem": e, "name": n, "projects": p, "versions": v} for e, n, p, v in shared],
        "licenses": [{"license": lic, "count": n} for lic, n in licenses],
    }


def _duplicates(session: Session, run_id: str, cap: int, projects_by_id: dict[int, dict]) -> dict[str, Any]:
    usable = [ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE]
    cnt = func.count(FileRecord.id).label("n")
    size = func.max(FileRecord.size_bytes).label("size")
    groups_q = (
        select(FileRecord.sha256, cnt, size, func.count(func.distinct(FileRecord.project_id)).label("nproj"))
        .where(FileRecord.run_id == run_id, FileRecord.sha256.is_not(None), FileRecord.size_bytes > 0, FileRecord.extraction_status.in_(usable))
        .group_by(FileRecord.sha256)
        .having(func.count(FileRecord.id) > 1)
    )
    sub = groups_q.subquery()
    n_groups = session.execute(select(func.count()).select_from(sub)).scalar_one()
    wasted = session.execute(select(func.coalesce(func.sum((sub.c.n - 1) * sub.c.size), 0))).scalar_one()
    top = session.execute(groups_q.order_by(((func.count(FileRecord.id) - 1) * func.max(FileRecord.size_bytes)).desc(), FileRecord.sha256).limit(cap)).all()
    exact = []
    for sha, n, size, nproj in top:
        paths = session.execute(
            select(FileRecord.rel_path, FileRecord.project_id).where(FileRecord.run_id == run_id, FileRecord.sha256 == sha).order_by(FileRecord.rel_path).limit(20)
        ).all()
        exact.append(
            {
                "sha256": sha,
                "count": n,
                "size_bytes": size,
                "projects": nproj,
                "paths": [{"path": pth, "project_uid": (projects_by_id.get(pid) or {}).get("uid", "")} for pth, pid in paths],
            }
        )
    sims = session.execute(select(ProjectSimilarity).where(ProjectSimilarity.run_id == run_id).order_by(ProjectSimilarity.combined.desc()).limit(cap)).scalars().all()
    similar_projects = [
        {
            "a_uid": (projects_by_id.get(s.project_a_id) or {}).get("uid", str(s.project_a_id)),
            "a_name": (projects_by_id.get(s.project_a_id) or {}).get("name", ""),
            "b_uid": (projects_by_id.get(s.project_b_id) or {}).get("uid", str(s.project_b_id)),
            "b_name": (projects_by_id.get(s.project_b_id) or {}).get("name", ""),
            "content_jaccard": s.content_jaccard,
            "containment_a_in_b": s.containment_a_in_b,
            "containment_b_in_a": s.containment_b_in_a,
            "structure_jaccard": s.structure_jaccard,
            "dependency_jaccard": s.dependency_jaccard,
            "similar_file_ratio": s.similar_file_ratio,
            "name_similarity": s.name_similarity,
            "combined": s.combined,
            "classification": s.classification,
            "confidence": s.confidence,
            "evidence": j(s.evidence_json, {}),
        }
        for s in sims
    ]
    n_sim = session.execute(select(func.count(ProjectSimilarity.id)).where(ProjectSimilarity.run_id == run_id)).scalar_one()
    cand_counts = {k: v for k, v in session.execute(
        select(DuplicateCandidate.kind, func.count(DuplicateCandidate.id)).where(DuplicateCandidate.run_id == run_id).group_by(DuplicateCandidate.kind)
    ).all()}
    cands = session.execute(
        select(DuplicateCandidate)
        .where(DuplicateCandidate.run_id == run_id, DuplicateCandidate.kind != "exact_file_group")
        .order_by(DuplicateCandidate.kind, DuplicateCandidate.similarity.desc().nulls_last(), DuplicateCandidate.id)
        .limit(cap)
    ).scalars().all()
    candidates = [
        {
            "kind": c.kind,
            "left": c.left_ref,
            "right": c.right_ref,
            "left_project_uid": (projects_by_id.get(c.left_project_id) or {}).get("uid", ""),
            "right_project_uid": (projects_by_id.get(c.right_project_id) or {}).get("uid", ""),
            "members": c.member_count,
            "size_bytes": c.size_bytes,
            "similarity": c.similarity,
            "method": c.method,
            "classification": c.classification,
            "confidence": c.confidence,
            "evidence": j(c.evidence_json, {}),
        }
        for c in cands
    ]
    return {
        "exact_groups": n_groups,
        "wasted_bytes": int(wasted or 0),
        "exact": exact,
        "similar_projects_total": n_sim,
        "similar_projects": similar_projects,
        "candidate_counts": cand_counts,
        "candidates": candidates,
    }


def _components(session: Session, run_id: str) -> dict[str, Any]:
    by_kind = {k: v for k, v in session.execute(
        select(Component.kind, func.count(Component.id)).where(Component.run_id == run_id).group_by(Component.kind)
    ).all()}
    total = sum(by_kind.values())
    return {"total": total, "by_kind": by_kind}


def _events(session: Session, run_id: str, cap: int = 200) -> dict[str, Any]:
    counts = {k: v for k, v in session.execute(select(RunEvent.level, func.count(RunEvent.id)).where(RunEvent.run_id == run_id).group_by(RunEvent.level)).all()}
    rows = session.execute(
        select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.level.in_(["error", "warning"])).order_by(
            case((RunEvent.level == "error", 0), else_=1), RunEvent.id
        ).limit(cap)
    ).scalars().all()
    return {
        "counts": counts,
        "recent": [{"level": e.level, "phase": e.phase, "code": e.code, "message": e.message, "path": e.path, "at": e.created_at} for e in rows],
    }


def _exclusions(session: Session, run_id: str) -> dict[str, Any]:
    reasons: dict[tuple[str, str], int] = defaultdict(int)
    rows = session.execute(
        select(FileRecord.analysis_status, FileRecord.exclusion_reason, func.count(FileRecord.id))
        .where(FileRecord.run_id == run_id, FileRecord.analysis_status.in_([AnalysisStatus.EXCLUDED, AnalysisStatus.METADATA_ONLY, AnalysisStatus.FAILED]))
        .group_by(FileRecord.analysis_status, FileRecord.exclusion_reason)
        .limit(20000)
    ).all()
    for st, reason, n in rows:
        norm = re.sub(r"\d+", "N", reason or "(no reason recorded)")
        reasons[(st, norm)] += n
    x_rows = session.execute(
        select(FileRecord.extraction_status, FileRecord.extraction_reason, func.count(FileRecord.id))
        .where(FileRecord.run_id == run_id, FileRecord.extraction_status.in_(
            [ExtractionStatus.BLOCKED, ExtractionStatus.ENCRYPTED, ExtractionStatus.FAILED, ExtractionStatus.DUPLICATE_PATH]))
        .group_by(FileRecord.extraction_status, FileRecord.extraction_reason)
        .limit(5000)
    ).all()
    xr: dict[tuple[str, str], int] = defaultdict(int)
    for st, reason, n in x_rows:
        xr[(st, re.sub(r"\d+", "N", reason or "(no reason recorded)"))] += n
    return {
        "analysis": sorted(({"status": s, "reason": r, "count": n} for (s, r), n in reasons.items()), key=lambda x: -x["count"]),
        "extraction": sorted(({"status": s, "reason": r, "count": n} for (s, r), n in xr.items()), key=lambda x: -x["count"]),
    }


def _insights(session: Session, run_id: str, projects_by_id: dict[int, dict]) -> list[dict[str, Any]]:
    rows = session.execute(select(Insight).where(Insight.run_id == run_id).order_by(Insight.project_id.nulls_first(), Insight.category, Insight.id)).scalars().all()
    return [
        {
            "project_id": i.project_id,
            "project_uid": (projects_by_id.get(i.project_id) or {}).get("uid", "") if i.project_id else "",
            "category": i.category,
            "statement": i.statement,
            "basis": i.basis,
            "confidence": i.confidence,
            "evidence": _as_list(j(i.evidence_json, [])),
            "source": i.source,
        }
        for i in rows
    ]


def _recommendations(session: Session, run_id: str, projects_by_id: dict[int, dict]) -> list[dict[str, Any]]:
    rows = session.execute(select(Recommendation).where(Recommendation.run_id == run_id).order_by(Recommendation.priority, Recommendation.id)).scalars().all()
    return [
        {
            "project_id": r.project_id,
            "project_uid": (projects_by_id.get(r.project_id) or {}).get("uid", "") if r.project_id else "",
            "project_name": (projects_by_id.get(r.project_id) or {}).get("name", "") if r.project_id else "Portfolio",
            "priority": r.priority,
            "category": r.category,
            "title": r.title,
            "rationale": r.rationale,
            "evidence": _as_list(j(r.evidence_json, [])),
            "effort": r.effort,
            "source": r.source,
        }
        for r in rows
    ]


def _ai(session: Session, run_id: str, projects_by_id: dict[int, dict]) -> list[dict[str, Any]]:
    rows = session.execute(select(AIAnalysis).where(AIAnalysis.run_id == run_id).order_by(AIAnalysis.id)).scalars().all()
    return [
        {
            "project_uid": (projects_by_id.get(a.project_id) or {}).get("uid", "") if a.project_id else "",
            "provider": a.provider,
            "model": a.model,
            "status": a.status,
            "files_sent": len(j(a.files_sent_json, []) or []),
            "chars_sent": a.chars_sent,
            "estimated_tokens": a.estimated_tokens,
            "redactions": a.redactions,
            "user_confirmed": a.user_confirmed,
            "packet_path": a.packet_path,
            "created_at": a.created_at,
            "completed_at": a.completed_at,
            "error": a.error,
        }
        for a in rows
    ]


def load_d365_section(session: Session, run_id: str) -> dict[str, Any] | None:
    try:
        from cia.d365.report import build_d365_section
    except Exception:
        return None
    try:
        sec = build_d365_section(session, run_id)
    except Exception as exc:  # the D365 module must never break the main reports
        return {"title": "Microsoft Dynamics 365 Finance & Operations", "summary": [f"D365 section could not be built: {type(exc).__name__}: {exc}"],
                "kpis": [], "tables": [], "limitations": [], "error": True}
    if not sec:
        return None
    return {
        "title": sec.get("title") or "Microsoft Dynamics 365 Finance & Operations",
        "summary": list(sec.get("summary") or []),
        "kpis": list(sec.get("kpis") or []),
        "tables": list(sec.get("tables") or []),
        "limitations": list(sec.get("limitations") or []),
    }


def load_android_section(run: AnalysisRun | None) -> dict[str, Any] | None:
    """Android packages (APK) inspected by the security phase (outputs/android_apks.json), or None."""
    if run is None or not run.workspace_path:
        return None
    try:
        from cia.android.report import build_android_section, load_apk_facts

        apks = load_apk_facts(Path(run.workspace_path) / "outputs")
        return build_android_section(apks) if apks else None
    except Exception as exc:  # the Android section must never break the main reports
        return {"title": "Android packages (APK)", "summary": [f"Android section could not be built: {type(exc).__name__}: {exc}"],
                "kpis": [], "tables": [], "limitations": [], "error": True}


def build_context(session: Session, run_id: str, settings: Any | None = None) -> ReportContext:
    run = session.get(AnalysisRun, run_id)
    if run is None:
        raise ValueError(f"unknown run {run_id}")
    caps = {
        "findings": 2000,
        "html_findings": getattr(getattr(settings, "reports", None), "max_html_findings", 20000) if settings else 20000,
        "docx_findings_per_project": getattr(getattr(settings, "reports", None), "max_docx_findings_per_project", 60) if settings else 60,
        "excel_rows": getattr(getattr(settings, "reports", None), "max_excel_rows", 1_000_000) if settings else 1_000_000,
        "list": 200,
    }
    archive = session.execute(select(Archive).where(Archive.run_id == run_id, Archive.parent_archive_id.is_(None))).scalars().first()
    nested = session.execute(select(func.count(Archive.id)).where(Archive.run_id == run_id, Archive.parent_archive_id.is_not(None))).scalar_one()
    tool_versions = j(run.tool_versions_json, {}) or {}
    tool_runs = [
        {"tool": t.tool, "version": t.version, "status": t.status, "project_id": t.project_id, "duration_seconds": t.duration_seconds,
         "exit_code": t.exit_code, "findings": t.findings_count, "error": t.error, "details": j(t.details_json, {})}
        for t in session.execute(select(ToolRun).where(ToolRun.run_id == run_id).order_by(ToolRun.id)).scalars()
    ]
    for t in tool_runs:
        if t["version"] and t["tool"] not in tool_versions:
            tool_versions[t["tool"]] = t["version"]
    coverage = compute_coverage(session, run_id)
    projects = _projects(session, run_id)
    by_id = {p["id"]: p for p in projects}
    ecos: dict[str, int] = defaultdict(int)
    for p in projects:
        for e in p["ecosystems"]:
            ecos[e] += 1
    ctx = ReportContext(
        run_id=run_id,
        generated_at=utcnow(),
        identity=_identity(run, archive),
        archive=_archive(archive, nested),
        config=j(run.config_json, {}) or {},
        tool_versions=tool_versions,
        tool_runs=tool_runs,
        coverage=coverage,
        projects=projects,
        languages=_languages(session, run_id),
        ecosystems=dict(sorted(ecos.items(), key=lambda kv: -kv[1])),
        security=_security(session, run_id, caps["findings"], by_id),
        quality=_quality(session, run_id, caps["findings"], by_id),
        dependencies=_dependencies(session, run_id, caps["list"]),
        duplicates=_duplicates(session, run_id, caps["list"], by_id),
        components=_components(session, run_id),
        events=_events(session, run_id),
        ai=_ai(session, run_id, by_id),
        insights=_insights(session, run_id, by_id),
        recommendations=_recommendations(session, run_id, by_id),
        exclusions=_exclusions(session, run_id),
        d365=load_d365_section(session, run_id),
        android=load_android_section(run),
        limitations=[],
        caps=caps,
    )
    if ctx.security["total"] > ctx.security["shown"]:
        ctx.note(f"Security findings: the summary lists {ctx.security['shown']} of {ctx.security['total']}; all findings are in the XLSX and JSON exports.")
    if ctx.quality["total"] > ctx.quality["shown"]:
        ctx.note(f"Quality findings: the summary lists {ctx.quality['shown']} of {ctx.quality['total']}; all findings are in the XLSX and JSON exports.")
    if ctx.duplicates["exact_groups"] > len(ctx.duplicates["exact"]):
        ctx.note(f"Duplicate files: {len(ctx.duplicates['exact'])} of {ctx.duplicates['exact_groups']} duplicate groups are listed (largest first).")
    if ctx.duplicates["similar_projects_total"] > len(ctx.duplicates["similar_projects"]):
        ctx.note(f"Similar projects: {len(ctx.duplicates['similar_projects'])} of {ctx.duplicates['similar_projects_total']} pairs are listed.")
    ctx.limitations = collect_limitations(session, run_id)
    return ctx


# --------------------------------------------------------------------------------------- detail queries


def project_security(session: Session, run_id: str, project_id: int, limit: int, projects_by_id: dict[int, dict]) -> list[dict[str, Any]]:
    rows = session.execute(
        select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.project_id == project_id)
        .order_by(SEV_RANK, CONF_RANK, SecurityFinding.id).limit(limit)
    ).scalars().all()
    return [finding_dict(f, projects_by_id) for f in rows]


def project_quality(session: Session, run_id: str, project_id: int, limit: int, projects_by_id: dict[int, dict]) -> list[dict[str, Any]]:
    rows = session.execute(
        select(QualityFinding).where(QualityFinding.run_id == run_id, QualityFinding.project_id == project_id)
        .order_by(QSEV_RANK, QualityFinding.id).limit(limit)
    ).scalars().all()
    return [quality_dict(q, projects_by_id) for q in rows]


def project_components(session: Session, run_id: str, project_id: int, kinds: list[str], limit: int) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Component, FileRecord.rel_path)
        .join(FileRecord, FileRecord.id == Component.file_id, isouter=True)
        .where(Component.run_id == run_id, Component.project_id == project_id, Component.kind.in_(kinds))
        .order_by(Component.kind, Component.name, Component.id)
        .limit(limit)
    ).all()
    return [
        {"kind": c.kind, "name": c.name, "detail": c.detail, "path": path, "line": c.line, "method": c.method, "confidence": c.confidence,
         "metadata": j(c.metadata_json, {})}
        for c, path in rows
    ]


def project_dependencies(session: Session, run_id: str, project_id: int, limit: int) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Dependency).where(Dependency.run_id == run_id, Dependency.project_id == project_id)
        .order_by(Dependency.is_direct.desc(), Dependency.ecosystem, Dependency.name).limit(limit)
    ).scalars().all()
    return [dependency_dict(d) for d in rows]


def dependency_dict(d: Dependency, project_uid: str = "") -> dict[str, Any]:
    return {
        "project_uid": project_uid,
        "ecosystem": d.ecosystem,
        "name": d.name,
        "version_spec": d.version_spec,
        "resolved_version": d.resolved_version,
        "is_direct": d.is_direct,
        "is_dev": d.is_dev,
        "scope": d.scope,
        "is_pinned": d.is_pinned,
        "license": d.license,
        "license_source": d.license_source,
        "purl": d.purl,
        "manifest_path": d.manifest_path,
        "line": d.line,
        "source": d.source,
        "parent": d.parent,
    }


def project_symbols_summary(session: Session, run_id: str, project_id: int, limit: int = 15) -> list[dict[str, Any]]:
    """Top-level modules/directories with class/function counts (module structure)."""
    rows = session.execute(
        select(FileRecord.rel_path, Symbol.kind)
        .join(Symbol, Symbol.file_id == FileRecord.id)
        .where(Symbol.run_id == run_id, Symbol.project_id == project_id)
        .limit(200_000)
    ).all()
    proj_root = session.execute(select(Project.root_path).where(Project.id == project_id)).scalar_one_or_none() or ""
    agg: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for path, kind in rows:
        rel = path[len(proj_root) + 1 :] if proj_root and path.startswith(proj_root + "/") else path
        top = rel.split("/", 1)[0] if "/" in rel else "(project root)"
        agg[top][kind] += 1
    out = [{"module": m, **{k: v for k, v in kinds.items()}, "total": sum(kinds.values())} for m, kinds in agg.items()]
    out.sort(key=lambda x: -x["total"])
    return out[:limit]


def project_long_symbols(session: Session, run_id: str, project_id: int, limit: int = 10) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Symbol, FileRecord.rel_path)
        .join(FileRecord, FileRecord.id == Symbol.file_id)
        .where(Symbol.run_id == run_id, Symbol.project_id == project_id, Symbol.complexity.is_not(None))
        .order_by(Symbol.complexity.desc(), Symbol.length.desc())
        .limit(limit)
    ).all()
    return [
        {"name": s.qualified_name or s.name, "kind": s.kind, "complexity": s.complexity, "length": s.length, "nesting": s.nesting,
         "path": path, "line": s.line_start, "method": s.method, "complexity_method": (j(s.metadata_json, {}) or {}).get("complexity_method")}
        for s, path in rows
    ]


def iter_query(session: Session, stmt, batch: int = 5000) -> Iterator[Any]:
    """Stream rows of a query in id-ordered pages (stmt must select a model or include its id first)."""
    result = session.execute(stmt.execution_options(yield_per=batch))
    for row in result:
        yield row


def iter_files(session: Session, run_id: str, where: list[Any] | None = None, batch: int = 5000) -> Iterator[FileRecord]:
    last = 0
    conds = [FileRecord.run_id == run_id, *(where or [])]
    while True:
        rows = session.execute(select(FileRecord).where(*conds, FileRecord.id > last).order_by(FileRecord.id).limit(batch)).scalars().all()
        if not rows:
            return
        for r in rows:
            yield r
        last = rows[-1].id
        session.expunge_all()


def iter_model(session: Session, model: Any, run_id: str, where: list[Any] | None = None, batch: int = 5000, order: Any = None) -> Iterator[Any]:
    last = 0
    conds = [model.run_id == run_id, *(where or [])]
    while True:
        rows = session.execute(select(model).where(*conds, model.id > last).order_by(model.id).limit(batch)).scalars().all()
        if not rows:
            return
        for r in rows:
            yield r
        last = rows[-1].id
        session.expunge_all()


def _as_list(value: Any) -> list[Any]:
    """Evidence is normally a list of {"path", "line"} dicts; tolerate a single dict or scalar."""
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return value
    return [value]
