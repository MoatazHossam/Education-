# CIA documentation diagrams

Visio documentation of CIA's data model and flows, generated from the real code
(`cia/database/models*.py`, `cia/core/constants.py`, `cia/reporting/`).

## Files

| File | What it is |
|---|---|
| `CIA_Documentation.vsdx` | Microsoft Visio drawing, **5 pages** (editable) |
| `CIA_Documentation_preview.pdf` | the same 5 pages as a PDF (quick preview, no Visio needed) |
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

## Opening the .vsdx

Open `CIA_Documentation.vsdx` in Microsoft Visio (2013 or later). It was generated programmatically
and validated as a well-formed Visio package, but it was not opened in Visio during generation, so a
shape may need a small nudge; the `.pdf`/`.svg` previews always render the intended layout.

## Regenerating

The diagrams are generated from the code so they can be kept in sync:

```bash
python scripts/make_diagrams.py --out docs/diagrams
```

Edit the content (tables, phases, flows) in `scripts/make_diagrams.py` and re-run. The `.svg` files are
written directly; to refresh the `.pdf`, convert the SVGs (e.g. with LibreOffice) and merge them.
