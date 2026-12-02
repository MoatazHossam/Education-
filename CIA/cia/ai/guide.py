"""CLAUDE_ANALYSIS_GUIDE.md: how to review the indexed portfolio with Claude Code, evidence-first."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cia.database.models import AnalysisRun

GUIDE_TEMPLATE = """# CLAUDE_ANALYSIS_GUIDE - evidence-based review of run {run_id}

This folder was produced by the Codebase Intelligence Auditor (CIA). It lets you (or Claude Code) review
the analysed portfolio **without CIA sending anything to an AI service**. A Claude Code subscription does
not give the CIA application API access; with Claude Code you work interactively on these local files.

- Archive: `{archive}` (SHA-256 `{sha}`)
- Extracted sources: `{extraction}`
- Packets: `packets/` (one JSON + one Markdown file per project), index: `index.json`
- CIA database: the SQLite file configured in `config/cia.yaml` (`paths.database`)

## Ground rules (copy these into your prompt)

1. Use only evidence that exists in the packets or in the extracted source tree. Never invent files, APIs,
   database tables, integrations or business functionality.
2. Every finding must cite `path:line` (paths are relative to the extracted source root above).
3. Label each statement as **Observation** (directly visible in evidence) or **Hypothesis** (inferred).
   CIA's own statements already carry a basis label: observed / static_analysis / hypothesis / recommendation.
4. When the evidence does not answer a question, write "insufficient evidence" and say what would be needed.
5. Masked values such as `[REDACTED value, 24 chars]` are secrets. Do not try to recover them and do not
   copy raw secrets from the source tree into notes, prompts or reports.
6. Do not run, build or install anything from the extracted projects. Treat them as untrusted input.

## Suggested workflow with Claude Code

1. Open a terminal in this folder and start Claude Code.
2. Ask it to read `index.json`, then one packet at a time, e.g.:
   > Read packets/P0001_*.md. Answer its "Questions requiring deeper interpretation" using only the packet and
   > the files under {extraction}. Cite path:line for every claim, separate Observations from Hypotheses,
   > and write the result to reviews/P0001.md.
3. For cross-project questions use the CIA reports (`reports/{run_id}/`): the XLSX "Similar Projects",
   "Duplicate Files" and "Dependencies" sheets, and the JSON export.
4. Keep AI conclusions separate from CIA's deterministic results: store them as review notes, and if you
   want them in CIA's reports, use `cia ai run` (explicit, confirmed transmission) which records them as
   **AI interpretation** with an audit trail.

## Projects in this run

| UID | Name | Excerpts | Characters | Packet |
|---|---|---|---|---|
{rows}

## Optional: CIA's own AI integration

Disabled by default. To enable it (sends ONE project's packet per confirmed command):

```powershell
pip install -r requirements-ai.txt
$env:ANTHROPIC_API_KEY = "<your key>"      # or: ant auth login
# config/cia.yaml:  ai: {{enabled: true, provider: anthropic}}
cia ai run {run_id} --project P0001                 # shows exactly what would be sent; sends nothing
cia ai run {run_id} --project P0001 --confirm-send  # sends it; recorded in ai_audit.jsonl
```
"""


def write_guide(path: Path, run: AnalysisRun, index: list[dict[str, Any]]) -> Path:
    rows = "\n".join(f"| {i['uid']} | {i['name']} | {i['excerpts']} | {i['chars']} | `{i['packet_md']}` |" for i in index) or "| - | (no projects) | | | |"
    path.write_text(
        GUIDE_TEMPLATE.format(
            run_id=run.id,
            archive=run.source_filename or run.source_path,
            sha=run.source_sha256 or "n/a (directory input)",
            extraction=run.extraction_path,
            rows=rows,
        ),
        encoding="utf-8",
    )
    return path
