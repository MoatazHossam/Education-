"""Analysis data API: projects, findings (+CSV export), portfolio statistics, evidence viewer, D365."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select

from cia.api.deps import db, get_settings, iso, loads, project_by_uid, require_run
from cia.archive.safety import ensure_within
from cia.core.constants import ExtractionStatus, RunStatus, Severity
from cia.security.phase import portfolio_risk
from cia.core.masking import redact_line
from cia.database.models import (
    AnalysisRun,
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
    SecurityFinding,
)

router = APIRouter(prefix="/api")

SEV_ORDER = {s: i for i, s in enumerate(Severity.ORDER)}
_MASKED_RE = re.compile(r"\[REDACTED[^\]]*\]")


def safe_redact(text: str | None) -> str | None:
    """Defence-in-depth redaction of stored evidence that leaves already-masked segments untouched."""
    if not text:
        return text
    out, pos = [], 0
    for m in _MASKED_RE.finditer(text):
        out.append(redact_line(text[pos : m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(redact_line(text[pos:]))
    return "".join(out)
MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
MAX_CONTEXT = 200


def _sev_counts(s, model, run_id: str) -> dict[int | None, dict[str, int]]:
    out: dict[int | None, dict[str, int]] = {}
    for pid, sev, n in s.execute(
        select(model.project_id, model.severity, func.count(model.id)).where(model.run_id == run_id).group_by(model.project_id, model.severity)
    ).all():
        out.setdefault(pid, {})[sev] = n
    return out


def _project_brief(p: Project, uid_by_id: dict[int, str], sec: dict, qual: dict) -> dict[str, Any]:
    return {
        "uid": p.uid,
        "name": p.name,
        "root_path": p.root_path,
        "kind": p.kind,
        "parent_uid": uid_by_id.get(p.parent_id) if p.parent_id else None,
        "depth": p.depth,
        "relationship_note": p.relationship_note,
        "primary_language": p.primary_language,
        "ecosystems": loads(p.ecosystems_json, []),
        "file_count": p.file_count,
        "source_file_count": p.source_file_count,
        "test_file_count": p.test_file_count,
        "total_lines": p.total_lines,
        "code_lines": p.code_lines,
        "is_git_repo": p.is_git_repo,
        "confidence": p.confidence,
        "status": p.status,
        "security": sec.get(p.id, {}),
        "quality": qual.get(p.id, {}),
        "stated_description": p.stated_description,
    }


@router.get("/runs/{run_id}/projects")
def projects(request: Request, run_id: str, q: str | None = None, kind: str | None = None, language: str | None = None) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        rows = s.execute(select(Project).where(Project.run_id == run_id).order_by(Project.uid)).scalars().all()
        uid_by_id = {p.id: p.uid for p in rows}
        sec = _sev_counts(s, SecurityFinding, run_id)
        qual = _sev_counts(s, QualityFinding, run_id)
        items = []
        ql = (q or "").strip().lower()
        for p in rows:
            if kind and p.kind != kind:
                continue
            if language and (p.primary_language or "") != language:
                continue
            if ql and ql not in f"{p.uid} {p.name} {p.root_path} {p.primary_language or ''}".lower():
                continue
            items.append(_project_brief(p, uid_by_id, sec, qual))
        kinds = sorted({p.kind for p in rows})
        langs = sorted({p.primary_language for p in rows if p.primary_language})
        return {"projects": items, "total": len(rows), "kinds": kinds, "languages": langs}


@router.get("/runs/{run_id}/projects/{uid}")
def project_detail(request: Request, run_id: str, uid: str) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        p = project_by_uid(s, run_id, uid)
        all_p = s.execute(select(Project.id, Project.uid, Project.parent_id).where(Project.run_id == run_id)).all()
        uid_by_id = {i: u for i, u, _ in all_p}
        children = [u for i, u, par in all_p if par == p.id]
        sec = _sev_counts(s, SecurityFinding, run_id)
        qual = _sev_counts(s, QualityFinding, run_id)
        data = _project_brief(p, uid_by_id, sec, qual)
        langs = s.execute(
            select(ProjectLanguage).where(ProjectLanguage.run_id == run_id, ProjectLanguage.project_id == p.id).order_by(ProjectLanguage.code_lines.desc(), ProjectLanguage.line_count.desc())
        ).scalars().all()
        comps = s.execute(
            select(Component.kind, func.count(Component.id)).where(Component.run_id == run_id, Component.project_id == p.id).group_by(Component.kind)
        ).all()
        top_comps = s.execute(
            select(Component, FileRecord.rel_path)
            .join(FileRecord, FileRecord.id == Component.file_id, isouter=True)
            .where(Component.run_id == run_id, Component.project_id == p.id, Component.kind.in_(["endpoint", "integration", "db_table", "entry_point", "queue", "cache", "auth", "background_job", "docker_service"]))
            .order_by(Component.kind, Component.name)
            .limit(300)
        ).all()
        deps = s.execute(
            select(Dependency).where(Dependency.run_id == run_id, Dependency.project_id == p.id).order_by(Dependency.ecosystem, Dependency.name).limit(500)
        ).scalars().all()
        insights = s.execute(select(Insight).where(Insight.run_id == run_id, Insight.project_id == p.id).order_by(Insight.category)).scalars().all()
        recs = s.execute(
            select(Recommendation).where(Recommendation.run_id == run_id, Recommendation.project_id == p.id).order_by(Recommendation.priority)
        ).scalars().all()
        arch = loads(p.architecture_json, {}) or {}
        data.update(
            {
                "children": children,
                "markers": loads(p.markers_json, []),
                "frameworks": loads(p.frameworks_json, []),
                "git": loads(p.git_json),
                "readme_path": p.readme_path,
                "description_source": p.description_source,
                "manifest_name": p.manifest_name,
                "manifest_version": p.manifest_version,
                "total_bytes": p.total_bytes,
                "last_activity": iso(p.last_activity),
                "last_activity_source": p.last_activity_source,
                "languages": [
                    {"language": lg.language, "files": lg.file_count, "lines": lg.line_count, "code_lines": lg.code_lines, "bytes": lg.bytes}
                    for lg in langs
                ],
                "component_counts": {k: n for k, n in comps},
                "components": [
                    {"kind": c.kind, "name": c.name, "detail": c.detail, "path": path, "line": c.line, "confidence": c.confidence, "method": c.method}
                    for c, path in top_comps
                ],
                "dependencies": [
                    {"ecosystem": d.ecosystem, "name": d.name, "version_spec": d.version_spec, "resolved_version": d.resolved_version,
                     "is_direct": d.is_direct, "is_dev": d.is_dev, "is_pinned": d.is_pinned, "license": d.license, "manifest_path": d.manifest_path}
                    for d in deps
                ],
                "insights": [
                    {"category": i.category, "statement": i.statement, "basis": i.basis, "confidence": i.confidence,
                     "evidence": loads(i.evidence_json, []), "source": i.source}
                    for i in insights
                ],
                "recommendations": [
                    {"priority": r.priority, "category": r.category, "title": r.title, "rationale": r.rationale,
                     "evidence": loads(r.evidence_json, []), "effort": r.effort}
                    for r in recs
                ],
                "architecture": arch,
                "diagrams": extract_diagrams(arch),
                "quality_summary": loads(p.quality_json, {}),
                "risk_summary": loads(p.risk_json, {}),
                "entry_points": loads(p.entry_points_json, {}),
            }
        )
        return data


def extract_diagrams(arch: Any) -> list[dict[str, str]]:
    """Find Mermaid diagram sources in architecture_json whatever its exact shape."""
    out: list[dict[str, str]] = []
    if not isinstance(arch, dict):
        return out
    diags = arch.get("diagrams")
    if isinstance(diags, dict):
        for name, val in diags.items():
            if isinstance(val, str):
                out.append({"title": str(name), "mermaid": val})
            elif isinstance(val, dict) and isinstance(val.get("mermaid"), str):
                out.append({"title": str(val.get("title") or name), "mermaid": val["mermaid"], "note": str(val.get("note") or "")})
    elif isinstance(diags, list):
        for i, val in enumerate(diags):
            if isinstance(val, dict) and isinstance(val.get("mermaid"), str):
                out.append({"title": str(val.get("title") or val.get("name") or f"Diagram {i + 1}"), "mermaid": val["mermaid"], "note": str(val.get("note") or "")})
    return out


# ------------------------------------------------------------------------------------ findings
def _findings_query(s, run_id: str, ftype: str, project: str | None, severity: str | None, file: str | None, q: str | None):
    model = SecurityFinding if ftype == "security" else QualityFinding
    stmt = select(model, Project.uid, Project.name).join(Project, Project.id == model.project_id, isouter=True).where(model.run_id == run_id)
    if project:
        stmt = stmt.where(Project.uid == project)
    if severity:
        sevs = [x.strip() for x in severity.split(",") if x.strip()]
        stmt = stmt.where(model.severity.in_(sevs))
    if file:
        stmt = stmt.where(model.path.like(f"%{file}%"))
    if q:
        like = f"%{q}%"
        if model is SecurityFinding:
            stmt = stmt.where(or_(model.title.like(like), model.rule_id.like(like), model.description.like(like), model.path.like(like), model.uid.like(like)))
        else:
            stmt = stmt.where(or_(model.message.like(like), model.rule_id.like(like), model.path.like(like), model.uid.like(like), model.symbol.like(like)))
    return model, stmt


def analysis_basis(scanner: str | None, rule_id: str | None, finding_class: str | None, meta: dict | None) -> str | None:
    """Evidence tier for a security finding, so the reader can trust the right ones:

    - ``"dataflow"``  — backed by data-flow / taint reachability (CIA's taint engines): a value was actually
      traced from a request source into a sink, within or across functions/files.
    - ``"pattern"``   — a CIA pattern-rule match (a suspicious construct was seen; no data-flow was traced).
    - ``None``        — not one of those (dependency/secret/file findings, external-tool findings).

    Pure and derivable from fields the API already has, so it is testable and also drives the CSV export.
    """
    basis = str((meta or {}).get("basis") or "")
    if scanner == "cia-taint" or "data_flow" in basis or (rule_id or "").startswith("CIA-TAINT"):
        return "dataflow"
    if (rule_id or "").startswith("CIA-SEC-") and finding_class in ("vulnerability", "weakness"):
        return "pattern"
    return None


def _finding_dict(model, f, puid, pname) -> dict[str, Any]:
    if model is SecurityFinding:
        from cia.security.fixes import suggest_fix

        return {
            "uid": f.uid, "type": "security", "severity": f.severity, "confidence": f.confidence,
            "verification_status": f.verification_status, "title": f.title, "description": f.description,
            "category": f.category, "finding_class": f.finding_class, "rule_id": f.rule_id, "scanner": f.scanner,
            "analysis_basis": analysis_basis(f.scanner, f.rule_id, f.finding_class, loads(f.metadata_json, {})),
            "path": f.path, "line": f.line, "evidence": safe_redact(f.evidence),
            "remediation": f.remediation, "cwe": f.cwe, "project_uid": puid, "project_name": pname,
            "suggested_fix": suggest_fix(f.rule_id, f.category, f.cwe, f.remediation or "").as_dict(),
        }
    return {
        "uid": f.uid, "type": "quality", "severity": f.severity, "category": f.category, "rule_id": f.rule_id,
        "title": f.message, "message": f.message, "symbol": f.symbol, "metric_name": f.metric_name,
        "metric_value": f.metric_value, "threshold": f.threshold, "basis": f.basis, "tool": f.tool,
        "path": f.path, "line": f.line, "project_uid": puid, "project_name": pname,
    }


def _check_type(ftype: str) -> str:
    if ftype not in ("security", "quality"):
        raise HTTPException(status_code=400, detail="type must be 'security' or 'quality'")
    return ftype


def _fingerprints_for_run(s, run_id: str) -> set[str]:
    """Stable fingerprints of every security finding of a run (for baseline diff)."""
    from cia.triage.core import stable_fingerprint

    rows = s.execute(select(SecurityFinding).where(SecurityFinding.run_id == run_id)).scalars().all()
    return {stable_fingerprint(r.rule_id, r.path, r.evidence or "", r.line) for r in rows}


@router.get("/runs/{run_id}/findings")
def findings(
    request: Request,
    run_id: str,
    type: str = "security",
    project: str | None = None,
    severity: str | None = None,
    file: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 50,
    baseline_run: str | None = None,
    new_only: bool = False,
    suppress: str | None = None,
) -> dict[str, Any]:
    settings = get_settings(request)
    ftype = _check_type(type)
    page = max(1, page)
    page_size = min(max(1, page_size), 500)
    # Triage (baseline diff + .ciaignore suppression) applies to security findings only.
    triage_on = ftype == "security" and (bool(baseline_run) or new_only or bool((suppress or "").strip()))
    with db(settings) as s:
        require_run(s, run_id)
        model, stmt = _findings_query(s, run_id, ftype, project, severity, file, q)

        if triage_on:
            from cia.triage import Finding, Suppression, apply_triage

            rows_all = s.execute(stmt).all()
            by_fp: dict[int, tuple[Any, Any, Any]] = {}
            findings_list: list[Finding] = []
            for f, puid, pname in rows_all:
                fin = Finding(rule_id=f.rule_id, path=f.path, line=f.line, severity=f.severity,
                              category=f.category, title=f.title or "", evidence=f.evidence or "",
                              cwe=f.cwe, scanner=f.scanner)
                findings_list.append(fin)
                by_fp[id(fin)] = (f, puid, pname)
            base_fps: set[str] = set()
            if baseline_run:
                require_run(s, baseline_run)
                base_fps = _fingerprints_for_run(s, baseline_run)
                new_only = True
            sup = Suppression.parse(suppress or "")
            res = apply_triage(findings_list, sup, base_fps, new_only=new_only)
            shown = res.shown
            total = len(shown)
            shown.sort(key=lambda x: (-x.severity_rank(), x.path or "", x.line or 0))
            window = shown[(page - 1) * page_size: (page - 1) * page_size + page_size]
            counts: dict[str, int] = {}
            for fin in shown:
                counts[fin.severity] = counts.get(fin.severity, 0) + 1
            items = []
            for fin in window:
                f, puid, pname = by_fp[id(fin)]
                d = _finding_dict(model, f, puid, pname)
                d["fingerprint"] = fin.fingerprint
                items.append(d)
            return {
                "type": ftype, "total": total, "page": page, "page_size": page_size,
                "severity_counts": counts, "items": items,
                "triage": res.counts(),
            }

        total = s.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        sev_rank = {sev: i for i, sev in enumerate(Severity.ORDER)}
        from sqlalchemy import case

        order = case(*[(model.severity == k, v) for k, v in sev_rank.items()], else_=9)
        rows = s.execute(stmt.order_by(order, model.path, model.line).offset((page - 1) * page_size).limit(page_size)).all()
        counts = {
            sev: n
            for sev, n in s.execute(select(model.severity, func.count(model.id)).where(model.run_id == run_id).group_by(model.severity)).all()
        }
        return {
            "type": ftype,
            "total": total,
            "page": page,
            "page_size": page_size,
            "severity_counts": counts,
            "items": [_finding_dict(model, f, puid, pname) for f, puid, pname in rows],
        }


@router.get("/runs/{run_id}/findings.csv")
def findings_csv(
    request: Request,
    run_id: str,
    type: str = "security",
    project: str | None = None,
    severity: str | None = None,
    file: str | None = None,
    q: str | None = None,
) -> StreamingResponse:
    settings = get_settings(request)
    ftype = _check_type(type)
    with db(settings) as s:
        require_run(s, run_id)

    def gen():
        with db(settings) as s2:
            model, stmt = _findings_query(s2, run_id, ftype, project, severity, file, q)
            buf = io.StringIO()
            w = csv.writer(buf)
            header_done = False
            for f, puid, pname in s2.execute(stmt.order_by(model.id)).yield_per(1000):
                d = _finding_dict(model, f, puid, pname)
                if not header_done:
                    w.writerow(list(d.keys()))
                    header_done = True
                w.writerow([_csv_safe(v) for v in d.values()])
                if buf.tell() > 64 * 1024:
                    yield buf.getvalue()
                    buf.seek(0)
                    buf.truncate()
            if not header_done:
                w.writerow(["uid", "type", "severity", "title", "path", "line"])
            yield buf.getvalue()

    fname = f"CIA_{ftype}_findings_{run_id}.csv"
    return StreamingResponse(gen(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _csv_safe(v: Any) -> Any:
    """Neutralise spreadsheet formula injection in exported text cells."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


# ----------------------------------------------------------------------------------- portfolio
@router.get("/coverage")
def coverage(request: Request) -> dict[str, Any]:
    """The CWE Top 25 / OWASP Top 10 coverage matrix (same data as `cia coverage`); run-independent."""
    get_settings(request)  # auth/consistency with other routes
    from cia.coverage import build_report

    return build_report().to_dict()


@router.get("/runs/{run_id}/portfolio")
def portfolio(request: Request, run_id: str) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        run = require_run(s, run_id)
        kinds = dict(s.execute(select(Project.kind, func.count(Project.id)).where(Project.run_id == run_id).group_by(Project.kind)).all())
        langs = s.execute(
            select(ProjectLanguage.language, func.sum(ProjectLanguage.file_count), func.sum(ProjectLanguage.line_count), func.sum(ProjectLanguage.code_lines))
            .where(ProjectLanguage.run_id == run_id)
            .group_by(ProjectLanguage.language)
        ).all()
        sec_sev = dict(s.execute(select(SecurityFinding.severity, func.count(SecurityFinding.id)).where(SecurityFinding.run_id == run_id).group_by(SecurityFinding.severity)).all())
        sec_class = dict(s.execute(select(SecurityFinding.finding_class, func.count(SecurityFinding.id)).where(SecurityFinding.run_id == run_id).group_by(SecurityFinding.finding_class)).all())
        sec_ver = dict(s.execute(select(SecurityFinding.verification_status, func.count(SecurityFinding.id)).where(SecurityFinding.run_id == run_id).group_by(SecurityFinding.verification_status)).all())
        sec_tuples = s.execute(select(SecurityFinding.severity, SecurityFinding.confidence, SecurityFinding.verification_status,
                                      SecurityFinding.finding_class, SecurityFinding.rule_id).where(SecurityFinding.run_id == run_id)).all()
        proj_at_risk = s.execute(select(func.count(func.distinct(SecurityFinding.project_id)))
                                 .where(SecurityFinding.run_id == run_id, SecurityFinding.severity.in_(("critical", "high")))).scalar_one()
        q_cat = dict(s.execute(select(QualityFinding.category, func.count(QualityFinding.id)).where(QualityFinding.run_id == run_id).group_by(QualityFinding.category)).all())
        q_sev = dict(s.execute(select(QualityFinding.severity, func.count(QualityFinding.id)).where(QualityFinding.run_id == run_id).group_by(QualityFinding.severity)).all())
        dup = dict(s.execute(select(DuplicateCandidate.kind, func.count(DuplicateCandidate.id)).where(DuplicateCandidate.run_id == run_id).group_by(DuplicateCandidate.kind)).all())
        uid_by_id = dict(s.execute(select(Project.id, Project.uid).where(Project.run_id == run_id)).all())
        name_by_id = dict(s.execute(select(Project.id, Project.name).where(Project.run_id == run_id)).all())
        sims = s.execute(
            select(ProjectSimilarity).where(ProjectSimilarity.run_id == run_id).order_by(ProjectSimilarity.combined.desc()).limit(25)
        ).scalars().all()
        dep_eco = dict(s.execute(select(Dependency.ecosystem, func.count(Dependency.id)).where(Dependency.run_id == run_id).group_by(Dependency.ecosystem)).all())
        unpinned = s.execute(
            select(func.count(Dependency.id)).where(Dependency.run_id == run_id, Dependency.is_direct.is_(True), Dependency.is_pinned.is_(False))
        ).scalar_one()
        top_deps = s.execute(
            select(Dependency.ecosystem, Dependency.name, func.count(func.distinct(Dependency.project_id)).label("n"))
            .where(Dependency.run_id == run_id, Dependency.is_direct.is_(True))
            .group_by(Dependency.ecosystem, Dependency.name)
            .order_by(func.count(func.distinct(Dependency.project_id)).desc())
            .limit(20)
        ).all()
        files_total = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == run_id)).scalar_one()
        return {
            "run_id": run_id,
            "status": run.status,
            "coverage": loads(run.coverage_json),
            "files_total": files_total,
            "project_kinds": kinds,
            "project_count": sum(kinds.values()),
            "languages": sorted(
                [{"language": lg, "files": int(f or 0), "lines": int(ln or 0), "code_lines": int(c or 0)} for lg, f, ln, c in langs],
                key=lambda x: (x["code_lines"] or x["lines"]),
                reverse=True,
            ),
            "security": {
                "by_severity": {sev: sec_sev.get(sev, 0) for sev in Severity.ORDER},
                "by_class": sec_class,
                "by_verification": sec_ver,
                "total": sum(sec_sev.values()),
                "note": "Absence of findings does not mean a project is secure.",
            },
            "risk": portfolio_risk(list(sec_tuples), int(proj_at_risk or 0)),
            "quality": {"by_category": q_cat, "by_severity": {sev: q_sev.get(sev, 0) for sev in Severity.ORDER}, "total": sum(q_sev.values())},
            "duplicates": dup,
            "similar_projects": [
                {
                    "a": uid_by_id.get(x.project_a_id), "a_name": name_by_id.get(x.project_a_id),
                    "b": uid_by_id.get(x.project_b_id), "b_name": name_by_id.get(x.project_b_id),
                    "combined": round(x.combined, 3), "content_jaccard": round(x.content_jaccard, 3),
                    "classification": x.classification, "confidence": x.confidence,
                }
                for x in sims
            ],
            "dependencies": {
                "by_ecosystem": dep_eco,
                "direct_unpinned": unpinned,
                "most_shared": [{"ecosystem": e, "name": n, "projects": c} for e, n, c in top_deps],
            },
        }


