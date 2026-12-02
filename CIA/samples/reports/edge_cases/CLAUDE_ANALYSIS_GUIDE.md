# CLAUDE_ANALYSIS_GUIDE - evidence-based review of run RUN-20261202-180140-c8acb2

This folder was produced by the Codebase Intelligence Auditor (CIA). It lets you (or Claude Code) review
the analysed portfolio **without CIA sending anything to an AI service**. A Claude Code subscription does
not give the CIA application API access; with Claude Code you work interactively on these local files.

- Archive: `sample_edge_cases.zip` (SHA-256 `35d073b2c9e0292cec1b8ad90af994ef9916f42d9a4d891d42470dc1c10eac08`)
- Extracted sources: `/tmp/claude-0/-home-user-Education-/49f48f90-ec96-5e54-993d-62ac5c915e4a/scratchpad/samplehome/data/workspaces/RUN-20261202-180140-c8acb2/extracted`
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
   > the files under /tmp/claude-0/-home-user-Education-/49f48f90-ec96-5e54-993d-62ac5c915e4a/scratchpad/samplehome/data/workspaces/RUN-20261202-180140-c8acb2/extracted. Cite path:line for every claim, separate Observations from Hypotheses,
   > and write the result to reviews/P0001.md.
3. For cross-project questions use the CIA reports (`reports/RUN-20261202-180140-c8acb2/`): the XLSX "Similar Projects",
   "Duplicate Files" and "Dependencies" sheets, and the JSON export.
4. Keep AI conclusions separate from CIA's deterministic results: store them as review notes, and if you
   want them in CIA's reports, use `cia ai run` (explicit, confirmed transmission) which records them as
   **AI interpretation** with an audit trail.

## Projects in this run

| UID | Name | Excerpts | Characters | Packet |
|---|---|---|---|---|
| - | (no projects) | | | |

## Optional: CIA's own AI integration

Disabled by default. To enable it (sends ONE project's packet per confirmed command):

```powershell
pip install -r requirements-ai.txt
$env:ANTHROPIC_API_KEY = "<your key>"      # or: ant auth login
# config/cia.yaml:  ai: {enabled: true, provider: anthropic}
cia ai run RUN-20261202-180140-c8acb2 --project P0001                 # shows exactly what would be sent; sends nothing
cia ai run RUN-20261202-180140-c8acb2 --project P0001 --confirm-send  # sends it; recorded in ai_audit.jsonl
```
