# CLAUDE_ANALYSIS_GUIDE - evidence-based review of run RUN-20261202-180127-74064d

This folder was produced by the Codebase Intelligence Auditor (CIA). It lets you (or Claude Code) review
the analysed portfolio **without CIA sending anything to an AI service**. A Claude Code subscription does
not give the CIA application API access; with Claude Code you work interactively on these local files.

- Archive: `sample_portfolio.zip` (SHA-256 `d84b78e436e043fdc393b18479866afcc75108cdb099a8c85d0046d3f8d9599c`)
- Extracted sources: `/tmp/claude-0/-home-user-Education-/49f48f90-ec96-5e54-993d-62ac5c915e4a/scratchpad/samplehome/data/workspaces/RUN-20261202-180127-74064d/extracted`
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
   > the files under /tmp/claude-0/-home-user-Education-/49f48f90-ec96-5e54-993d-62ac5c915e4a/scratchpad/samplehome/data/workspaces/RUN-20261202-180127-74064d/extracted. Cite path:line for every claim, separate Observations from Hypotheses,
   > and write the result to reviews/P0001.md.
3. For cross-project questions use the CIA reports (`reports/RUN-20261202-180127-74064d/`): the XLSX "Similar Projects",
   "Duplicate Files" and "Dependencies" sheets, and the JSON export.
4. Keep AI conclusions separate from CIA's deterministic results: store them as review notes, and if you
   want them in CIA's reports, use `cia ai run` (explicit, confirmed transmission) which records them as
   **AI interpretation** with an audit trail.

## Projects in this run

| UID | Name | Excerpts | Characters | Packet |
|---|---|---|---|---|
| P0001 | admin-dashboard | 1 | 307 | `packets/P0001_admin-dashboard.md` |
| P0002 | Billing | 0 | 0 | `packets/P0002_Billing.md` |
| P0003 | inventory-api | 3 | 895 | `packets/P0003_inventory-api.md` |
| P0004 | inventory-api-v2 | 3 | 841 | `packets/P0004_inventory-api-v2.md` |
| P0005 | legacy-crm | 2 | 810 | `packets/P0005_legacy-crm.md` |
| P0006 | misc-scripts | 0 | 0 | `packets/P0006_misc-scripts.md` |
| P0007 | ops | 1 | 88 | `packets/P0007_ops.md` |
| P0008 | example/php-shop | 0 | 0 | `packets/P0008_example_php-shop.md` |
| P0009 | web-portal | 3 | 1256 | `packets/P0009_web-portal.md` |
| P0010 | Billing.Api | 2 | 833 | `packets/P0010_Billing_Api.md` |
| P0011 | Billing.Core | 0 | 0 | `packets/P0011_Billing_Core.md` |
| P0012 | example/php-shop | 0 | 0 | `packets/P0012_example_php-shop.md` |
| P0013 | CIAXCore | 5 | 3775 | `packets/P0013_CIAXCore.md` |
| P0014 | CIAXIntegration | 0 | 0 | `packets/P0014_CIAXIntegration.md` |
| P0015 | CIAXReporting | 0 | 0 | `packets/P0015_CIAXReporting.md` |
| P0016 | CIAXCoreProject | 0 | 0 | `packets/P0016_CIAXCoreProject.md` |

## Optional: CIA's own AI integration

Disabled by default. To enable it (sends ONE project's packet per confirmed command):

```powershell
pip install -r requirements-ai.txt
$env:ANTHROPIC_API_KEY = "<your key>"      # or: ant auth login
# config/cia.yaml:  ai: {enabled: true, provider: anthropic}
cia ai run RUN-20261202-180127-74064d --project P0001                 # shows exactly what would be sent; sends nothing
cia ai run RUN-20261202-180127-74064d --project P0001 --confirm-send  # sends it; recorded in ai_audit.jsonl
```