@router.get("/runs/{run_id}/risk-trend")
def risk_trend(request: Request, run_id: str, limit: int = 20) -> dict[str, Any]:
    """Portfolio security risk index over time: one point per completed run of the same portfolio (grouped by source
    filename), oldest-first, so you can see whether the codebase is getting riskier. Heuristic, not a prediction."""
    settings = get_settings(request)
    limit = min(max(limit, 1), 100)
    with db(settings) as s:
        run = require_run(s, run_id)
        rows = []
        if run.source_filename:
            rows = s.execute(
                select(AnalysisRun.id, AnalysisRun.created_at)
                .where(AnalysisRun.source_filename == run.source_filename, AnalysisRun.status == RunStatus.COMPLETED)
                .order_by(AnalysisRun.created_at.asc())
            ).all()
        if not any(rid == run_id for rid, _ in rows):
            rows.append((run.id, run.created_at))  # always include the current run, even if not yet marked completed
        rows = rows[-limit:]
        series = []
        for rid, created in rows:
            findings = s.execute(
                select(SecurityFinding.severity, SecurityFinding.confidence, SecurityFinding.verification_status,
                       SecurityFinding.finding_class, SecurityFinding.rule_id).where(SecurityFinding.run_id == rid)
            ).all()
            r = portfolio_risk(list(findings))
            series.append({"run_id": rid, "created_at": iso(created), "portfolio_risk_index": r["portfolio_risk_index"],
                           "band": r["band"], "total_findings": r["total_findings"], "is_current": rid == run_id})
        return {
            "run_id": run_id,
            "group_by": "source_filename" if run.source_filename else "run",
            "source_filename": run.source_filename,
            "count": len(series),
            "series": series,
            "note": "Portfolio security risk index per completed run of this portfolio (grouped by source filename). "
                    "Heuristic, not a prediction; absence of findings is not evidence of security.",
        }


