"""Pipeline phase: AI analysis packets.

Always deterministic and local: builds per-project packets and CLAUDE_ANALYSIS_GUIDE.md. This phase NEVER
transmits anything, even when the AI layer is enabled - transmission happens only through an explicit,
confirmed user action (``cia ai run ... --confirm-send`` or the dashboard's confirmation dialog).
"""

from __future__ import annotations

from sqlalchemy import delete

from cia.ai.packets import build_all_packets
from cia.ai.providers import get_provider
from cia.database.models import AIAnalysis
from cia.services.context import PipelineContext


def run_ai_analysis(ctx: PipelineContext) -> None:
    ctx.progress(message="building local AI analysis packets", force=True)
    out = build_all_packets(ctx.settings, ctx.run_id)
    provider = get_provider(ctx.settings)
    ok, why = provider.availability()
    with ctx.session() as s:
        s.execute(delete(AIAnalysis).where(AIAnalysis.run_id == ctx.run_id, AIAnalysis.status == "packet_ready"))
        s.add(AIAnalysis(run_id=ctx.run_id, project_id=None, provider=provider.name, model=ctx.settings.ai.model if ok else None,
                         status="packet_ready", packet_path=str(out), chars_sent=0, user_confirmed=False))
    msg = (f"packets written to {out}; nothing was sent. "
           + ("AI provider configured - send a project only with explicit confirmation." if ok else f"External AI disabled: {why}"))
    ctx.event("info", msg, code="ai_packets")
    ctx.progress(message=msg, force=True)
