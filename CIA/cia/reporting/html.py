"""Interactive HTML dashboard: one self-contained, offline file (no CDN, no external requests).

Data is embedded as JSON inside ``<script type="application/json">`` with ``<``, ``>`` and ``&`` escaped,
so file names or code excerpts can never close the script element. The page renders all data with
``textContent`` (never ``innerHTML``), so analysed content cannot inject markup.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from cia.core.constants import Verification
from cia.database.models import QualityFinding, SecurityFinding
from cia.reporting.common import basis_label, clean, fmt_dt, safe_evidence
from cia.reporting.context import CONF_RANK, QSEV_RANK, SEV_RANK, ReportContext, finding_dict, quality_dict

TEMPLATES = Path(__file__).parent / "templates"


def safe_json_for_html(data: Any) -> str:
    s = json.dumps(data, default=str, ensure_ascii=False, separators=(",", ":"))
    return s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _evstr(evidence: list[Any] | None) -> str:
    out = []
    for e in (evidence or [])[:4]:
        if isinstance(e, dict):
            p, ln = e.get("path"), e.get("line")
            out.append(f"{p}:{ln}" if p and ln else str(p or e.get("note") or ""))
        else:
            out.append(str(e))
    return ", ".join(x for x in out if x)


def build_dashboard_data(ctx: ReportContext, session: Session) -> dict[str, Any]:
    by_id = {p["id"]: p for p in ctx.projects}
    cap = ctx.caps.get("html_findings", 20000)
    sec_rows = session.execute(
        select(SecurityFinding).where(SecurityFinding.run_id == ctx.run_id).order_by(SEV_RANK, CONF_RANK, SecurityFinding.id).limit(cap)
    ).scalars().all()
    findings = []
    for f in sec_rows:
        d = finding_dict(f, by_id)
        d["evidence"] = safe_evidence(d.get("evidence"), 800)
        d["description"] = clean(d.get("description"), 1500)
        d["remediation"] = clean(d.get("remediation"), 1500)
        d["verification_label"] = Verification.LABELS.get(d["verification_status"], d["verification_status"])
        d.pop("fingerprint", None)
        findings.append(d)
    q_rows = session.execute(
        select(QualityFinding).where(QualityFinding.run_id == ctx.run_id).order_by(QSEV_RANK, QualityFinding.id).limit(cap)
    ).scalars().all()
    quality = [quality_dict(q, by_id) for q in q_rows]
    for q in quality:
        q.pop("fingerprint", None)
    projects = []
    for p in ctx.projects:
        diagrams = []
        for name, dgm in ((p["architecture"] or {}).get("diagrams") or {}).items():
            if isinstance(dgm, dict) and dgm.get("mermaid"):
                diagrams.append({"name": name.replace("_", " "), "mermaid": clean(dgm["mermaid"], 20000), "legend": clean(dgm.get("legend"), 1000)})
        projects.append(
            {
                "uid": p["uid"], "name": p["name"], "kind": p["kind"], "root_path": p["root_path"], "parent_uid": p["parent_uid"],
                "relationship_note": p["relationship_note"], "primary_language": p["primary_language"], "ecosystems": p["ecosystems"],
                "is_git_repo": p["is_git_repo"], "last_activity": fmt_dt(p["last_activity"]) if p["last_activity"] else None,
                "file_count": p["file_count"], "source_file_count": p["source_file_count"], "test_file_count": p["test_file_count"],
                "code_lines": p["code_lines"], "total_lines": p["total_lines"], "confidence": p["confidence"],
                "stated_description": p["stated_description"], "description_source": p["description_source"],
                "languages": p["languages"], "security_counts": p["security_counts"], "quality_total": p["quality_total"],
                "components": p["components"], "diagrams": diagrams,
            }
        )
    insights = [dict(i, basis_label=basis_label(i["basis"]), evidence_str=_evstr(i["evidence"])) for i in ctx.insights]
    for i in insights:
        i.pop("evidence", None)
        i.pop("project_id", None)
    recs = [{k: v for k, v in r.items() if k not in ("evidence", "project_id")} | {"evidence_str": _evstr(r["evidence"])} for r in ctx.recommendations]
    sec_total = ctx.security["total"]
    q_total = ctx.quality["total"]
    data = {
        "run_id": ctx.run_id,
        "identity": {k: (fmt_dt(v) if k.endswith("_at") else v) for k, v in ctx.identity.items()},
        "banner": ctx.banner,
        "complete": ctx.complete,
        "coverage": ctx.coverage,
        "projects": projects,
        "languages": ctx.languages,
        "security": {k: v for k, v in ctx.security.items() if k not in ("top",)},
        "findings": findings,
        "findings_note": f"Showing {len(findings)} of {sec_total} findings (dashboard cap); all findings are in the XLSX and JSON exports." if sec_total > len(findings) else "",
        "quality": {k: v for k, v in ctx.quality.items() if k not in ("top",)},
        "quality_findings": quality,
        "quality_note": f"Showing {len(quality)} of {q_total} quality findings." if q_total > len(quality) else "",
        "dependencies": ctx.dependencies,
        "duplicates": ctx.duplicates,
        "insights": insights,
        "recommendations": recs,
        "exclusions": ctx.exclusions,
        "events": [{k: (fmt_dt(v) if k == "at" else v) for k, v in e.items()} for e in ctx.events["recent"]],
        "d365": ctx.d365,
        "android": ctx.android,
        "limitations": ctx.limitations,
        "notes": ctx.notes,
        "tool_versions": ctx.tool_versions,
        "config": ctx.config,
    }
    return data


def write_dashboard_html(ctx: ReportContext, session: Session, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html", "j2"]))
    tpl = env.get_template("dashboard.html.j2")
    data = build_dashboard_data(ctx, session)
    html = tpl.render(
        run_id=ctx.run_id,
        archive_filename=ctx.identity.get("archive_filename") or "-",
        archive_sha256=ctx.identity.get("archive_sha256") or "-",
        generated_at=fmt_dt(ctx.generated_at),
        banner=ctx.banner,
        complete=ctx.complete,
        data_json=safe_json_for_html(data),
    )
    path.write_text(html, encoding="utf-8")
    return path
