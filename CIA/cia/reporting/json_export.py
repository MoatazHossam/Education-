"""Machine-readable JSON export (streamed: large lists are written item by item, never held in memory)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, TextIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from cia.core.ids import file_uid
from cia.database.models import Component, Dependency, DuplicateCandidate, FileRecord, ProjectSimilarity, QualityFinding, SecurityFinding
from cia.reporting.common import safe_evidence
from cia.reporting.context import ReportContext, dependency_dict, iter_files, iter_model, j

SCHEMA = "cia-export/1"


def _dump(v: Any) -> str:
    return json.dumps(v, default=str, ensure_ascii=False)


class _Writer:
    def __init__(self, fh: TextIO) -> None:
        self.fh = fh
        self.first = True

    def key(self, name: str, value: Any) -> None:
        self.fh.write(("\n" if self.first else ",\n") + _dump(name) + ": " + _dump(value))
        self.first = False

    def stream(self, name: str, items: Iterable[Any]) -> int:
        self.fh.write(("\n" if self.first else ",\n") + _dump(name) + ": [")
        self.first = False
        n = 0
        for it in items:
            self.fh.write(("\n  " if n == 0 else ",\n  ") + _dump(it))
            n += 1
        self.fh.write("\n]" if n else "]")
        return n


def write_json_export(ctx: ReportContext, session: Session, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    run_id = ctx.run_id
    puid = {p["id"]: p["uid"] for p in ctx.projects}
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{")
        w = _Writer(fh)
        w.key("schema", SCHEMA)
        w.key("analysis_id", run_id)
        w.key("generated_at", ctx.generated_at)
        w.key("coverage_status", {"complete": ctx.complete, "banner": ctx.banner})
        w.key("identity", ctx.identity)
        w.key("archive", ctx.archive)
        w.key("configuration", ctx.config)
        w.key("tool_versions", ctx.tool_versions)
        w.key("tool_runs", ctx.tool_runs)
        w.key("coverage", ctx.coverage)
        w.key("limitations", ctx.limitations)
        w.key("report_notes", ctx.notes)
        projects = []
        for p in ctx.projects:
            d = {k: v for k, v in p.items() if k != "id"}
            projects.append(d)
        w.key("projects", projects)
        w.key("languages", ctx.languages)
        w.key("security_summary", {k: v for k, v in ctx.security.items() if k != "top"})
        w.stream("security_findings", (
            {
                "uid": f.uid or f"SEC-{f.id:06d}", "project_uid": puid.get(f.project_id, ""), "path": f.path, "line": f.line,
                "evidence_ref": f"{f.path}:{f.line}" if f.path and f.line else f.path, "rule_id": f.rule_id, "category": f.category,
                "finding_class": f.finding_class, "severity": f.severity, "confidence": f.confidence,
                "verification_status": f.verification_status, "title": f.title, "description": f.description,
                "evidence_masked": safe_evidence(f.evidence, 2000), "remediation": f.remediation, "scanner": f.scanner, "cwe": f.cwe,
                "fingerprint": f.fingerprint, "secret_fingerprint": f.secret_fingerprint,
            }
            for f in iter_model(session, SecurityFinding, run_id)
        ))
        w.key("quality_summary", {k: v for k, v in ctx.quality.items() if k != "top"})
        w.stream("quality_findings", (
            {
                "uid": q.uid or f"QLT-{q.id:06d}", "project_uid": puid.get(q.project_id, ""), "path": q.path, "line": q.line,
                "rule_id": q.rule_id, "category": q.category, "severity": q.severity, "message": q.message, "symbol": q.symbol,
                "metric_name": q.metric_name, "metric_value": q.metric_value, "threshold": q.threshold, "basis": q.basis, "tool": q.tool,
                "fingerprint": q.fingerprint,
            }
            for q in iter_model(session, QualityFinding, run_id)
        ))
        w.key("dependency_summary", ctx.dependencies)
        w.stream("dependencies", (dependency_dict(d, puid.get(d.project_id, "")) for d in iter_model(session, Dependency, run_id)))
        paths: dict[int, str] = {}

        def comp_rows():
            for c in iter_model(session, Component, run_id):
                p = None
                if c.file_id:
                    p = paths.get(c.file_id)
                    if p is None:
                        p = session.execute(select(FileRecord.rel_path).where(FileRecord.id == c.file_id)).scalar_one_or_none()
                        if len(paths) < 200_000:
                            paths[c.file_id] = p
                yield {"project_uid": puid.get(c.project_id, ""), "kind": c.kind, "name": c.name, "detail": c.detail, "path": p, "line": c.line,
                       "language": c.language, "method": c.method, "confidence": c.confidence}

        w.stream("architecture_components", comp_rows())
        w.key("duplicate_summary", {k: v for k, v in ctx.duplicates.items() if k in ("exact_groups", "wasted_bytes", "similar_projects_total", "candidate_counts")})
        w.key("duplicate_file_groups", ctx.duplicates["exact"])
        w.stream("project_similarity", (
            {
                "project_a": puid.get(s.project_a_id, s.project_a_id), "project_b": puid.get(s.project_b_id, s.project_b_id),
                "content_jaccard": s.content_jaccard, "containment_a_in_b": s.containment_a_in_b, "containment_b_in_a": s.containment_b_in_a,
                "structure_jaccard": s.structure_jaccard, "dependency_jaccard": s.dependency_jaccard, "similar_file_ratio": s.similar_file_ratio,
                "name_similarity": s.name_similarity, "combined": s.combined, "classification": s.classification, "confidence": s.confidence,
                "evidence": j(s.evidence_json, {}),
            }
            for s in iter_model(session, ProjectSimilarity, run_id)
        ))
        w.stream("duplicate_candidates", (
            {
                "kind": c.kind, "left": c.left_ref, "right": c.right_ref, "left_project": puid.get(c.left_project_id, ""),
                "right_project": puid.get(c.right_project_id, ""), "members": c.member_count, "size_bytes": c.size_bytes,
                "similarity": c.similarity, "method": c.method, "classification": c.classification, "confidence": c.confidence,
                "evidence": j(c.evidence_json, {}),
            }
            for c in iter_model(session, DuplicateCandidate, run_id)
        ))
        w.key("insights", [{k: v for k, v in i.items() if k != "project_id"} for i in ctx.insights])
        w.key("recommendations", [{k: v for k, v in r.items() if k != "project_id"} for r in ctx.recommendations])
        w.key("ai_analyses", ctx.ai)
        w.key("d365", ctx.d365)
        w.key("android", ctx.android)
        w.key("exclusion_summary", ctx.exclusions)
        w.key("events", ctx.events)
        w.stream("files", (
            {
                "file_id": file_uid(f.id), "project_uid": puid.get(f.project_id, "") if f.project_id else None, "rel_path": f.rel_path,
                "archive_path": f.archive_path, "filename": f.filename, "extension": f.extension, "file_type": f.file_type,
                "language": f.language, "size_bytes": f.size_bytes, "compressed_size": f.compressed_size, "sha256": f.sha256,
                "mtime": f.mtime, "git_status": f.git_status, "is_binary": f.is_binary, "encoding": f.encoding, "line_count": f.line_count,
                "code_lines": f.code_lines, "comment_lines": f.comment_lines, "blank_lines": f.blank_lines, "is_generated": f.is_generated,
                "is_vendor": f.is_vendor, "is_test": f.is_test, "nested_depth": f.nested_depth, "extraction_status": f.extraction_status,
                "extraction_reason": f.extraction_reason, "inventory_status": f.inventory_status, "analysis_eligibility": f.analysis_eligibility,
                "analysis_status": f.analysis_status, "exclusion_reason": f.exclusion_reason, "analysis_method": f.analysis_method,
                "analyzer": f.analyzer, "error": f.error,
            }
            for f in iter_files(session, run_id)
        ))
        fh.write("\n}\n")
    return path
