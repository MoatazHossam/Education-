"""Command-line interface: ``cia <command>`` (Typer).

Examples (PowerShell):
    cia init
    cia analyze "D:\\Archives\\software_portfolio.zip"
    cia runs
    cia resume RUN-20261202-101500-ab12cd
    cia report RUN-20261202-101500-ab12cd
    cia serve            # dashboard on http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from typing import Any, Optional

import typer

from cia import APP_NAME, __version__
from cia.core.config import load_settings, write_default_config
from cia.core.errors import CIAError

app = typer.Typer(add_completion=False, help=f"{APP_NAME} (CIA) {__version__} - local-first software portfolio auditing.")
db_app = typer.Typer(help="Database maintenance: backup, restore, integrity check.")
ai_app = typer.Typer(help="Optional AI-assisted analysis (off by default; nothing is sent without explicit confirmation).")
app.add_typer(db_app, name="db")
app.add_typer(ai_app, name="ai")

ConfigOpt = typer.Option(None, "--config", "-c", help="Path to a cia.yaml configuration file.")


def _settings(config: Optional[Path], overrides: dict | None = None):
    try:
        s = load_settings(config, overrides=overrides)
    except (ValueError, OSError) as exc:
        typer.secho(f"Configuration error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(2)
    s.ensure_dirs()
    from cia.core.logging_setup import setup_logging

    setup_logging(s.logs_dir, console=False)  # the CLI prints its own progress; details go to logs/cia.log
    from cia.database.session import init_db

    init_db(s.database_path)
    return s


def _fail(msg: str, code: int = 1) -> None:
    typer.secho(msg, fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


def _emit(payload: str, output: "Optional[Path]") -> None:
    """Write machine output (sarif/json) to a file when --output is given (keeps stdout clean for CI), else echo."""
    if output:
        output.write_text(payload + "\n", encoding="utf-8")
        typer.secho(f"Wrote {output}", fg=typer.colors.CYAN, err=True)
    else:
        typer.echo(payload)


@app.command()
def version() -> None:
    """Print the CIA version."""
    typer.echo(f"{APP_NAME} {__version__} (Python {sys.version.split()[0]})")


@app.command()
def init(config: Optional[Path] = ConfigOpt) -> None:
    """Create data/report/log folders, the SQLite database and a default config/cia.yaml."""
    s = _settings(config)
    cfg = s.home_path / "config" / "cia.yaml"
    write_default_config(cfg)
    typer.echo(f"CIA home:     {s.home_path}")
    typer.echo(f"Database:     {s.database_path}")
    typer.echo(f"Workspaces:   {s.workspace_dir}")
    typer.echo(f"Reports:      {s.reports_dir}")
    typer.echo(f"Config file:  {cfg}")
    typer.secho("Initialised.", fg=typer.colors.GREEN)


def _print_final(s, run_id: str, status: str) -> None:
    from cia.database.models import AnalysisRun
    from cia.database.session import session_scope

    with session_scope(s.database_path) as ses:
        run = ses.get(AnalysisRun, run_id)
        cov = json.loads(run.coverage_json) if run.coverage_json else {}
        err = run.error
    color = typer.colors.GREEN if status == "completed" else typer.colors.YELLOW if status in ("cancelled", "interrupted") else typer.colors.RED
    typer.secho(f"\nRun {run_id}: {status}", fg=color, bold=True)
    if err:
        typer.secho(f"Error: {err}", fg=typer.colors.RED)
    if cov:
        typer.secho(cov.get("banner", ""), fg=typer.colors.GREEN if cov.get("complete") else typer.colors.YELLOW, bold=True)
        typer.echo(
            f"  files discovered {cov['files_discovered']}, inventoried {cov['files_inventoried']} "
            f"(inventory coverage {cov['inventory_coverage_pct']}%)\n"
            f"  eligible {cov['eligible_files']}, fully analysed {cov['fully_analyzed']}, partial {cov['partially_analyzed']}, "
            f"failed {cov['failed']}, pending {cov['pending']} (content coverage {cov['content_analysis_coverage_pct']}%)\n"
            f"  metadata-only {cov['metadata_only']}, excluded by policy {cov['excluded']}"
        )
        for c in cov.get("conditions", []):
            if not c["satisfied"]:
                typer.echo(f"  - unmet: {c['condition']}: {c['detail']}")
    rep_dir = s.reports_dir / run_id
    if rep_dir.exists():
        typer.echo(f"Reports: {rep_dir}")
    if status == "completed":
        try:  # capability banner: say plainly which optional scanners are absent and what that costs
            from cia.services.toolcheck import capability_report, live_sca_available

            rep = capability_report(s)
            missing = [r["tool"] for r in rep if not r["installed"]]
            if missing:
                typer.secho(f"Optional scanners: {len(rep) - len(missing)}/{len(rep)} installed; "
                            f"missing: {', '.join(missing)}.", fg=typer.colors.YELLOW)
                if not live_sca_available(rep):
                    typer.echo("  dependency findings are embedded-list-only (no live SCA database).")
                typer.echo("  Run 'cia capabilities' for the exact coverage impact of each.")
        except Exception:  # noqa: BLE001 - a banner must never break the run summary
            pass
    if status in ("cancelled", "interrupted", "failed"):
        typer.echo(f"Resume with:  cia resume {run_id}")


@app.command()
def analyze(
    source: Path = typer.Argument(..., help="ZIP archive (or an already-extracted directory) to analyse."),
    workspace: Optional[Path] = typer.Option(None, "--workspace", "-w", help="Folder for extraction and working files."),
    workers: Optional[int] = typer.Option(None, "--workers", help="Analysis worker processes (default 2)."),
    label: Optional[str] = typer.Option(None, "--label", help="Free-text label for this run."),
    expected_projects: Optional[Path] = typer.Option(None, "--expected-projects", help="Text file with known project roots (one per line) to measure discovery coverage."),
    skip: list[str] = typer.Option([], "--skip-phase", help="Skip a phase (repeatable), e.g. --skip-phase security_scan."),
    no_nested: bool = typer.Option(False, "--no-nested", help="Do not expand nested ZIP archives."),
    background: bool = typer.Option(False, "--background", help="Start a detached worker and return immediately."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Analyse a ZIP archive end to end (validation -> extraction -> ... -> reports)."""
    overrides: dict = {}
    if workers:
        overrides.setdefault("analysis", {})["workers"] = workers
    if no_nested:
        overrides.setdefault("limits", {})["process_nested_archives"] = False
    s = _settings(config, overrides)
    from cia.services.runs import create_run, launch_worker

    exp = None
    if expected_projects:
        exp = [ln.strip() for ln in expected_projects.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    try:
        run_id = create_run(s, source, workspace=workspace, label=label, expected_projects=exp)
    except CIAError as exc:
        _fail(str(exc))
    typer.secho(f"Run {run_id} created for {source}", fg=typer.colors.CYAN)
    if background:
        pid = launch_worker(s, run_id, str(config) if config else None)
        typer.echo(f"Worker started (pid {pid}). Follow it with: cia status {run_id}  or in the dashboard.")
        return
    _run_foreground(s, run_id, skip)


def _run_foreground(s, run_id: str, skip: list[str] | None = None) -> None:
    from cia.core.cancel import CancelToken
    from cia.services.pipeline import run_pipeline

    token = CancelToken()

    def _sigint(_sig, _frm):
        typer.secho("\nCancellation requested - finishing the current unit of work...", fg=typer.colors.YELLOW)
        token.cancel("cancelled by user (Ctrl+C)")

    old = signal.signal(signal.SIGINT, _sigint)
    try:
        from cia.database.models import AnalysisRun
        from cia.database.session import session_scope
        from sqlalchemy import select

        def _db_flag() -> bool:
            with session_scope(s.database_path) as ses:
                return bool(ses.execute(select(AnalysisRun.cancel_requested).where(AnalysisRun.id == run_id)).scalar_one_or_none())

        token._db_check = _db_flag  # also honour 'cia cancel' / dashboard cancel
        status = run_pipeline(s, run_id, cancel=token, echo=True, skip_phases=skip)
    finally:
        signal.signal(signal.SIGINT, old)
    _print_final(s, run_id, status)
    if status == "failed":
        raise typer.Exit(1)


@app.command(hidden=True)
def worker(run_id: str, config: Optional[Path] = ConfigOpt) -> None:
    """Internal: execute a run in this process (used by the dashboard's background worker)."""
    s = _settings(config)
    from cia.services.pipeline import run_pipeline

    status = run_pipeline(s, run_id, echo=True)
    raise typer.Exit(0 if status != "failed" else 1)


@app.command()
def resume(run_id: str, background: bool = typer.Option(False, "--background"), config: Optional[Path] = ConfigOpt) -> None:
    """Resume an interrupted, cancelled or failed run; completed work is not repeated."""
    s = _settings(config)
    from cia.services.runs import launch_worker, prepare_resume, reconcile_stale_runs

    reconcile_stale_runs(s)
    try:
        prepare_resume(s, run_id)
    except CIAError as exc:
        _fail(str(exc))
    if background:
        pid = launch_worker(s, run_id, str(config) if config else None)
        typer.echo(f"Resumed in background (pid {pid}).")
        return
    _run_foreground(s, run_id)


@app.command()
def cancel(run_id: str, config: Optional[Path] = ConfigOpt) -> None:
    """Request graceful cancellation of a running analysis (it stays resumable)."""
    s = _settings(config)
    from cia.services.runs import request_cancel

    try:
        ok = request_cancel(s, run_id)
    except CIAError as exc:
        _fail(str(exc))
    typer.echo("Cancellation requested." if ok else "Run is not active.")


@app.command()
def runs(limit: int = typer.Option(30, "--limit"), config: Optional[Path] = ConfigOpt) -> None:
    """List analysis runs."""
    s = _settings(config)
    from cia.services.runs import list_runs, reconcile_stale_runs

    reconcile_stale_runs(s)
    rows = list_runs(s, limit)
    if not rows:
        typer.echo("No runs yet. Start one with: cia analyze <archive.zip>")
        return
    for r in rows:
        cov = "complete" if r["complete"] else ("INCOMPLETE" if r["complete"] is False else "-")
        typer.echo(f"{r['id']}  {r['status']:<11} {cov:<10} {r['created_at'] or '':<20} {r['source_filename'] or r['source']}")


@app.command()
def status(run_id: str, config: Optional[Path] = ConfigOpt) -> None:
    """Show phase progress, coverage and recent errors of a run."""
    s = _settings(config)
    from sqlalchemy import select

    from cia.core.coverage import compute_coverage
    from cia.database.models import AnalysisRun, RunEvent
    from cia.database.session import session_scope

    with session_scope(s.database_path) as ses:
        run = ses.get(AnalysisRun, run_id)
        if run is None:
            _fail(f"unknown run {run_id}")
        typer.echo(f"Run {run.id}  status={run.status}  phase={run.current_phase or '-'}  source={run.source_path}")
        for ph in run.phases:
            pct = f"{100.0 * ph.items_done / ph.items_total:.1f}%" if ph.items_total else ""
            typer.echo(f"  {ph.phase:<16} {ph.status:<10} {ph.items_done or 0:>9}/{ph.items_total or '-':<9} {pct:>7}  "
                       f"warn={ph.warnings} err={ph.errors}  {ph.message or ''}")
        cov = compute_coverage(ses, run_id)
        typer.echo(cov["banner"])
        errs = ses.execute(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.level == "error").order_by(RunEvent.id.desc()).limit(10)).scalars().all()
        for e in errs:
            typer.echo(f"  ERROR [{e.phase}] {e.message} {e.path or ''}")


