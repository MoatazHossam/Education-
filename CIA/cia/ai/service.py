"""Explicit, confirmed, audited transmission of ONE project's packet to an AI provider."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select

from cia.ai.packets import ai_dir, build_project_packet, packet_markdown
from cia.ai.providers import get_provider
from cia.core.config import CIASettings
from cia.core.constants import Basis
from cia.core.errors import CIAError
from cia.core.masking import redact_text
from cia.core.timeutil import utcnow
from cia.database.models import AIAnalysis, AnalysisRun, Insight, Project
from cia.database.session import session_scope

SYSTEM_PROMPT = """You are reviewing static-analysis evidence about one software project, produced by a local auditing tool.
Rules:
- Use only the evidence in the packet. Never invent files, APIs, database tables, integrations or business functions.
- Cite path:line for every finding.
- Label every statement as "Observation:" (directly supported by the evidence) or "Hypothesis:" (inferred).
- If the evidence is insufficient to answer a question, say "insufficient evidence" and name what is missing.
- Masked values like [REDACTED ...] are secrets; never speculate about their content.
Answer the packet's questions, then give a short list of risks and recommended next steps, each with evidence."""


def _load(settings: CIASettings, run_id: str, project_uid: str) -> tuple[dict[str, Any], str]:
    with session_scope(settings.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        if run is None:
            raise CIAError(f"unknown run {run_id}")
        p = s.execute(select(Project).where(Project.run_id == run_id, Project.uid == project_uid)).scalar_one_or_none()
        if p is None:
            raise CIAError(f"unknown project {project_uid} in run {run_id}")
        pk = build_project_packet(s, settings, run, p)
    md = packet_markdown(pk)
    # Defence in depth: a second redaction pass over the complete text that would be sent.
    md, _ = redact_text(md)
    if len(md) > settings.ai.max_packet_chars:
        md = md[: settings.ai.max_packet_chars] + "\n\n[packet truncated at ai.max_packet_chars]\n"
    return pk, md


def disclose(settings: CIASettings, run_id: str, project_uid: str) -> dict[str, Any]:
    """Exactly what would be transmitted, before anything is sent."""
    pk, md = _load(settings, run_id, project_uid)
    provider = get_provider(settings)
    ok, why = provider.availability()
    lines = [
        f"AI DISCLOSURE for {project_uid} ({pk['project']['name']}) in run {run_id}",
        f"Provider: {provider.name} -> {provider.destination()}  [{'available' if ok else 'NOT available: ' + why}]",
        f"Model: {settings.ai.model if provider.name != 'none' else '-'}",
        f"Total characters that would be sent: {len(md)} (~{len(md) // 4} tokens)",
        "Content: project metadata, CIA insights, dependency names, masked findings, and these redacted source excerpts:",
    ]
    for e in pk["excerpts"]:
        lines.append(f"  - {e['path']} lines {e['start_line']}-{e['end_line']} ({e['chars']} chars, {e['redacted_lines']} lines redacted)")
    for x in pk["excluded_from_packet"]:
        lines.append(f"  - NOT SENT: {x['path']} ({x['reason']})")
    lines.append("Secrets: raw secret values are never included; files with secret findings are excluded.")
    return {"text": "\n".join(lines), "available": ok, "reason": why, "chars": len(md), "excerpts": pk["excerpts"], "excluded": pk["excluded_from_packet"]}


def send_project(settings: CIASettings, run_id: str, project_uid: str, user_confirmed: bool) -> dict[str, Any]:
    if not settings.ai.enabled:
        raise CIAError("AI layer is disabled (ai.enabled: false). Nothing was sent.")
    if settings.ai.require_confirmation and not user_confirmed:
        raise CIAError("explicit confirmation required (--confirm-send). Nothing was sent.")
    provider = get_provider(settings)
    ok, why = provider.availability()
    if not ok:
        raise CIAError(f"AI provider not available: {why}. Nothing was sent.")
    pk, md = _load(settings, run_id, project_uid)
    req_hash = hashlib.sha256((SYSTEM_PROMPT + md).encode("utf-8")).hexdigest()
    files_sent = [{"path": e["path"], "lines": [e["start_line"], e["end_line"]], "chars": e["chars"]} for e in pk["excerpts"]]
    with session_scope(settings.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        proj = s.execute(select(Project).where(Project.run_id == run_id, Project.uid == project_uid)).scalar_one()
        rec = AIAnalysis(
            run_id=run_id, project_id=proj.id, provider=provider.name, model=settings.ai.model, status="sent",
            files_sent_json=json.dumps(files_sent), chars_sent=len(md), estimated_tokens=len(md) // 4,
            redactions=sum(e["redacted_lines"] for e in pk["excerpts"]), user_confirmed=user_confirmed, request_sha256=req_hash,
        )
        s.add(rec)
        s.flush()
        rec_id = rec.id
        out_dir = ai_dir(run)
    _audit(settings, out_dir, {"event": "sent", "run_id": run_id, "project": project_uid, "provider": provider.name, "model": settings.ai.model,
                                "destination": provider.destination(), "chars": len(md), "request_sha256": req_hash, "files": files_sent,
                                "at": utcnow().isoformat()})
    result = provider.analyze(SYSTEM_PROMPT, md)
    resp_path = out_dir / "responses" / f"{project_uid}-{rec_id}.md"
    resp_path.parent.mkdir(parents=True, exist_ok=True)
    with session_scope(settings.database_path) as s:
        rec = s.get(AIAnalysis, rec_id)
        rec.completed_at = utcnow()
        if result.ok:
            header = (f"<!-- AI interpretation by {result.model} for {project_uid}; run {run_id}; request {req_hash[:16]}. "
                      "Not verified by CIA: treat every statement as an AI interpretation until confirmed. -->\n\n")
            resp_path.write_text(header + result.text, encoding="utf-8")
            rec.status = "completed"
            rec.response_path = str(resp_path)
            rec.response_text = result.text[:200000]
            rec.model = result.model or rec.model
            s.add(Insight(run_id=run_id, project_id=rec.project_id, category="ai_review",
                          statement=(result.text[:1500] + ("..." if len(result.text) > 1500 else "")),
                          basis=Basis.AI, confidence="low", evidence_json=json.dumps([{"path": str(resp_path), "note": "full AI response"}]),
                          source="ai:" + provider.name))
        else:
            rec.status = "refused" if result.refused else "failed"
            rec.error = result.error
    _audit(settings, out_dir, {"event": "completed" if result.ok else "failed", "run_id": run_id, "project": project_uid, "request_sha256": req_hash,
                                "model": result.model, "stop_reason": result.stop_reason, "usage": result.usage, "error": result.error,
                                "fallback_used": result.fallback_used, "at": utcnow().isoformat()})
    return {"ok": result.ok, "status": "completed" if result.ok else ("refused" if result.refused else "failed"), "error": result.error,
            "response_path": str(resp_path) if result.ok else None, "model": result.model, "usage": result.usage}


def _audit(settings: CIASettings, out_dir: Path, entry: dict[str, Any]) -> None:
    line = json.dumps(entry, default=str) + "\n"
    for p in (out_dir / "ai_audit.jsonl", settings.logs_dir / "ai_audit.jsonl"):
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(line)
