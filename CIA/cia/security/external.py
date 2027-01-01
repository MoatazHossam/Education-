"""Optional external security tools: gitleaks, semgrep, trivy, osv-scanner, checkov, syft.

* Tools are only used when installed (PATH, CIA's venv or ``tools.paths``); nothing is downloaded.
* One tool at a time, each with ``tools.timeout_seconds``.
* Network: semgrep uses ONLY the local rules file ``config/semgrep/cia-rules.yml`` with metrics off;
  trivy runs with ``--skip-db-update --offline-scan`` unless ``tools.allow_network`` is true; the
  vulnerability database date is read from ``trivy version --format json`` and stored - CIA never claims
  database freshness without it.
* SCA against a live vulnerability database: trivy and osv-scanner check dependencies against a real,
  dated advisory database (OSV.dev for osv-scanner). osv-scanner runs in offline-database mode
  (``--offline-vulnerabilities``), refreshing the local OSV database only when ``tools.allow_network`` is
  true (``--download-offline-databases``); the cache timestamp per ecosystem is recorded. When such a
  scanner runs, CIA's small embedded curated advisory list is kept only as an offline fallback.
* Infrastructure-as-code misconfiguration: checkov scans Dockerfiles, Compose, Kubernetes, Terraform,
  CloudFormation, ... against its bundled policies and runs with ``--skip-download`` (no network); each
  failed check becomes a ``misconfiguration`` finding with the check id and remediation guideline.
* Every invocation is recorded in ``tool_runs`` (ok / missing / disabled / failed / timeout).
* Anything a tool prints that could be a secret is re-masked before storage.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from cia.core.constants import Confidence, Severity, Verification
from cia.core.masking import redact_line
from cia.database.models import FileRecord, SecurityFinding, ToolRun
from cia.services.context import PipelineContext
from cia.services.toolcheck import find_tool, run_tool, safe_env, tool_version

EXTERNAL_SCANNERS = ("gitleaks", "semgrep", "trivy", "osv-scanner", "checkov")
EXTERNAL_TOOLS = ("gitleaks", "semgrep", "trivy", "osv-scanner", "checkov", "syft")
# Scanners that check dependencies against a live vulnerability database (as opposed to CIA's
# small embedded curated advisory list). When one of these runs, the curated list is a fallback.
LIVE_SCA_SCANNERS = ("osv-scanner", "trivy", "grype")
SEMGREP_RULES = Path(__file__).resolve().parents[2] / "config" / "semgrep" / "cia-rules.yml"

_SEV_MAP = {
    "critical": Severity.CRITICAL, "high": Severity.HIGH, "error": Severity.HIGH, "medium": Severity.MEDIUM, "moderate": Severity.MEDIUM,
    "warning": Severity.MEDIUM, "low": Severity.LOW, "info": Severity.INFO, "informational": Severity.INFO, "note": Severity.INFO,
    "unknown": Severity.INFO, "negligible": Severity.INFO,
}


def map_severity(value: str | None, default: str = Severity.MEDIUM) -> str:
    return _SEV_MAP.get((value or "").strip().lower(), default)


def _fp(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:32]


def _rel(path: str | None, root: Path) -> str | None:
    """Normalise a tool-reported path to a POSIX path relative to the extraction root."""
    if not path:
        return None
    p = path.replace("\\", "/")
    root_s = str(root).replace("\\", "/").rstrip("/")
    for prefix in (root_s + "/", os.path.realpath(root_s).replace("\\", "/") + "/"):
        if p.startswith(prefix):
            return p[len(prefix) :]
    if os.path.isabs(path):
        return p
    while p.startswith("./"):
        p = p[2:]
    return p


# ----------------------------------------------------------------------------------------- parsers
def parse_gitleaks(data: Any, root: Path) -> list[dict[str, Any]]:
    out = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        rule = item.get("RuleID") or "gitleaks"
        match = str(item.get("Match") or "")
        secret = str(item.get("Secret") or "")
        evidence = redact_line(match.replace(secret, "[REDACTED]") if secret and secret != "REDACTED" else match)
        out.append({
            "path": _rel(item.get("File"), root), "line": item.get("StartLine"), "rule_id": f"GITLEAKS-{rule}",
            "category": "hardcoded_secret", "finding_class": "secret", "severity": Severity.HIGH, "confidence": Confidence.MEDIUM,
            "verification_status": Verification.POTENTIAL, "title": f"Secret detected by gitleaks ({rule})",
            "description": str(item.get("Description") or "")[:1000], "evidence": evidence[:300],
            "remediation": "Remove the secret from the code and history, rotate it, and load it from a secret store.",
            "scanner": "gitleaks", "cwe": "CWE-798", "metadata": {"entropy": item.get("Entropy"), "tags": item.get("Tags")},
        })
    return out


def parse_semgrep(data: Any, root: Path) -> list[dict[str, Any]]:
    out = []
    for r in (data or {}).get("results", []) if isinstance(data, dict) else []:
        extra = r.get("extra") or {}
        meta = extra.get("metadata") or {}
        cwe = meta.get("cwe")
        if isinstance(cwe, list):
            cwe = cwe[0] if cwe else None
        if isinstance(cwe, str) and ":" in cwe:
            cwe = cwe.split(":", 1)[0].strip()
        check = r.get("check_id") or "semgrep"
        out.append({
            "path": _rel(r.get("path"), root), "line": (r.get("start") or {}).get("line"), "rule_id": f"SEMGREP-{check.rsplit('.', 1)[-1]}",
            "category": meta.get("category") or "semgrep", "finding_class": meta.get("finding_class") or "vulnerability",
            "severity": map_severity(meta.get("cia_severity") or extra.get("severity")),
            "confidence": (meta.get("confidence") or "medium").lower() if (meta.get("confidence") or "").lower() in ("high", "medium", "low") else Confidence.MEDIUM,
            "verification_status": Verification.POTENTIAL, "title": str(extra.get("message") or check)[:300],
            "description": str(extra.get("message") or "")[:1000], "evidence": redact_line(str(extra.get("lines") or "").strip())[:300],
            "remediation": meta.get("remediation") or "", "scanner": "semgrep", "cwe": cwe, "metadata": {"check_id": check},
        })
    return out


def parse_trivy(data: Any, root: Path) -> list[dict[str, Any]]:
    out = []
    for res in (data or {}).get("Results", []) if isinstance(data, dict) else []:
        target = _rel(res.get("Target"), root)
        for v in res.get("Vulnerabilities") or []:
            fixed = v.get("FixedVersion")
            out.append({
                "path": target, "line": None, "rule_id": f"TRIVY-{v.get('VulnerabilityID', 'VULN')}", "category": "vulnerable_dependency",
                "finding_class": "dependency", "severity": map_severity(v.get("Severity")), "confidence": Confidence.HIGH,
                "verification_status": Verification.POTENTIAL,
                "title": f"{v.get('PkgName')} {v.get('InstalledVersion')}: {v.get('Title') or v.get('VulnerabilityID')}"[:300],
                "description": str(v.get("Description") or "")[:1500], "evidence": f"{target}: {v.get('PkgName')} {v.get('InstalledVersion')}",
                "remediation": f"Upgrade {v.get('PkgName')} to {fixed}." if fixed else "No fixed version listed by the scanner; assess mitigations.",
                "scanner": "trivy", "cwe": (v.get("CweIDs") or [None])[0],
                "metadata": {"vulnerability_id": v.get("VulnerabilityID"), "package": v.get("PkgName"), "installed": v.get("InstalledVersion"), "fixed": fixed},
            })
        for m in res.get("Misconfigurations") or []:
            cause = m.get("CauseMetadata") or {}
            out.append({
                "path": target, "line": cause.get("StartLine"), "rule_id": f"TRIVY-{m.get('ID') or m.get('AVDID') or 'MISCONF'}",
                "category": "misconfiguration", "finding_class": "misconfiguration", "severity": map_severity(m.get("Severity")),
                "confidence": Confidence.HIGH, "verification_status": Verification.POTENTIAL, "title": str(m.get("Title") or m.get("ID"))[:300],
                "description": str(m.get("Description") or m.get("Message") or "")[:1500], "evidence": redact_line(str(m.get("Message") or ""))[:300],
                "remediation": str(m.get("Resolution") or ""), "scanner": "trivy", "cwe": None, "metadata": {"id": m.get("ID")},
            })
        for s in res.get("Secrets") or []:
            out.append({
                "path": target, "line": s.get("StartLine"), "rule_id": f"TRIVY-SECRET-{s.get('RuleID')}", "category": "hardcoded_secret",
                "finding_class": "secret", "severity": map_severity(s.get("Severity"), Severity.HIGH), "confidence": Confidence.MEDIUM,
                "verification_status": Verification.POTENTIAL, "title": str(s.get("Title") or "Secret")[:300], "description": "",
                "evidence": redact_line(str(s.get("Match") or ""))[:300], "remediation": "Remove and rotate the secret.", "scanner": "trivy",
                "cwe": "CWE-798", "metadata": {},
            })
    return out


def parse_trivy_version(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    db = data.get("VulnerabilityDB") or {}
    return {"version": data.get("Version"), "vulnerability_db": {k: db.get(k) for k in ("Version", "UpdatedAt", "NextUpdate", "DownloadedAt") if k in db}}


def _cvss_to_severity(score: Any) -> str | None:
    """Map an OSV group's CVSS base score (a string like '7.5') to CIA's severity scale."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return None
    if s >= 9.0:
        return Severity.CRITICAL
    if s >= 7.0:
        return Severity.HIGH
    if s >= 4.0:
        return Severity.MEDIUM
    if s > 0:
        return Severity.LOW
    return Severity.INFO


