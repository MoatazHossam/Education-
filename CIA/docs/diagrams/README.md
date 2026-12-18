# CIA documentation diagrams

draw.io documentation of CIA's data model and flows, generated from the real code
(`cia/database/models*.py`, `cia/core/constants.py`, `cia/reporting/`).

## Files

| File | What it is |
|---|---|
| `CIA_Documentation.drawio` | draw.io / mxGraph drawing, **5 pages** (editable) |
| `CIA_Documentation_preview.pdf` | the same 5 pages as a PDF (quick preview, nothing to install) |
| `*.svg` | one preview per page (opens in any browser) |

## Pages

1. **Database ERD (core)** — the 24 core SQLite tables with their key columns. Cross-entity foreign
   keys are drawn; every run-scoped table also has `run_id → analysis_runs(id)` (noted, not drawn, to
   keep it readable). `analysis_runs` is the hub; `analysis_cache` / `content_signatures` are the
   content-addressed caches shared across runs.
2. **Dynamics 365 F&O ERD** — the D365 tables (`d365_models`, `d365_elements`, `d365_references`,
   `d365_diagnostics`, `d365_integrations`).
3. **Analysis pipeline (process flow)** — the 13 phases from `validation` to `reporting`, in order.
4. **Data-flow diagram (level 1)** — external entities, the five processing stages, the SQLite data
   store and the report outputs; shows the local-first data flows.
5. **Report generation flow** — how `generate_reports()` builds one context from the database and
   renders each output (PDF / DOCX / XLSX / HTML / JSON / SBOM / D365 / AI guide).

## Opening `CIA_Documentation.drawio`

Open it for free in **[diagrams.net](https://app.diagrams.net/)** (web), the **draw.io Desktop** app, or
the **Draw.io Integration** extension for VS Code — no account or install needed for the web version.

**To get a Microsoft Visio file:** open the `.drawio` in diagrams.net and choose
**File → Export as → VSDX**. That produces a `.vsdx` Visio opens cleanly, because the conversion is done
by draw.io's own exporter (Visio refuses hand-built `.vsdx` packages, which is why the diagrams are
shipped as `.drawio`). The `.pdf` / `.svg` previews render the intended layout with nothing to install.

## Regenerating

The diagrams are generated from the code so they can be kept in sync:

```bash
python scripts/make_diagrams.py --out docs/diagrams
```

Edit the content (tables, phases, flows) in `scripts/make_diagrams.py` and re-run. The `.drawio` and
`.svg` files are written directly; to refresh the `.pdf`, convert the SVGs (e.g. with LibreOffice) and
merge them.
