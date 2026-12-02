# Architecture

## Overview

```mermaid
flowchart LR
  user([User]) --> cli[cia CLI - Typer]
  user --> ui[Dashboard - FastAPI + Jinja2 + Bootstrap, 127.0.0.1]
  ui -->|create run, launch worker| runs[services/runs.py]
  cli --> runs
  runs -->|python -m cia worker RUN| pipe[services/pipeline.py]
  pipe --> phases[[12+1 idempotent phases]]
  phases --> db[(SQLite - WAL)]
  phases --> ws[(workspace: extracted files, tool outputs, AI packets)]
  ui --> db
  pipe --> rep[reporting: PDF DOCX XLSX HTML JSON SBOM]
```

Each analysis is a **run** (`RUN-YYYYMMDD-HHMMSS-xxxxxx`). The CLI runs a pipeline in the foreground; the dashboard starts the same pipeline in a separate, detached Python process (`python -m cia worker <RUN-ID>`) so the web server stays responsive and an analysis survives a closed browser. Progress, events and results live in SQLite; any process (dashboard, CLI) can follow, cancel or resume a run.

## Package layout

The suggested `app/` package was renamed `cia/` (an installable package named `app` collides with other projects); the sub-package split follows the specification.

| Package | Responsibility |
|---|---|
| `cia/core` | configuration (pydantic), constants/vocabulary, coverage metrics, masking, cancellation, resource monitoring, logging, ids |
| `cia/database` | SQLAlchemy 2 models (`models.py`, D365 tables in `models_d365.py`), engine/session (WAL, foreign keys, busy timeout), backup/restore/integrity |
| `cia/archive` | path-safety rules, ZIP validation (central directory only), streaming extraction with hashing, nested archives |
| `cia/inventory` | file-type catalogue, content sniffing (SHA-256, binary, encoding, lines), eligibility policy, Git metadata parser, inventory phase |
| `cia/discovery` | project markers, manifest readers, project hierarchy, file-to-project assignment, language statistics |
| `cia/analyzers` | analyzer contracts (`base.py`), registry, worker-process entry (`worker.py`), process-pool phase with cache and crash/hang isolation, language analyzers |
| `cia/security` | content rules (secrets, injection, crypto, TLS, debug, Docker...), embedded advisory list, external scanners (gitleaks, semgrep, trivy, syft), security phase |
| `cia/dependencies` | manifest and lockfile parsers, dependency hygiene analysis, CycloneDX SBOM |
| `cia/quality` | file-level quality rules (run inside the workers) and the project-level quality phase (ruff, ESLint, radon, tests/docs/duplication/dead-code indicators) |
| `cia/architecture` | technology catalog, import resolution, module graph, layering, insights, Mermaid diagrams, deterministic recommendations |
| `cia/similarity` | content signatures (one-permutation MinHash), cross-project phase (duplicates, similarity matrix, shared components, repeated schemas/APIs) |
| `cia/d365` | Dynamics 365 F&O module: X++ analyzer, metadata engine, models/packages, extensions, security graph, SSRS, integrations, business-process map, optional Microsoft compiler integration, D365 reports |
| `cia/ai` | provider abstraction (none / Anthropic SDK), deterministic packets, Claude analysis guide, explicit confirmed transmission with audit |
| `cia/reporting` | report context, PDF, DOCX, XLSX, HTML dashboard, JSON, CSV, run comparison |
| `cia/api`, `cia/ui` | local web API and dashboard (templates, static assets, vendored Bootstrap and Mermaid) |
| `cia/services` | pipeline runner, phase context, run management, server start/stop, external-tool discovery, sample archives |

## Pipeline phases

| # | Phase | Module | Resume behaviour |
|---|---|---|---|
| 1 | validation | `archive/phase.py` | re-validates if interrupted |
| 2 | extraction | `archive/phase.py` | skips entries already extracted (hash recorded), removes `*.cia-part` leftovers; then nested archives |
| 3 | inventory | `inventory/phase.py` | continues with files still `pending` |
| 4 | discovery | `discovery/phase.py` | recomputed from scratch (cheap) |
| 5 | static_analysis | `analyzers/phase.py` | continues with eligible files still `pending`; cached results reused |
| 6 | d365 | `d365/phase.py` | recomputed (quick exit when no D365 content) |
| 7 | dependencies | `dependencies/phase.py` | recomputed |
| 8 | security_scan | `security/phase.py` | recomputed |
| 9 | quality | `quality/phase.py` | recomputed |
| 10 | architecture | `architecture/phase.py` | recomputed |
| 11 | cross_project | `similarity/phase.py` | recomputed |
| 12 | ai_analysis | `ai/phase.py` | packets rebuilt (never sends anything) |
| 13 | reporting | `reporting/phase.py` | regenerated |

Phase failures in 1-5 stop the run (later phases depend on them); failures in later phases are recorded, the run continues, and the coverage section marks the phase as incomplete. Completed phases are never repeated on resume.

## Static-analysis execution model

```mermaid
sequenceDiagram
  participant P as analysis phase (main process)
  participant C as analysis_cache (SQLite)
  participant W as worker processes (spawn, N = analysis.workers)
  P->>P: next batch of pending eligible files (keyset pagination)
  P->>C: lookup sha256+language+name+pipeline version
  C-->>P: cached results (written immediately)
  P->>W: remaining files (<= 2xN batches in flight)
  W->>W: read (size-capped) -> language analyzer -> line metrics -> security rules -> quality rules -> signature
  W-->>P: results (plain dataclasses)
  P->>P: one transaction per batch: file status + symbols + imports + components + findings + signatures + cache
  Note over P,W: crashed/hung batch -> pool restarted, files retried one by one, the culprit recorded as failed
```

## Data model (main tables)

`analysis_runs`, `phase_status`, `run_events`, `tool_runs`, `archives`, `files`, `projects`, `languages`, `symbols`, `imports`, `components`, `relationships`, `dependencies`, `security_findings`, `quality_findings`, `duplicate_candidates`, `project_similarity`, `project_insights`, `recommendations`, `ai_analyses`, `reports`, `content_signatures`, `analysis_cache`, and the D365 tables `d365_models`, `d365_elements`, `d365_references`, `d365_diagnostics`, `d365_integrations`, `d365_business_processes`. Every analysis table carries `run_id` with `ON DELETE CASCADE`, so runs are independent, comparable and deletable. `analysis_cache` and the signatures are content-addressed (SHA-256) and make re-analysis of unchanged files cheap.

## Design decisions

- **Disk-based, streaming, bounded**: archives are streamed entry by entry (1 MiB chunks), hashed while written; no file is fully loaded except analysable source files capped at `max_source_file_bytes`. Python's `zipfile` keeps the central directory in memory (roughly 0.5 KB per entry, i.e. ~1 GB for 2 million entries) - acceptable on 32 GB and bounded by `max_file_count`.
- **SQLite + WAL** with batched inserts; one writer (the pipeline), many readers (dashboard).
- **Process pool with `spawn`** on every OS, so Linux tests exercise the same start method as Windows.
- **Evidence everywhere**: findings and insights store path + line and a basis label (observed / static analysis / AI interpretation / hypothesis / recommendation).
