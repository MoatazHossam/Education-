"""Deterministic AI analysis packets (local files only - building a packet sends nothing anywhere).

One packet per project: overview, inventory summary, architecture evidence, dependencies, static and
security findings (masked), important source excerpts with paths and line numbers (redacted, size-capped,
never from files matching ai.never_send_patterns or containing secret findings), and questions that need
deeper interpretation. The packet lists exactly which excerpts it contains so the disclosure shown before
any transmission is precise.
"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cia.core.config import CIASettings
from cia.core.masking import redact_text
from cia.database.models import (
    AnalysisRun,
    Component,
    Dependency,
    FileRecord,
    Insight,
    Project,
    ProjectLanguage,
    QualityFinding,
    SecurityFinding,
)
from cia.database.session import session_scope
from cia.inventory.sniff import read_text

PACKET_VERSION = "1"


def _blocked(rel_path: str, patterns: list[str]) -> bool:
    name = rel_path.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatch(name, p.lower()) or fnmatch.fnmatch(rel_path.lower(), p.lower()) for p in patterns)


def _excerpt(abs_path: Path, encoding: str | None, start: int, max_lines: int, max_bytes: int) -> tuple[str, int, int, int] | None:
    try:
        text, _trunc = read_text(abs_path, encoding, max_bytes)
    except OSError:
        return None
    lines = text.splitlines()
    if not lines:
        return None
    s = max(1, start)
    e = min(len(lines), s + max_lines - 1)
    chunk = "\n".join(lines[s - 1 : e])
    red, n = redact_text(chunk)
    return red, s, e, n


def build_project_packet(session: Session, settings: CIASettings, run: AnalysisRun, p: Project) -> dict[str, Any]:
    ai = settings.ai
    extraction_root = Path(run.extraction_path)
    langs = session.execute(
        select(ProjectLanguage.language, ProjectLanguage.file_count, ProjectLanguage.code_lines)
        .where(ProjectLanguage.run_id == run.id, ProjectLanguage.project_id == p.id)
        .order_by(ProjectLanguage.code_lines.desc())
    ).all()
    status = dict(
        session.execute(
            select(FileRecord.analysis_status, func.count(FileRecord.id)).where(FileRecord.run_id == run.id, FileRecord.project_id == p.id).group_by(FileRecord.analysis_status)
        ).all()
    )
    insights = session.execute(
        select(Insight.category, Insight.statement, Insight.basis, Insight.confidence, Insight.evidence_json)
        .where(Insight.run_id == run.id, Insight.project_id == p.id)
        .limit(80)
    ).all()
    deps = session.execute(
        select(Dependency.ecosystem, Dependency.name, Dependency.version_spec, Dependency.is_dev)
        .where(Dependency.run_id == run.id, Dependency.project_id == p.id, Dependency.is_direct.is_(True))
        .limit(150)
    ).all()
    sec = session.execute(
        select(SecurityFinding.uid, SecurityFinding.severity, SecurityFinding.verification_status, SecurityFinding.title, SecurityFinding.path, SecurityFinding.line, SecurityFinding.finding_class)
        .where(SecurityFinding.run_id == run.id, SecurityFinding.project_id == p.id)
        .order_by(SecurityFinding.id)
        .limit(60)
    ).all()
    secret_paths = set(
        session.execute(
            select(SecurityFinding.path).where(SecurityFinding.run_id == run.id, SecurityFinding.project_id == p.id, SecurityFinding.finding_class == "secret")
        ).scalars()
    )
    qual = session.execute(
        select(QualityFinding.category, func.count(QualityFinding.id)).where(QualityFinding.run_id == run.id, QualityFinding.project_id == p.id).group_by(QualityFinding.category)
    ).all()
    comps = session.execute(
        select(Component.kind, Component.name, Component.line, FileRecord.rel_path, FileRecord.encoding, FileRecord.id)
        .join(FileRecord, FileRecord.id == Component.file_id)
        .where(Component.run_id == run.id, Component.project_id == p.id, Component.kind.in_(["entry_point", "endpoint", "db_table", "integration", "background_job"]))
        .order_by(Component.kind)
        .limit(400)
    ).all()
    arch = json.loads(p.architecture_json) if p.architecture_json else {}
    arch_small = {k: v for k, v in arch.items() if k not in ("diagrams", "module_edges", "modules")}
    arch_small["module_count"] = len(arch.get("modules", []))
    arch_small["top_module_edges"] = arch.get("module_edges", [])[:25]
    diagrams = {k: v.get("mermaid") for k, v in (arch.get("diagrams") or {}).items() if isinstance(v, dict) and v.get("mermaid")}

    # ---- excerpts: README head, entry points, then endpoint handlers ----
    excerpts: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    total_chars = 0
    candidates: list[tuple[str, str | None, int, str]] = []
    if p.readme_path:
        enc = session.execute(select(FileRecord.encoding).where(FileRecord.run_id == run.id, FileRecord.rel_path == p.readme_path)).scalar_one_or_none()
        candidates.append((p.readme_path, enc, 1, "README (stated purpose)"))
    for kind, name, line, rel, enc, _fid in comps:
        if kind in ("entry_point", "endpoint"):
            candidates.append((rel, enc, max(1, (line or 1) - 5), f"{kind}: {name}"))
    seen: set[tuple[str, int]] = set()
    for rel, enc, start, why in candidates:
        if len(excerpts) >= ai.max_files_per_project:
            break
        key = (rel, start // 50)
        if key in seen:
            continue
        seen.add(key)
        if _blocked(rel, ai.never_send_patterns):
            excluded.append({"path": rel, "reason": "matches ai.never_send_patterns"})
            continue
        if rel in secret_paths:
            excluded.append({"path": rel, "reason": "file contains a secret finding; never included"})
            continue
        ex = _excerpt(extraction_root / Path(*rel.split("/")), enc, start, ai.max_excerpt_lines, ai.max_file_bytes * 4)
        if ex is None:
            continue
        text, s, e, nred = ex
        if len(text) > ai.max_file_bytes:
            text = text[: ai.max_file_bytes]
        if total_chars + len(text) > ai.max_packet_chars // 2:
            excluded.append({"path": rel, "reason": "packet size limit (ai.max_packet_chars)"})
            continue
        total_chars += len(text)
        excerpts.append({"path": rel, "start_line": s, "end_line": e, "reason": why, "redacted_lines": nred, "chars": len(text), "text": text})

    questions = []
    if not p.stated_description:
        questions.append("No README/manifest description exists. Based ONLY on the excerpts and evidence, what does this project appear to do? Label it a hypothesis and cite path:line.")
    if arch.get("style_hypotheses"):
        questions.append(f"CIA hypothesised: {'; '.join(arch['style_hypotheses'])}. Do the excerpts support or contradict this? Cite evidence.")
    if any(r[6] == "vulnerability" for r in sec):
        questions.append("For each potential vulnerability listed, is user-controlled input reachable at the cited line? Answer 'insufficient evidence' when the excerpt does not show it.")
    if arch.get("endpoint_count"):
        questions.append("Which business capabilities do the HTTP endpoints implement? Group them and cite the handler paths.")
    questions.append("Which components look reusable by other projects, and which are tightly coupled? Cite evidence.")

    packet = {
        "packet_version": PACKET_VERSION,
        "run_id": run.id,
        "archive": {"filename": run.source_filename, "sha256": run.source_sha256},
        "project": {
            "uid": p.uid, "name": p.name, "root_path": p.root_path, "kind": p.kind, "confidence": p.confidence,
            "relationship_note": p.relationship_note, "primary_language": p.primary_language,
            "stated_description": p.stated_description, "description_source": p.description_source,
            "manifest_name": p.manifest_name, "manifest_version": p.manifest_version,
            "files": p.file_count, "source_files": p.source_file_count, "test_files": p.test_file_count,
            "total_lines": p.total_lines, "code_lines": p.code_lines, "git": json.loads(p.git_json) if p.git_json else None,
        },
        "inventory": {"languages": [{"language": l, "files": n, "code_lines": c} for l, n, c in langs], "analysis_status": status},
        "architecture_evidence": arch_small,
        "insights": [{"category": c, "statement": s_, "basis": b, "confidence": cf, "evidence": json.loads(e) if e else []} for c, s_, b, cf, e in insights],
        "dependencies": [{"ecosystem": e, "name": n, "version": v, "dev": d} for e, n, v, d in deps],
        "security_findings": [{"id": u, "severity": sv, "verification": vs, "title": t, "path": pa, "line": ln, "class": fc} for u, sv, vs, t, pa, ln, fc in sec],
        "quality_summary": {c: n for c, n in qual},
        "components_sample": [{"kind": k, "name": n, "path": r, "line": ln} for k, n, ln, r, _e, _f in comps[:120]],
        "diagrams_mermaid": diagrams,
        "excerpts": excerpts,
        "excluded_from_packet": excluded,
        "questions": questions,
        "rules_for_the_reader": [
            "Never fabricate files, APIs, tables or business functionality that the evidence does not show.",
            "Attach path:line references to every finding.",
            "Separate observations (directly supported by evidence) from hypotheses (inferred).",
            "Say 'insufficient evidence' when the packet does not answer a question.",
            "Values shown as [REDACTED ...] are masked secrets; do not try to reconstruct them.",
        ],
    }
    return packet


def packet_markdown(pk: dict[str, Any]) -> str:
    p = pk["project"]
    out = [
        f"# CIA analysis packet - {p['uid']} {p['name']}",
        "",
        f"Run `{pk['run_id']}` | archive `{pk['archive']['filename']}` (SHA-256 `{pk['archive']['sha256']}`)",
        "",
        "## Rules",
        *[f"- {r}" for r in pk["rules_for_the_reader"]],
        "",
        "## Project overview (observed)",
        f"- Root: `{p['root_path'] or '(archive root)'}`; kind: {p['kind']} (confidence {p['confidence']})",
        f"- Primary language: {p['primary_language']}; files {p['files']}, source files {p['source_files']}, test files {p['test_files']}, code lines {p['code_lines']}",
        f"- Stated description: {p['stated_description'] or '(none found)'}" + (f" - source: `{p['description_source']}`" if p["description_source"] else ""),
        "",
        "## Insights recorded by CIA",
    ]
    for i in pk["insights"]:
        ev = "; ".join(f"{e.get('path')}:{e.get('line', '')}" for e in i["evidence"][:4] if isinstance(e, dict) and e.get("path"))
        out.append(f"- [{i['basis']}, {i['confidence']}] ({i['category']}) {i['statement']}" + (f" Evidence: {ev}" if ev else ""))
    out += ["", "## Dependencies (direct)"] + [f"- {d['ecosystem']}: {d['name']} {d['version'] or ''}" for d in pk["dependencies"][:80]]
    out += ["", "## Security findings (masked)"] + [f"- {s['id']} [{s['severity']}/{s['verification']}] {s['title']} - `{s['path']}:{s['line']}`" for s in pk["security_findings"]]
    out += ["", "## Quality summary"] + [f"- {k}: {v}" for k, v in pk["quality_summary"].items()]
    out += ["", "## Architecture evidence", "```json", json.dumps(pk["architecture_evidence"], indent=2, default=str)[:20000], "```"]
    for name, mm in pk["diagrams_mermaid"].items():
        out += ["", f"### Diagram: {name}", "```mermaid", mm, "```"]
    out += ["", "## Source excerpts (redacted)"]
    for e in pk["excerpts"]:
        out += [f"### `{e['path']}` lines {e['start_line']}-{e['end_line']} ({e['reason']})", "```", e["text"], "```"]
    if pk["excluded_from_packet"]:
        out += ["", "## Excluded from this packet"] + [f"- `{x['path']}`: {x['reason']}" for x in pk["excluded_from_packet"]]
    out += ["", "## Questions requiring deeper interpretation"] + [f"{n}. {q}" for n, q in enumerate(pk["questions"], 1)]
    return "\n".join(out) + "\n"


def ai_dir(run: AnalysisRun) -> Path:
    d = Path(run.workspace_path) / "outputs" / "ai"
    (d / "packets").mkdir(parents=True, exist_ok=True)
    return d


def build_all_packets(settings: CIASettings, run_id: str) -> Path:
    from cia.ai.guide import write_guide

    with session_scope(settings.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        if run is None:
            raise ValueError(f"unknown run {run_id}")
        out = ai_dir(run)
        index = []
        for p in s.execute(select(Project).where(Project.run_id == run_id).order_by(Project.id)).scalars():
            pk = build_project_packet(s, settings, run, p)
            stem = f"{p.uid}_{''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in p.name)[:40]}"
            (out / "packets" / f"{stem}.json").write_text(json.dumps(pk, indent=2, default=str), encoding="utf-8")
            (out / "packets" / f"{stem}.md").write_text(packet_markdown(pk), encoding="utf-8")
            index.append({"uid": p.uid, "name": p.name, "packet_json": f"packets/{stem}.json", "packet_md": f"packets/{stem}.md",
                          "excerpts": len(pk["excerpts"]), "chars": sum(e["chars"] for e in pk["excerpts"])})
        (out / "index.json").write_text(json.dumps({"run_id": run_id, "projects": index}, indent=2), encoding="utf-8")
        write_guide(out / "CLAUDE_ANALYSIS_GUIDE.md", run, index)
    return out