# ------------------------------------------------------------------------------------ evidence
@router.get("/runs/{run_id}/evidence")
def evidence(request: Request, run_id: str, path: str, line: int | None = None, context: int = 15) -> dict[str, Any]:
    """Show a few lines of an analysed file. Only files inventoried for this run, inside its extraction
    root, are readable; secret values are redacted and lines with secret findings are masked."""
    settings = get_settings(request)
    context = min(max(0, context), MAX_CONTEXT)
    with db(settings) as s:
        run = require_run(s, run_id)
        rec = s.execute(select(FileRecord).where(FileRecord.run_id == run_id, FileRecord.rel_path == path)).scalars().first()
        if rec is None:
            raise HTTPException(status_code=404, detail="file is not part of this run's inventory")
        if rec.extraction_status not in (ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE):
            raise HTTPException(status_code=409, detail=f"file content not available ({rec.extraction_status}: {rec.extraction_reason or ''})")
        if rec.is_binary:
            raise HTTPException(status_code=415, detail="binary file; no text preview")
        secret_lines = {
            ln: uid
            for ln, uid in s.execute(
                select(SecurityFinding.line, SecurityFinding.uid).where(
                    SecurityFinding.run_id == run_id, SecurityFinding.path == path, SecurityFinding.finding_class == "secret"
                )
            ).all()
            if ln
        }
        root = Path(run.extraction_path)
        encoding = rec.encoding
    target = root / Path(*path.split("/"))
    if ".." in path.split("/") or not ensure_within(root, target) or not target.is_file():
        raise HTTPException(status_code=404, detail="file not available")
    with open(target, "rb") as fh:
        data = fh.read(MAX_EVIDENCE_BYTES + 1)
    truncated = len(data) > MAX_EVIDENCE_BYTES
    enc = encoding if encoding and encoding not in ("ascii", "empty") else "utf-8"
    try:
        text = data[:MAX_EVIDENCE_BYTES].decode(enc, errors="replace")
    except LookupError:
        text = data[:MAX_EVIDENCE_BYTES].decode("utf-8", errors="replace")
    lines = text.splitlines()
    if line and line > 0:
        start = max(1, line - context)
        end = min(len(lines), line + context)
    else:
        start, end = 1, min(len(lines), 2 * context + 1 if context else 60)
    out = []
    in_pem = False
    for n in range(start, end + 1):
        raw = lines[n - 1] if n - 1 < len(lines) else ""
        if "PRIVATE KEY-----" in raw and "BEGIN" in raw:
            in_pem = True
            shown = redact_line(raw)
        elif in_pem:
            if "PRIVATE KEY-----" in raw and "END" in raw:
                in_pem = False
                shown = raw
            else:
                shown = "[REDACTED key material]"
        else:
            shown = redact_line(raw[:2000])
        if n in secret_lines and shown == raw[:2000]:
            shown = f"[REDACTED: this line contains a detected secret ({secret_lines[n] or 'finding'})]"
        out.append({"n": n, "text": shown, "highlight": bool(line and n == line), "masked": shown != raw})
    return {"run_id": run_id, "path": path, "line": line, "start": start, "end": end, "total_lines": len(lines),
            "truncated": truncated, "lines": out}