def _osv_fixed_version(vuln: dict[str, Any]) -> str | None:
    for aff in vuln.get("affected") or []:
        for rng in aff.get("ranges") or []:
            if rng.get("type") == "ECOSYSTEM":
                for ev in rng.get("events") or []:
                    if ev.get("fixed"):
                        return str(ev["fixed"])
    return None


def _osv_cwe(vuln: dict[str, Any]) -> str | None:
    ds = vuln.get("database_specific") or {}
    cwes = ds.get("cwe_ids") or ds.get("cwes")
    if isinstance(cwes, list) and cwes:
        return str(cwes[0])
    return None


def parse_osv(data: Any, root: Path) -> list[dict[str, Any]]:
    """Parse ``osv-scanner ... --format json`` output into dependency-vulnerability findings.

    One finding per vulnerability group per package (OSV groups aliased advisories together), tagged
    with the live OSV database id(s), a CVE alias where available and the fixed version.
    """
    out = []
    for res in (data or {}).get("results", []) if isinstance(data, dict) else []:
        target = _rel((res.get("source") or {}).get("path"), root)
        for pkg in res.get("packages") or []:
            p = pkg.get("package") or {}
            name, ver, eco, purl = p.get("name"), p.get("version"), p.get("ecosystem"), p.get("purl")
            vulns = {v.get("id"): v for v in pkg.get("vulnerabilities") or [] if isinstance(v, dict)}
            for grp in pkg.get("groups") or []:
                ids = [i for i in (grp.get("ids") or []) if i]
                aliases = [a for a in (grp.get("aliases") or []) if a]
                all_ids = list(dict.fromkeys(ids + aliases))
                if not all_ids:
                    continue
                display = next((x for x in all_ids if str(x).upper().startswith("CVE-")), None) or all_ids[0]
                rep = next((vulns[i] for i in ids if i in vulns), None) or {}
                summary = str(rep.get("summary") or "").strip()
                fixed = _osv_fixed_version(rep)
                title = f"{name} {ver}: {display}" + (f" - {summary}" if summary else "")
                out.append({
                    "path": target, "line": None, "rule_id": f"OSV-{display}", "category": "vulnerable_dependency",
                    "finding_class": "dependency", "severity": _cvss_to_severity(grp.get("max_severity")) or Severity.MEDIUM,
                    "confidence": Confidence.HIGH, "verification_status": Verification.POTENTIAL,
                    "title": title[:300], "description": str(rep.get("details") or summary or "")[:1500],
                    "evidence": (f"{target}: " if target else "") + f"{name} {ver} ({eco})",
                    "remediation": (f"Upgrade {name} to {fixed} or later." if fixed else
                                    "No fixed version is listed in the OSV database; assess mitigations or replace the dependency."),
                    "scanner": "osv-scanner", "cwe": _osv_cwe(rep),
                    "metadata": {"ids": all_ids, "package": str(name or "").lower(), "version": ver, "ecosystem": eco,
                                 "purl": purl, "fixed": fixed, "cvss_base_score": grp.get("max_severity"), "source": "osv.dev"},
                })
    return out