@app.command()
def validate(archive: Path, config: Optional[Path] = ConfigOpt) -> None:
    """Validate a ZIP archive without extracting it (safety limits, encryption, traversal, zip bombs)."""
    s = _settings(config)
    from cia.archive.validator import validate_zip

    summary, decisions = validate_zip(archive, s.limits, dest_dir=s.workspace_dir)
    typer.echo(json.dumps(summary.to_dict(), indent=2))
    problems = [d for d in decisions if d.status not in ("pending",)]
    for d in problems[:50]:
        typer.echo(f"  {d.status:<15} {d.name[:120]}  - {d.reason}")
    if len(problems) > 50:
        typer.echo(f"  ... {len(problems) - 50} more")
    raise typer.Exit(0 if summary.status != "invalid" else 1)


@app.command()
def report(
    run_id: str,
    formats: Optional[str] = typer.Option(None, "--formats", help="Comma list: pdf,docx,xlsx,html,json,sbom,sarif,drawio,vsdx"),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """(Re)generate reports for a run."""
    s = _settings(config)
    from cia.reporting.generate import generate_reports

    fmts = [f.strip() for f in formats.split(",")] if formats else None
    outputs = generate_reports(s, run_id, formats=fmts)
    for kind, path in outputs:
        typer.echo(f"{kind:<6} {path}")


@app.command()
def compare(run_a: str, run_b: str, config: Optional[Path] = ConfigOpt) -> None:
    """Compare two runs (projects, coverage, findings added/resolved) and write an HTML + JSON comparison."""
    s = _settings(config)
    from cia.reporting.compare import compare_runs_to_files

    paths = compare_runs_to_files(s, run_a, run_b)
    for p in paths:
        typer.echo(str(p))


@app.command()
def tools(config: Optional[Path] = ConfigOpt) -> None:
    """Show which optional external tools (ruff, eslint, semgrep, gitleaks, trivy, syft, D365 xppc) are installed."""
    s = _settings(config)
    from cia.services.toolcheck import detect_all

    for row in detect_all(s):
        typer.echo(f"{row['tool']:<10} {row['status']:<9} {row.get('version') or '':<30} {row.get('path') or row.get('note') or ''}")


@app.command()
def capabilities(config: Optional[Path] = ConfigOpt) -> None:
    """Show which optional scanners are installed and exactly what coverage is reduced without each one.

    CIA never downloads or installs these tools; a missing one is an explained, bounded reduction, never a
    silent gap. The core scan (CIA's own pattern + data-flow rules) always runs."""
    s = _settings(config)
    from cia.services.toolcheck import capability_report, live_sca_available

    rep = capability_report(s)
    installed = sum(1 for r in rep if r["installed"])
    typer.secho(f"Optional scanners: {installed}/{len(rep)} installed.", bold=True)
    for r in rep:
        mark = "OK " if r["installed"] else "-- "
        color = typer.colors.GREEN if r["installed"] else typer.colors.YELLOW
        typer.secho(f"  [{mark}] {r['tool']}", fg=color, bold=True)
        if r["installed"]:
            typer.echo(f"        adds: {r['adds']}")
        else:
            typer.echo(f"        not installed -> {r['without']}")
    if not live_sca_available(rep):
        typer.secho("\nNote: no live SCA database (osv-scanner / trivy absent) - dependency findings come from the "
                    "embedded curated list, which is NOT a vulnerability database.", fg=typer.colors.YELLOW)
    typer.echo("\nCIA's core scan (its own pattern + data-flow rules) always runs. A clean result is never proof "
               "of security. Install any tool and re-run to add its coverage.")


@app.command()
def benchmark(
    corpus: Optional[Path] = typer.Option(None, "--corpus", help="Labelled corpus directory (default: the one shipped with CIA)."),
    json_out: Optional[Path] = typer.Option(None, "--json", help="Write the full JSON report to this path."),
    md_out: Optional[Path] = typer.Option(None, "--md", help="Write the Markdown report to this path."),
    tol: int = typer.Option(2, "--line-tolerance", help="Lines a finding may be off from its labelled line."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Measure CIA's security-detection precision/recall on a labelled corpus (prints a per-category table)."""
    from cia.benchmark.harness import DEFAULT_CORPUS, run_benchmark

    s = _settings(config)
    report = run_benchmark(corpus or DEFAULT_CORPUS, s, tol=tol)
    typer.echo(report.to_markdown())
    if json_out:
        Path(json_out).write_text(report.to_json(), encoding="utf-8")
        typer.echo(f"JSON report: {json_out}")
    if md_out:
        Path(md_out).write_text(report.to_markdown(), encoding="utf-8")
        typer.echo(f"Markdown report: {md_out}")


@app.command()
def coverage(
    json_out: Optional[Path] = typer.Option(None, "--json", help="Write the full JSON matrix to this path."),
    md_out: Optional[Path] = typer.Option(None, "--md", help="Write the Markdown matrix to this path."),
) -> None:
    """Show which CWE Top 25 / OWASP Top 10 weaknesses CIA has a detector for (a catalogue map, not a quality score)."""
    from cia.coverage import build_report

    report = build_report()
    if json_out or md_out:
        if json_out:
            Path(json_out).write_text(report.to_json(), encoding="utf-8")
            typer.echo(f"JSON matrix: {json_out}")
        if md_out:
            Path(md_out).write_text(report.to_markdown(), encoding="utf-8")
            typer.echo(f"Markdown matrix: {md_out}")
    else:
        typer.echo(report.to_markdown())


def _load_run_findings(settings, run_id: Optional[str]):
    """Return (run_id, [triage.Finding]) for a run (latest non-deleting run if run_id is None)."""
    from sqlalchemy import select

    from cia.core.constants import RunStatus
    from cia.database.models import AnalysisRun, SecurityFinding
    from cia.database.session import session_scope
    from cia.triage import Finding

    with session_scope(settings.database_path) as s:
        if run_id is None:
            run = s.execute(
                select(AnalysisRun).where(AnalysisRun.status != RunStatus.DELETING)
                .order_by(AnalysisRun.created_at.desc())
            ).scalars().first()
            if run is None:
                return None, []
            run_id = run.id
        rows = s.execute(select(SecurityFinding).where(SecurityFinding.run_id == run_id)).scalars().all()
        findings = [Finding(rule_id=r.rule_id, path=r.path, line=r.line, severity=r.severity,
                            category=r.category, title=r.title or "", evidence=r.evidence or "",
                            cwe=r.cwe, scanner=r.scanner) for r in rows]
    return run_id, findings


@app.command()
def baseline(
    run_id: Optional[str] = typer.Argument(None, help="Run to snapshot (default: the most recent run)."),
    out: Path = typer.Option(Path("cia-baseline.json"), "--out", help="Baseline file to write."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Snapshot a run's security findings as stable fingerprints, for `cia findings --new-only --baseline`."""
    from cia.triage import make_baseline

    s = _settings(config)
    rid, found = _load_run_findings(s, run_id)
    if rid is None:
        _fail("No runs found. Analyse an archive first (cia analyze <zip>).")
    bl = make_baseline(found, cia_version=__version__, run_id=rid)
    Path(out).write_text(bl.to_json(), encoding="utf-8")
    typer.echo(f"Baseline written: {out}")
    typer.echo(f"  {len(bl.fingerprints)} fingerprint(s) from run {rid}")


@app.command()
def findings(
    run_id: Optional[str] = typer.Argument(None, help="Run to list (default: the most recent run)."),
    baseline_file: Optional[Path] = typer.Option(None, "--baseline", help="Baseline file; implies --new-only."),
    ciaignore: Optional[Path] = typer.Option(None, "--ciaignore", help="Suppression file (default: ./.ciaignore if present)."),
    new_only: bool = typer.Option(False, "--new-only", help="Show only findings not in the baseline."),
    severity: Optional[str] = typer.Option(None, "--severity", help="Only findings at/above info|low|medium|high|critical."),
    fmt: str = typer.Option("table", "--format", help="table | json | sarif"),
    fail_on: Optional[str] = typer.Option(None, "--fail-on", help="Exit 1 if any shown finding is at/above this severity (for CI)."),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Write sarif/json to this file instead of stdout (keeps stdout clean in CI)."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """List a run's security findings after `.ciaignore` suppression and an optional baseline diff."""
    from cia.triage import Baseline, Suppression, apply_triage
    from cia.triage.core import SEVERITY_ORDER

    s = _settings(config)
    rid, found = _load_run_findings(s, run_id)
    if rid is None:
        _fail("No runs found. Analyse an archive first (cia analyze <zip>).")

    ig_path = ciaignore or (Path(".ciaignore") if Path(".ciaignore").is_file() else None)
    sup = Suppression.load(ig_path) if ig_path else Suppression()
    for err in sup.errors:
        typer.secho(f"  .ciaignore: {err}", fg=typer.colors.YELLOW)

    base_fps: set[str] = set()
    if baseline_file:
        try:
            base_fps = Baseline.load(baseline_file).fingerprints
        except (OSError, ValueError) as e:
            _fail(f"Cannot read baseline {baseline_file}: {e}")
        new_only = True

    for bad in (severity, fail_on):
        if bad and bad.lower() not in SEVERITY_ORDER:
            _fail(f"Unknown severity '{bad}'. Use one of: {', '.join(SEVERITY_ORDER)}.")
    if fmt.lower() not in ("table", "json", "sarif"):
        _fail(f"Unknown format '{fmt}'. Use one of: table, json, sarif.")
    fmt = fmt.lower()

    res = apply_triage(found, sup, base_fps, new_only=new_only, min_severity=severity)

    if fmt == "sarif":
        from sqlalchemy import select

        from cia.database.models import SecurityFinding
        from cia.database.session import session_scope
        from cia.reporting.sarif import build_sarif, finding_dicts_from_rows

        shown_fps = {f.fingerprint for f in res.shown}
        with session_scope(s.database_path) as ses:
            rows = ses.execute(select(SecurityFinding).where(SecurityFinding.run_id == rid)).scalars().all()
            dicts = [d for d in finding_dicts_from_rows(rows) if d["fingerprint"] in shown_fps]
        _emit(json.dumps(build_sarif(dicts, tool_version=__version__), indent=2, ensure_ascii=False), output)
    elif fmt == "json":
        from cia.security.fixes import suggest_fix

        _emit(json.dumps({
            "run_id": rid, "counts": res.counts(),
            "findings": [{"rule_id": f.rule_id, "path": f.path, "line": f.line, "severity": f.severity,
                          "category": f.category, "cwe": f.cwe, "title": f.title,
                          "fingerprint": f.fingerprint,
                          "suggested_fix": suggest_fix(f.rule_id, f.category, f.cwe).summary} for f in res.shown],
        }, indent=2), output)
    else:
        for f in sorted(res.shown, key=lambda x: (-x.severity_rank(), x.path or "", x.line or 0)):
            typer.echo(f"  {f.severity.upper():<8} {f.rule_id:<28} {(f.path or '')}:{f.line or 0}  {f.title}")
        c = res.counts()
        typer.echo(f"\nRun {rid}: {c['shown']} shown · {c['suppressed']} suppressed · "
                   f"{c['baselined']} baselined · {c['total']} total")

    if fail_on and res.worst_shown_rank() >= SEVERITY_ORDER[fail_on.lower()]:
        raise typer.Exit(1)


@app.command()
def fix(
    run_id: Optional[str] = typer.Argument(None, help="Run to explain (default: the most recent run)."),
    baseline_file: Optional[Path] = typer.Option(None, "--baseline", help="Baseline file; implies --new-only."),
    ciaignore: Optional[Path] = typer.Option(None, "--ciaignore", help="Suppression file (default: ./.ciaignore if present)."),
    new_only: bool = typer.Option(False, "--new-only", help="Only findings not in the baseline."),
    severity: Optional[str] = typer.Option(None, "--severity", help="Only findings at/above info|low|medium|high|critical."),
    fmt: str = typer.Option("table", "--format", help="table | json"),
    limit: int = typer.Option(5, "--locations", help="Max locations to list per weakness class (table only)."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Suggest fixes for a run's security findings, grouped by weakness class.

    Guidance only — CIA never edits your code. The examples are illustrations of the safe pattern, not a
    mechanical rewrite of your line. Suppression and baseline apply, as in `cia findings`.
    """
    from sqlalchemy import select

    from cia.database.models import SecurityFinding
    from cia.database.session import session_scope
    from cia.security.fixes import suggest_fix
    from cia.triage import Baseline, Suppression, apply_triage
    from cia.triage.core import SEVERITY_ORDER, stable_fingerprint

    s = _settings(config)
    rid, found = _load_run_findings(s, run_id)
    if rid is None:
        _fail("No runs found. Analyse an archive first (cia analyze <zip>).")

    ig_path = ciaignore or (Path(".ciaignore") if Path(".ciaignore").is_file() else None)
    sup = Suppression.load(ig_path) if ig_path else Suppression()
    base_fps: set[str] = set()
    if baseline_file:
        try:
            base_fps = Baseline.load(baseline_file).fingerprints
        except (OSError, ValueError) as e:
            _fail(f"Cannot read baseline {baseline_file}: {e}")
        new_only = True
    if severity and severity.lower() not in SEVERITY_ORDER:
        _fail(f"Unknown severity '{severity}'. Use one of: {', '.join(SEVERITY_ORDER)}.")
    if fmt.lower() not in ("table", "json"):
        _fail(f"Unknown format '{fmt}'. Use one of: table, json.")
    fmt = fmt.lower()

    res = apply_triage(found, sup, base_fps, new_only=new_only, min_severity=severity)
    shown_fps = {f.fingerprint for f in res.shown}

    # Group shown findings by weakness class (the fix is per class), carrying locations + worst severity.
    groups: dict[str, dict[str, Any]] = {}
    with session_scope(s.database_path) as ses:
        rows = ses.execute(select(SecurityFinding).where(SecurityFinding.run_id == rid)).scalars().all()
        for r in rows:
            fp = stable_fingerprint(r.rule_id, r.path, r.evidence or "", r.line)
            if fp not in shown_fps:
                continue
            cat = (r.category or "other")
            g = groups.setdefault(cat, {"category": cat, "rule_ids": set(), "cwes": set(),
                                        "locations": [], "rank": 0, "rep": (r.rule_id, r.cwe, r.remediation or "")})
            g["rule_ids"].add(r.rule_id)
            if r.cwe:
                g["cwes"].add(r.cwe)
            g["locations"].append({"path": r.path, "line": r.line, "rule_id": r.rule_id})
            g["rank"] = max(g["rank"], SEVERITY_ORDER.get((r.severity or "").lower(), 0))

    ordered = sorted(groups.values(), key=lambda x: (-x["rank"], -len(x["locations"]), x["category"]))

    if fmt == "json":
        out = []
        for g in ordered:
            rule_id, cwe, remediation = g["rep"]
            out.append({
                "category": g["category"], "count": len(g["locations"]),
                "rule_ids": sorted(g["rule_ids"]), "cwes": sorted(g["cwes"]),
                "suggested_fix": suggest_fix(rule_id, g["category"], cwe, remediation).as_dict(),
                "locations": g["locations"],
            })
        typer.echo(json.dumps({"run_id": rid, "note": "Suggestions only; CIA does not modify your code.",
                               "groups": out}, indent=2, ensure_ascii=False))
        return

    if not ordered:
        typer.echo(f"Run {rid}: no findings to fix (after suppression/baseline).")
        return
    typer.secho(f"Suggested fixes for run {rid} — guidance only; CIA does not modify your code.\n",
                fg=typer.colors.CYAN)
    for g in ordered:
        rule_id, cwe, remediation = g["rep"]
        sg = suggest_fix(rule_id, g["category"], cwe, remediation)
        cwe_s = (", " + ", ".join(sorted(g["cwes"]))) if g["cwes"] else ""
        typer.secho(f"{g['category']} — {len(g['locations'])} finding(s){cwe_s}", fg=typer.colors.YELLOW, bold=True)
        typer.echo(f"  Fix: {sg.summary}")
        typer.echo(f"       {sg.guidance}")
        if sg.example_before or sg.example_after:
            typer.echo(f"       example — avoid:  {sg.example_before}")
            typer.echo(f"               — prefer: {sg.example_after}")
        for loc in g["locations"][:limit]:
            typer.echo(f"       • {(loc['path'] or '')}:{loc['line'] or 0}")
        if len(g["locations"]) > limit:
            typer.echo(f"       … and {len(g['locations']) - limit} more")
        typer.echo("")


@app.command("check-rules")
def check_rules(
    rules_file: Optional[Path] = typer.Argument(None, help="Rules file to check (default: d365.custom_rules_file from the configuration)."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Check an organisational D365 rules file (d365.custom_rules_file) without running an analysis."""
    from cia.d365.custom_rules import load_custom_rules

    if rules_file is None:
        s = _settings(config)
        if not s.d365.custom_rules_file.strip():
            _fail("No rules file given and d365.custom_rules_file is empty in the configuration.")
        rules_file = s.resolve(s.d365.custom_rules_file)
    rs = load_custom_rules(rules_file)
    typer.echo(f"Rules file: {rs.path}")
    if rs.sha256:
        typer.echo(f"SHA-256:    {rs.sha256}")
    for r in rs.rules:
        scope = "custom models only" if r.custom_only else "all models"
        typer.echo(f"  OK    {r.id:<20} {r.kind:<20} {r.severity:<8} {r.title}  [{scope}]")
    for rid in rs.disabled:
        typer.echo(f"  OFF   {rid} (enabled: false)")
    for err in rs.errors:
        typer.secho(f"  ERROR {err}", fg=typer.colors.RED)
    verdict = {"loaded": "all rules are valid", "partial": "some rules are invalid and will NOT run",
               "failed": "the file cannot be used; NO organisational rule will run"}[rs.status]
    typer.echo(f"{len(rs.rules)} rule(s) ready: {verdict}.")
    if rs.status != "loaded":
        raise typer.Exit(1)


@app.command("check-processes")
def check_processes(
    catalog_file: Optional[Path] = typer.Argument(None, help="Process catalog file to check (default: d365.process_catalog_file from the configuration)."),
    show: bool = typer.Option(False, "--show", help="Also print every process with its names and patterns, as a run would use them."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Check an organisation D365 process catalog (d365.process_catalog_file) without running an analysis."""
    from cia.d365.process_catalog import builtin_catalog, load_process_catalog

    if catalog_file is None:
        s = _settings(config)
        if s.d365.process_catalog_file.strip():
            catalog_file = s.resolve(s.d365.process_catalog_file)
        elif not show:
            _fail("No process catalog file given and d365.process_catalog_file is empty in the configuration "
                  "(use --show to list the built-in processes).")
    cat = load_process_catalog(catalog_file) if catalog_file is not None else builtin_catalog()
    if cat.path:
        typer.echo(f"Process catalog file: {cat.path}")
    if cat.sha256:
        typer.echo(f"SHA-256:              {cat.sha256}")
    for cp in cat.processes:
        origin = "adds to built-in process" if cp.extends_builtin else "new process"
        typer.echo(f"  OK    {cp.name}  [{origin}]  {len(cp.names)} name(s), {len(cp.patterns)} pattern(s)")
        for name, previous in cp.moved.items():
            typer.echo(f"        {name} moves here from built-in process '{previous}'")
    for err in cat.errors:
        typer.secho(f"  ERROR {err}", fg=typer.colors.RED)
    if show:
        typer.echo("")
        for proc, entry in cat.effective().items():
            typer.echo(f"{proc} ({len(entry['names'])} name(s){', ' + str(len(entry['patterns'])) + ' pattern(s)' if entry['patterns'] else ''})")
            typer.echo("    " + ", ".join(entry["names"] + entry["patterns"]))
    if cat.status == "not_configured":
        typer.echo(f"No process catalog file: the {len(cat.effective())} built-in processes are used.")
        return
    verdict = {"loaded": "all entries are valid", "partial": "some entries are invalid and will NOT be used",
               "failed": "the file cannot be used; only the built-in process list will be applied"}[cat.status]
    typer.echo(f"{len(cat.processes)} process(es) ready: {verdict}.")
    if cat.status != "loaded":
        raise typer.Exit(1)


@app.command("check-sod")
def check_sod(
    rules_file: Optional[Path] = typer.Argument(None, help="SoD rules file to check (default: d365.sod_rules_file from the configuration)."),
    assignments_file: Optional[Path] = typer.Option(None, "--assignments", help="User-role assignments CSV to check too (default: d365.user_role_assignments_file)."),
    show: bool = typer.Option(False, "--show", help="Also print each rule's two sides (the match patterns)."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Check the data-driven SoD files (d365.sod_rules_file, d365.user_role_assignments_file) without running an analysis."""
    from cia.d365.sod import load_sod_rules, load_user_role_assignments

    s = _settings(config)
    if rules_file is None and s.d365.sod_rules_file.strip():
        rules_file = s.resolve(s.d365.sod_rules_file)
    if assignments_file is None and s.d365.user_role_assignments_file.strip():
        assignments_file = s.resolve(s.d365.user_role_assignments_file)
    if rules_file is None and assignments_file is None:
        _fail("No SoD files given and d365.sod_rules_file / d365.user_role_assignments_file are empty in the configuration.")

    failed = False
    if rules_file is not None:
        rs = load_sod_rules(rules_file)
        typer.echo(f"SoD rules file: {rs.path}")
        if rs.sha256:
            typer.echo(f"SHA-256:        {rs.sha256}")
        for r in rs.rules:
            typer.echo(f"  OK    {r.id:<24} {r.severity:<8} {r.title}")
            if show:
                typer.echo(f"        a: {', '.join(r.side_a)}")
                typer.echo(f"        b: {', '.join(r.side_b)}")
        for err in rs.errors:
            if rs.status == "loaded":
                typer.secho(f"  NOTE  {err}", fg=typer.colors.YELLOW)
            else:
                typer.secho(f"  ERROR {err}", fg=typer.colors.RED)
        if rs.status == "loaded":
            verdict = "all rules are valid" + (f" ({len(rs.errors)} note(s) above)" if rs.errors else "")
        else:
            verdict = "the file cannot be used; NO rule-based SoD will run"
            failed = True
        typer.echo(f"{len(rs.rules)} SoD rule(s) ready: {verdict}.")

    if assignments_file is not None:
        a = load_user_role_assignments(assignments_file)
        if rules_file is not None:
            typer.echo("")
        typer.echo(f"Assignments file: {a.path}")
        if a.sha256:
            typer.echo(f"SHA-256:          {a.sha256}")
        for err in a.errors:
            typer.secho(f"  ERROR {err}", fg=typer.colors.RED)
        if a.status == "loaded":
            typer.echo(f"  OK    {len(a.by_user)} user(s), {a.pairs} user-role assignment(s)")
            typer.echo("Assignments: usable.")
        else:
            typer.echo("Assignments: the file cannot be used; user-level SoD (SEC-D365-007) will be skipped.")
            failed = True

    if failed:
        raise typer.Exit(1)


@app.command()
def delete(run_id: str, yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation."), config: Optional[Path] = ConfigOpt) -> None:
    """Delete a run (database rows and its workspace folder; the original archive is never touched)."""
    s = _settings(config)
    if not yes and not typer.confirm(f"Delete run {run_id} and its workspace?"):
        raise typer.Exit(1)
    from cia.services.runs import delete_run

    try:
        delete_run(s, run_id)
    except CIAError as exc:
        _fail(str(exc))
    typer.echo("Deleted.")


@app.command()
def serve(
    host: Optional[str] = typer.Option(None, "--host"),
    port: Optional[int] = typer.Option(None, "--port"),
    open_browser: bool = typer.Option(False, "--open", help="Open the dashboard in the default browser."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Start the local dashboard (default http://127.0.0.1:8000, localhost only)."""
    overrides: dict = {}
    if host:
        overrides.setdefault("server", {})["host"] = host
    if port:
        overrides.setdefault("server", {})["port"] = port
    s = _settings(config, overrides)
    from cia.services.server import run_server

    run_server(s, open_browser=open_browser, config_path=str(config) if config else None)


@app.command()
def stop(
    keep_analyses: bool = typer.Option(False, "--keep-analyses", help="Do not cancel running analyses."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Stop the dashboard server and (unless --keep-analyses) gracefully cancel running analyses."""
    s = _settings(config)
    from cia.services.server import stop_server

    msgs = stop_server(s, cancel_analyses=not keep_analyses)
    for m in msgs:
        typer.echo(m)


@db_app.command("backup")
def db_backup(config: Optional[Path] = ConfigOpt) -> None:
    """Consistent online backup of the SQLite database into data/backups."""
    s = _settings(config)
    from cia.database.session import backup_database

    typer.echo(str(backup_database(s.database_path, s.backups_dir)))


@db_app.command("check")
def db_check(config: Optional[Path] = ConfigOpt) -> None:
    """Run SQLite integrity and foreign-key checks."""
    s = _settings(config)
    from cia.database.session import integrity_check

    res = integrity_check(s.database_path)
    typer.echo(json.dumps(res, indent=2))
    raise typer.Exit(0 if res["ok"] else 1)


@db_app.command("restore")
def db_restore(backup: Path, yes: bool = typer.Option(False, "--yes"), config: Optional[Path] = ConfigOpt) -> None:
    """Restore a backup (the current database is kept as *.pre-restore). Stop CIA first."""
    s = _settings(config)
    if not yes and not typer.confirm(f"Replace {s.database_path} with {backup}?"):
        raise typer.Exit(1)
    from cia.database.session import restore_database

    try:
        typer.echo(str(restore_database(backup, s.database_path)))
    except (ValueError, FileNotFoundError) as exc:
        _fail(str(exc))


@app.command("backup")
def backup(
    dest: Optional[Path] = typer.Argument(None, help="Folder that receives the backup (default: <drive>\\CIA-backups on Windows)."),
    no_uploads: bool = typer.Option(False, "--no-uploads", help="Leave out archives uploaded through the dashboard."),
    no_sources: bool = typer.Option(False, "--no-sources", help="Leave out the extracted archive contents in the workspaces."),
    no_logs: bool = typer.Option(False, "--no-logs", help="Leave out the log files."),
    allow_running: bool = typer.Option(False, "--allow-running", help="Back up although an analysis is running (its files may be incomplete)."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Full backup: database, configuration, reports, workspaces, uploads, logs (a folder plus cia_backup.json)."""
    s = _settings(config)
    from cia.services.backup import BackupError, create_backup, read_manifest

    try:
        target = create_backup(s, dest, include_uploads=not no_uploads, include_sources=not no_sources, include_logs=not no_logs,
                               allow_active=allow_running, log=typer.echo)
    except (BackupError, OSError) as exc:
        _fail(f"Backup not made: {exc}")
    m = read_manifest(target)
    db = m.get("database") or {}
    typer.echo("")
    typer.echo(f"Backup written to: {target}")
    typer.echo(f"  database: {db.get('runs', 0)} analysis run(s), integrity {db.get('integrity', '-')}")
    for name, part in m["parts"].items():
        typer.echo(f"  {name:<10} " + (f"{part['files']} file(s), {part['bytes'] / 1048576:.1f} MiB" if part.get("included") else "left out"))
    if m.get("external_sources_not_included"):
        typer.echo("  Folders analysed in place are NOT in the backup: " + "; ".join(m["external_sources_not_included"]))
    typer.echo("The backup contains source code copies and the masking key: keep it in a protected place.")


@app.command("restore")
def restore(
    backup_dir: Path = typer.Argument(..., help="A backup folder made by 'cia backup' (CIA-backup-<timestamp>)."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation."),
    other_home: bool = typer.Option(False, "--other-home", help="Restore although the backup was made from another CIA folder."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Restore a full backup into this CIA folder. Stop the dashboard first. Current database and config are saved first."""
    s = _settings(config)
    from cia.services.backup import BackupError, read_manifest, restore_backup

    try:
        m = read_manifest(backup_dir)
    except BackupError as exc:
        _fail(str(exc))
    db = m.get("database") or {}
    typer.echo(f"Backup of {m.get('created_at')} (CIA {m.get('cia_version')}) from {m.get('home')}")
    typer.echo(f"  database: {db.get('runs', 0)} analysis run(s); parts: "
               + ", ".join(k for k, v in m.get("parts", {}).items() if v.get("included")))
    typer.echo("Restoring replaces the current database and overwrites files with the same name (newer files are kept).")
    if not yes and not typer.confirm("Restore this backup now?"):
        raise typer.Exit(1)
    try:
        summary = restore_backup(s, backup_dir, allow_other_home=other_home, log=typer.echo)
    except (BackupError, OSError) as exc:
        _fail(f"Restore not done: {exc}")
    typer.echo("")
    typer.echo("Restore finished: " + ", ".join(f"{k} ({v})" for k, v in summary["restored"].items()))
    typer.echo(f"The previous database and configuration are in {summary['safety_copy']}")


@ai_app.command("packets")
def ai_packets(run_id: str, config: Optional[Path] = ConfigOpt) -> None:
    """(Re)build the per-project AI analysis packets and CLAUDE_ANALYSIS_GUIDE.md (local files only, nothing sent)."""
    s = _settings(config)
    from cia.ai.packets import build_all_packets

    out = build_all_packets(s, run_id)
    typer.echo(f"Packets written to {out}")


@ai_app.command("run")
def ai_run(
    run_id: str,
    project: str = typer.Option(..., "--project", help="Project UID, e.g. P0003."),
    confirm: bool = typer.Option(False, "--confirm-send", help="Required: confirms you reviewed the disclosure and allow sending."),
    config: Optional[Path] = ConfigOpt,
) -> None:
    """Send ONE project's packet to the configured AI provider (requires ai.enabled and --confirm-send)."""
    s = _settings(config)
    from cia.ai.service import disclose, send_project

    info = disclose(s, run_id, project)
    typer.echo(info["text"])
    if not confirm:
        typer.secho("Nothing was sent. Re-run with --confirm-send to send exactly the content listed above.", fg=typer.colors.YELLOW)
        raise typer.Exit(0)
    res = send_project(s, run_id, project, user_confirmed=True)
    typer.echo(json.dumps(res, indent=2))


@app.command("make-sample")
def make_sample(out: Path = typer.Argument(Path("samples/sample_portfolio.zip"))) -> None:
    """Build the synthetic sample portfolio archive (no real code, no real secrets)."""
    from cia.services.sample import build_sample_archive

    p = build_sample_archive(out)
    typer.echo(f"Sample archive: {p} ({p.stat().st_size} bytes)")


@app.command()
def doctor(config: Optional[Path] = ConfigOpt) -> None:
    """Check the environment: Python, packages, disk space, database, port, external tools."""
    s = _settings(config)
    from cia.services.toolcheck import doctor_report

    for line in doctor_report(s):
        typer.echo(line)


def main() -> None:
    try:
        app()
    except CIAError as exc:  # pragma: no cover - top-level guard
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