# ---------------------------------------------------------------------------------------- D365
@router.get("/runs/{run_id}/d365")
def d365(request: Request, run_id: str) -> dict[str, Any]:
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.d365.report import build_d365_section
        except ImportError:
            return {"available": False, "reason": "the D365 F&O module is not installed"}
        try:
            section = build_d365_section(s, run_id)
        except Exception as exc:  # noqa: BLE001 - a D365 module error must not break the dashboard
            return {"available": False, "reason": f"D365 summary could not be built: {type(exc).__name__}: {exc}"}
        if not section:
            return {"available": False, "reason": "no Dynamics 365 Finance & Operations content was found in this run"}
        return {"available": True, "section": section}


@router.get("/runs/{run_id}/d365/graph")
def d365_graph(request: Request, run_id: str) -> dict[str, Any]:
    """Package dependency / impact / risk graph for the interactive D365 map (static, metadata-only)."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.d365.graph import build_d365_graph
        except ImportError:
            return {"available": False, "reason": "the D365 F&O module is not installed"}
        try:
            graph = build_d365_graph(s, run_id)
        except Exception as exc:  # noqa: BLE001 - a D365 module error must not break the dashboard
            return {"available": False, "reason": f"D365 graph could not be built: {type(exc).__name__}: {exc}"}
        if not graph:
            return {"available": False, "reason": "no Dynamics 365 Finance & Operations content was found in this run"}
        return {"available": True, "graph": graph}


@router.get("/runs/{run_id}/d365/process-risk")
def d365_process_risk(request: Request, run_id: str) -> dict[str, Any]:
    """CIA static D365 findings projected onto the ERP business processes (static, metadata-only)."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.d365.graph import build_process_risk
        except ImportError:
            return {"available": False, "reason": "the D365 F&O module is not installed"}
        try:
            data = build_process_risk(s, run_id)
        except Exception as exc:  # noqa: BLE001 - a D365 module error must not break the dashboard
            return {"available": False, "reason": f"process risk could not be built: {type(exc).__name__}: {exc}"}
        if not data:
            return {"available": False, "reason": "no Dynamics 365 Finance & Operations content was found in this run"}
        if not data["processes"]:
            return {"available": False, "reason": "no business processes were mapped to components in this run"}
        return {"available": True, "process_risk": data}