def _osv_db_cache_info() -> dict[str, str] | None:
    """Timestamps of the locally cached OSV databases (honest 'DB as of' evidence)."""
    base = Path(os.path.expanduser("~")) / ".cache" / "osv-scalibr"
    if not base.exists():
        return None
    info: dict[str, str] = {}
    for zp in base.glob("*/all.zip"):
        try:
            info[zp.parent.name] = datetime.fromtimestamp(zp.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except OSError:
            pass
    return info or None


def parse_checkov(data: Any, root: Path) -> list[dict[str, Any]]:
    """Parse ``checkov -o json`` output into infrastructure-misconfiguration findings.

    Checkov emits one result block per framework (dockerfile, terraform, kubernetes, …), or a single
    block when only one framework is present. Community checks carry no CWE and usually no severity, so
    severity defaults to medium; the check id and guideline are preserved as evidence.
    """
    blocks = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    out = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        framework = block.get("check_type")
        for c in (block.get("results") or {}).get("failed_checks") or []:
            rng = c.get("file_line_range") or []
            path = _rel(c.get("file_abs_path") or c.get("file_path") or c.get("repo_file_path"), root)
            check_id = c.get("check_id") or "MISCONF"
            name = str(c.get("check_name") or check_id)
            resource = c.get("resource")
            out.append({
                "path": path, "line": rng[0] if rng else None, "rule_id": f"CHECKOV-{check_id}",
                "category": "misconfiguration", "finding_class": "misconfiguration",
                "severity": map_severity(c.get("severity")), "confidence": Confidence.HIGH,
                "verification_status": Verification.POTENTIAL,
                "title": f"{check_id}: {name}"[:300] + (f" ({resource})" if resource else ""),
                "description": (name + (f" Guideline: {c.get('guideline')}" if c.get("guideline") else ""))[:1500],
                "evidence": f"{path or framework}: {resource or check_id}"[:300],
                "remediation": str(c.get("guideline") or "Review and harden the flagged infrastructure configuration."),
                "scanner": "checkov", "cwe": None,
                "metadata": {"check_id": check_id, "bc_check_id": c.get("bc_check_id"), "framework": framework, "resource": resource},
            })
    return out


# ------------------------------------------------------------------------------------------ runner
def _record_tool(ctx: PipelineContext, tool: str, status: str, **kw: Any) -> None:
    with ctx.session() as s:
        s.add(ToolRun(run_id=ctx.run_id, tool=tool, status=status, **kw))


def _store_findings(ctx: PipelineContext, items: list[dict[str, Any]]) -> int:
    if not items:
        return 0
    paths = {i["path"] for i in items if i.get("path")}
    with ctx.session() as s:
        lookup: dict[str, tuple[int, int | None]] = {}
        plist = list(paths)
        for j in range(0, len(plist), 500):
            for fid, rel, pid in s.execute(
                select(FileRecord.id, FileRecord.rel_path, FileRecord.project_id).where(FileRecord.run_id == ctx.run_id, FileRecord.rel_path.in_(plist[j : j + 500]))
            ).all():
                lookup[rel] = (fid, pid)
        rows = []
        for it in items:
            fid, pid = lookup.get(it.get("path") or "", (None, None))
            meta = it.pop("metadata", None)
            rows.append({
                **it, "run_id": ctx.run_id, "file_id": fid, "project_id": pid,
                "fingerprint": _fp(it["rule_id"], it.get("path"), it.get("line"), it.get("title")),
                "metadata_json": json.dumps(meta, default=str) if meta else None,
            })
        ctx.bulk_insert(s, SecurityFinding, rows)
    return len(rows)


def _load_json(path: Path) -> Any:
    if not path.exists() or path.stat().st_size == 0:
        return None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return json.load(fh)


def _excluded_dirs(ctx: PipelineContext) -> list[str]:
    return [d for d in ctx.settings.analysis.excluded_dir_names if d not in (".git",)][:40]


def run_external_tools(ctx: PipelineContext) -> dict[str, str]:
    """Run each enabled, installed tool sequentially. Returns {tool: status}."""
    settings = ctx.settings
    out_dir = ctx.outputs_dir / "security_tools"
    out_dir.mkdir(parents=True, exist_ok=True)
    root = ctx.extraction_root
    timeout = settings.tools.timeout_seconds
    statuses: dict[str, str] = {}
    # Keep tools offline / quiet (inherited by safe_env()).
    os.environ.setdefault("SYFT_CHECK_FOR_APP_UPDATE", "false")
    os.environ.setdefault("TRIVY_SKIP_VERSION_CHECK", "true")
    os.environ.setdefault("GITLEAKS_NO_BANNER", "true")
    for tool in EXTERNAL_TOOLS:
        ctx.cancel.check()
        if not settings.tools.is_enabled(tool):
            _record_tool(ctx, tool, "disabled", details_json=json.dumps({"reason": "disabled in configuration (tools.*)"}))
            statuses[tool] = "disabled"
            continue
        path = find_tool(tool, settings)
        if not path:
            _record_tool(ctx, tool, "missing", details_json=json.dumps({"reason": f"{tool} not found on PATH or in tools.paths; skipped"}))
            ctx.event("info", f"optional tool '{tool}' is not installed; its checks were not performed", code="tool_missing")
            statuses[tool] = "missing"
            continue
        version = tool_version(tool, path) or "unknown"
        ctx.record_tool_version(tool, version)
        ctx.progress(message=f"running {tool}", force=True)
        try:
            status = _RUNNERS[tool](ctx, path, version, out_dir, root, timeout)
        except Exception as exc:  # noqa: BLE001 - an external tool must never break the phase
            _record_tool(ctx, tool, "failed", version=version, error=f"{type(exc).__name__}: {exc}"[:2000])
            ctx.event("warning", f"{tool} failed: {type(exc).__name__}: {exc}", code="tool_failed")
            status = "failed"
        statuses[tool] = status
    return statuses


def _finish(ctx: PipelineContext, tool: str, version: str, res, items: list[dict[str, Any]] | None, details: dict | None = None,
            output_path: Path | None = None) -> str:
    if res.status != "ok":
        _record_tool(ctx, tool, res.status, version=version, command=res.command[:2000], duration_seconds=res.duration,
                     exit_code=res.exit_code, error=redact_line(res.stderr_tail or "")[:2000], details_json=json.dumps(details) if details else None)
        ctx.event("warning", f"{tool} {res.status}: {(res.stderr_tail or '')[:200]}", code=f"tool_{res.status}")
        return res.status
    n = _store_findings(ctx, items or []) if items is not None else 0
    _record_tool(ctx, tool, "ok", version=version, command=res.command[:2000], duration_seconds=res.duration, exit_code=res.exit_code,
                 findings_count=n, output_path=str(output_path) if output_path else None, details_json=json.dumps(details, default=str) if details else None)
    return "ok"


def _re2_escape(s: str) -> str:
    """Escape RE2 (gitleaks) regex metacharacters in a literal directory name."""
    return re.sub(r"([.^$|?*+()\[\]{}\\])", r"\\\1", s)


def gitleaks_config(ctx: PipelineContext, out_dir: Path) -> Path | None:
    """Write a gitleaks config that keeps the default rules but skips the same directories the rest of
    the pipeline excludes (node_modules, .venv, __pycache__, vendor, .git, caches, ...).

    gitleaks ``detect --no-git --source <root>`` otherwise walks every file under the root, including
    virtualenvs and compiled caches, while semgrep and CIA's own scanners already skip them via
    ``excluded_dir_names`` — so without this the report fills with secret/finding noise in third-party
    and cache files that no other scanner reports. Returns the config path, or None if nothing to exclude.
    """
    dirs = [d for d in ctx.settings.analysis.excluded_dir_names if d][:60]
    if not dirs:
        return None
    # Allowlist ``paths`` are regexes matched against each candidate file path; match the dir as a path
    # segment at any depth. TOML triple-single-quoted literals keep backslashes intact for RE2.
    paths = "".join(f"  '''(^|/){_re2_escape(d)}/''',\n" for d in dict.fromkeys(dirs))
    cfg = out_dir / "gitleaks-config.toml"
    cfg.write_text(
        "# Generated by CIA: default gitleaks rules + the pipeline's directory exclusions.\n"
        "[extend]\n"
        "useDefault = true\n\n"
        "[allowlist]\n"
        'description = "CIA: skip vendored / virtualenv / cache directories"\n'
        f"paths = [\n{paths}]\n",
        encoding="utf-8",
    )
    return cfg


def _run_gitleaks(ctx, path, version, out_dir, root, timeout) -> str:
    report = out_dir / "gitleaks.json"
    report.unlink(missing_ok=True)
    cmd = [path, "detect", "--no-git", "--redact", "--report-format", "json", "--report-path", str(report), "--source", str(root),
           "--exit-code", "0", "--max-target-megabytes", "10"]
    cfg = gitleaks_config(ctx, out_dir)
    if cfg is not None:
        cmd += ["--config", str(cfg)]
    res = run_tool("gitleaks", cmd, out_dir, timeout)
    if res.status == "ok" and res.exit_code not in (0, None):
        res.status = "failed"
    items = parse_gitleaks(_load_json(report), root) if res.status == "ok" else None
    return _finish(ctx, "gitleaks", version, res, items, output_path=report)


def _run_semgrep(ctx, path, version, out_dir, root, timeout) -> str:
    if not SEMGREP_RULES.exists():
        _record_tool(ctx, "semgrep", "skipped", version=version, error=f"local rules file missing: {SEMGREP_RULES}")
        return "skipped"
    report = out_dir / "semgrep.json"
    report.unlink(missing_ok=True)
    cmd = [path, "scan", "--config", str(SEMGREP_RULES), "--metrics=off", "--disable-version-check", "--json", "--output", str(report),
           "--timeout", "30", "--max-target-bytes", str(ctx.settings.analysis.max_source_file_bytes), "--jobs", "1", "--quiet"]
    for d in _excluded_dirs(ctx):
        cmd += ["--exclude", d]
    cmd.append(str(root))
    res = run_tool("semgrep", cmd, out_dir, timeout)
    if res.status == "ok" and res.exit_code not in (0, 1, None):
        res.status = "failed"
    data = _load_json(report) if res.status == "ok" else None
    items = parse_semgrep(data, root) if res.status == "ok" else None
    details = {"rules_file": str(SEMGREP_RULES), "errors": len((data or {}).get("errors", [])) if isinstance(data, dict) else None}
    return _finish(ctx, "semgrep", version, res, items, details=details, output_path=report)


def _trivy_db_info(path: str) -> dict[str, Any]:
    try:
        cp = subprocess.run([path, "version", "--format", "json"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, env=safe_env())
        return parse_trivy_version(cp.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return {}


def _run_trivy(ctx, path, version, out_dir, root, timeout) -> str:
    report = out_dir / "trivy.json"
    report.unlink(missing_ok=True)
    info = _trivy_db_info(path)
    db = info.get("vulnerability_db") or {}
    details: dict[str, Any] = {
        "vulnerability_db": db or None,
        "db_freshness_statement": (f"Trivy vulnerability DB UpdatedAt={db.get('UpdatedAt')} (as reported by 'trivy version')" if db.get("UpdatedAt")
                                   else "Trivy did not report a vulnerability database date; database freshness is unknown"),
        "network": "allowed" if ctx.settings.tools.allow_network else "offline (--skip-db-update --offline-scan)",
    }
    cmd = [path, "fs", "--format", "json", "--output", str(report), "--scanners", "vuln,misconfig", "--quiet", "--timeout", f"{max(60, timeout)}s"]
    if not ctx.settings.tools.allow_network:
        cmd += ["--skip-db-update", "--skip-java-db-update", "--offline-scan"]
    for d in _excluded_dirs(ctx):
        cmd += ["--skip-dirs", f"**/{d}"]
    cmd.append(str(root))
    res = run_tool("trivy", cmd, out_dir, timeout)
    if res.status == "ok" and res.exit_code not in (0, None):
        res.status = "failed"
    items = parse_trivy(_load_json(report), root) if res.status == "ok" else None
    return _finish(ctx, "trivy", version, res, items, details=details, output_path=report)


def _run_osv(ctx, path, version, out_dir, root, timeout) -> str:
    report = out_dir / "osv-scanner.json"
    report.unlink(missing_ok=True)
    allow_net = ctx.settings.tools.allow_network
    # Offline-database mode: compare against OSV databases cached locally. With network allowed we also
    # refresh them from OSV (storage.googleapis.com); otherwise we use whatever was downloaded before.
    # --no-resolve keeps transitive manifest resolution (which needs the network) off.
    cmd = [path, "scan", "--recursive", "--no-resolve", "--offline-vulnerabilities", "--format", "json", "--output", str(report)]
    if allow_net:
        cmd.append("--download-offline-databases")
    cmd.append(str(root))
    details: dict[str, Any] = {
        "database": "OSV.dev offline databases",
        "mode": "refreshed from OSV (--download-offline-databases)" if allow_net else "previously downloaded cache (--offline-vulnerabilities)",
        "db_cache_as_of": _osv_db_cache_info(),
        "network": "allowed" if allow_net else "offline (uses a previously downloaded OSV database cache)",
        "db_freshness_statement": (
            "OSV offline databases refreshed this run; see db_cache_as_of for each ecosystem's timestamp" if allow_net
            else "OSV offline database used from local cache; see db_cache_as_of (empty means no cache - run once with tools.allow_network=true to fetch it)"
        ),
    }
    res = run_tool("osv-scanner", cmd, out_dir, timeout)
    # osv-scanner exits 0 (no vulns), 1 (vulns found) or 128 (no package sources found) on success; others are errors.
    if res.status == "ok" and res.exit_code not in (0, 1, 128, None):
        res.status = "failed"
    data = _load_json(report) if res.status == "ok" and res.exit_code in (0, 1) else None
    items = parse_osv(data, root) if res.status == "ok" else None
    details["db_cache_as_of"] = _osv_db_cache_info()
    return _finish(ctx, "osv-scanner", version, res, items, details=details, output_path=report)


def _run_checkov(ctx, path, version, out_dir, root, timeout) -> str:
    # Offline IaC scan: --skip-download keeps checkov from fetching remote checks; bundled policies only.
    cmd = [path, "-d", str(root), "-o", "json", "--compact", "--quiet", "--skip-download"]
    for d in _excluded_dirs(ctx):
        cmd += ["--skip-path", f"/{d}/"]
    res = run_tool("checkov", cmd, out_dir, timeout)
    # checkov exits 0 (no failed checks) or 1 (failed checks found); other codes are errors.
    if res.status == "ok" and res.exit_code not in (0, 1, None):
        res.status = "failed"
    data = _load_json(res.stdout_path) if res.status == "ok" and res.stdout_path else None
    items = parse_checkov(data, root) if res.status == "ok" else None
    details = {"frameworks": sorted({b.get("check_type") for b in (data if isinstance(data, list) else [data]) if isinstance(b, dict)})
               if data else None, "network": "offline (--skip-download; bundled policies only)"}
    return _finish(ctx, "checkov", version, res, items, details=details, output_path=res.stdout_path)


def _run_syft(ctx, path, version, out_dir, root, timeout) -> str:
    sbom_dir = ctx.outputs_dir / "sbom"
    sbom_dir.mkdir(parents=True, exist_ok=True)
    cmd = [path, f"dir:{root}", "-o", "cyclonedx-json", "-q"]
    res = run_tool("syft", cmd, out_dir, timeout)
    target = sbom_dir / "syft-portfolio.cdx.json"
    if res.status == "ok" and res.exit_code == 0 and res.stdout_path and res.stdout_path.exists() and res.stdout_path.stat().st_size:
        shutil.copyfile(res.stdout_path, target)
        return _finish(ctx, "syft", version, res, None, details={"sbom": str(target)}, output_path=target)
    if res.status == "ok":
        res.status = "failed"
    return _finish(ctx, "syft", version, res, None)


_RUNNERS = {"gitleaks": _run_gitleaks, "semgrep": _run_semgrep, "trivy": _run_trivy, "osv-scanner": _run_osv,
            "checkov": _run_checkov, "syft": _run_syft}