@router.get("/runs/{run_id}/d365/graph/elements")
def d365_element_graph(request: Request, run_id: str, package: str) -> dict[str, Any]:
    """Element-level drill-down for one D365 package (static, metadata-only)."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.d365.graph import build_element_graph
        except ImportError:
            return {"available": False, "reason": "the D365 F&O module is not installed"}
        try:
            graph = build_element_graph(s, run_id, package)
        except Exception as exc:  # noqa: BLE001 - a D365 module error must not break the dashboard
            return {"available": False, "reason": f"element graph could not be built: {type(exc).__name__}: {exc}"}
        if not graph:
            return {"available": False, "reason": "no Dynamics 365 Finance & Operations content was found in this run"}
        if not graph["nodes"]:
            return {"available": False, "reason": f"no elements were found in package '{package}'"}
        return {"available": True, "graph": graph}


@router.get("/runs/{run_id}/d365/hotspots")
def d365_hotspots(request: Request, run_id: str) -> dict[str, Any]:
    """Dependency hubs: archive elements ranked by fan-in (widest change blast radius)."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.d365.graph import build_dependency_hotspots
        except ImportError:
            return {"available": False, "reason": "the D365 F&O module is not installed"}
        try:
            data = build_dependency_hotspots(s, run_id)
        except Exception as exc:  # noqa: BLE001 - a D365 module error must not break the dashboard
            return {"available": False, "reason": f"hotspots could not be built: {type(exc).__name__}: {exc}"}
        if not data:
            return {"available": False, "reason": "no Dynamics 365 Finance & Operations content was found in this run"}
        if not data["hotspots"]:
            return {"available": False, "reason": "no references between elements were recorded in this run"}
        return {"available": True, "hotspots": data}


@router.get("/runs/{run_id}/d365/blast-radius")
def d365_blast_radius(request: Request, run_id: str, element: str, package: str | None = None) -> dict[str, Any]:
    """Whole-run cross-package impact set for one element (static, metadata-only)."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.d365.graph import build_blast_radius
        except ImportError:
            return {"available": False, "reason": "the D365 F&O module is not installed"}
        try:
            data = build_blast_radius(s, run_id, element, package)
        except Exception as exc:  # noqa: BLE001 - a D365 module error must not break the dashboard
            return {"available": False, "reason": f"blast radius could not be built: {type(exc).__name__}: {exc}"}
        if not data:
            return {"available": False, "reason": "no Dynamics 365 Finance & Operations content was found in this run"}
        if not data["known"] and not data["target"]["total_dependents"]:
            return {"available": False, "reason": f"element '{element}' was not found in this run's D365 metadata"}
        return {"available": True, "blast": data}


@router.get("/runs/{run_id}/code/graph")
def code_graph(request: Request, run_id: str, project_id: int | None = None) -> dict[str, Any]:
    """Language-agnostic file-level import dependency / impact / risk graph (static, metadata-only).

    Works for any analysed language (Python, Java, JS/TS, C#, C/C++, PHP, ...): nodes are source
    files, edges are imports CIA resolved to another file in the run, risk is static findings per file.
    """
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.architecture.graph import build_code_graph
        except ImportError:
            return {"available": False, "reason": "the code dependency-map module is not installed"}
        try:
            graph = build_code_graph(s, run_id, project_id)
        except Exception as exc:  # noqa: BLE001 - a graph error must not break the dashboard
            return {"available": False, "reason": f"code graph could not be built: {type(exc).__name__}: {exc}"}
        if not graph:
            return {"available": False, "reason": "no analysable source files were found in this run"}
        if not graph["nodes"]:
            return {"available": False,
                    "reason": "CIA resolved no import dependencies between files in this run "
                              "(the languages present may not have import resolution, or the files have no intra-project imports)"}
        return {"available": True, "graph": graph}


@router.get("/runs/{run_id}/code/hotspots")
def code_hotspots(request: Request, run_id: str, project_id: int | None = None) -> dict[str, Any]:
    """Dependency hubs: source files ranked by fan-in (widest change blast radius). Static, metadata-only."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.architecture.graph import build_code_hotspots
        except ImportError:
            return {"available": False, "reason": "the code dependency-map module is not installed"}
        try:
            data = build_code_hotspots(s, run_id, project_id)
        except Exception as exc:  # noqa: BLE001 - a graph error must not break the dashboard
            return {"available": False, "reason": f"code hotspots could not be built: {type(exc).__name__}: {exc}"}
        if not data:
            return {"available": False, "reason": "no analysable source files were found in this run"}
        if not data["hotspots"]:
            return {"available": False, "reason": "CIA resolved no import dependencies between files in this run"}
        return {"available": True, "hotspots": data}


@router.get("/runs/{run_id}/code/blast-radius")
def code_blast_radius(request: Request, run_id: str, file: str, project_id: int | None = None) -> dict[str, Any]:
    """Whole-run cross-file impact set for one source file (reverse import reachability). Static, metadata-only."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.architecture.graph import build_code_blast_radius
        except ImportError:
            return {"available": False, "reason": "the code dependency-map module is not installed"}
        try:
            data = build_code_blast_radius(s, run_id, file, project_id)
        except Exception as exc:  # noqa: BLE001 - a graph error must not break the dashboard
            return {"available": False, "reason": f"code blast radius could not be built: {type(exc).__name__}: {exc}"}
        if not data:
            return {"available": False, "reason": "no analysable source files were found in this run"}
        if not data["known"]:
            return {"available": False, "reason": f"no file matching '{file}' was found in this run"}
        return {"available": True, "blast": data}


@router.get("/runs/{run_id}/code/file-symbols")
def code_file_symbols(request: Request, run_id: str, file_id: int) -> dict[str, Any]:
    """Symbol-level drill-down for one file: its classes/functions/methods, metrics and in-range findings."""
    settings = get_settings(request)
    with db(settings) as s:
        require_run(s, run_id)
        try:
            from cia.architecture.graph import build_file_symbols
        except ImportError:
            return {"available": False, "reason": "the code dependency-map module is not installed"}
        try:
            data = build_file_symbols(s, run_id, file_id)
        except Exception as exc:  # noqa: BLE001 - a graph error must not break the dashboard
            return {"available": False, "reason": f"file symbols could not be built: {type(exc).__name__}: {exc}"}
        if not data:
            return {"available": False, "reason": "no file with that id was found in this run"}
        if not data["symbols"]:
            return {"available": False, "reason": "CIA extracted no functions or classes from this file"}
        return {"available": True, "drill": data}
