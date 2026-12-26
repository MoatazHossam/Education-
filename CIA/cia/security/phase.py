"""Pipeline phase: security scanning beyond the per-file text scan done during static analysis.

1. File-name based findings over ALL inventoried files (also binary / excluded ones): key stores,
   private keys, committed .env files, credential files, Terraform state.
2. Dependency advisory matching against the embedded curated list (cia.security.advisories).
3. Optional external tools (gitleaks, semgrep, trivy, syft) - see cia.security.external.
4. Per-project risk summary (Project.risk_json).

Idempotent: only rows created by this phase (scanners below) are deleted before re-running; the
content findings of the static-analysis phase (scanner "cia") are left untouched.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import delete, select, update

from cia.core.constants import Confidence, Severity, Verification
from cia.database.models import Dependency, FileRecord, ImportRecord, Project, SecurityFinding, ToolRun
from cia.security.advisories import CURATED_ON, DISCLAIMER, match_dependency, normalize_name
from cia.security.external import EXTERNAL_SCANNERS, EXTERNAL_TOOLS, LIVE_SCA_SCANNERS, run_external_tools
from cia.security.interproc import analyze_project_taint
from cia.services.context import PipelineContext

FILE_SCANNER = "cia-files"
ADVISORY_SCANNER = "cia-advisories"
APK_SCANNER = "cia-apk"
TAINT_SCANNER = "cia-taint"
PHASE_SCANNERS = (FILE_SCANNER, ADVISORY_SCANNER, APK_SCANNER, TAINT_SCANNER, *EXTERNAL_SCANNERS)
MAX_APKS = 500

SEVERITY_WEIGHT = {Severity.CRITICAL: 10.0, Severity.HIGH: 5.0, Severity.MEDIUM: 2.0, Severity.LOW: 0.5, Severity.INFO: 0.0}
CONFIDENCE_FACTOR = {Confidence.HIGH: 1.0, Confidence.MEDIUM: 0.6, Confidence.LOW: 0.3}
RISK_SCALE = 25.0
NOT_EVIDENCE_OF_SECURITY = (
    "Absence of findings is not evidence of security: CIA performs static pattern matching, optional tool scans and an "
    "embedded advisory lookup; it does not prove that a project is free of vulnerabilities."
)

_KEYSTORE_EXT = {".pfx", ".p12", ".jks", ".keystore", ".kdbx", ".ppk", ".p8", ".bks", ".pkcs12"}
_PRIVATE_KEY_NAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
_CREDENTIAL_NAMES = {
    "credentials", "credentials.json", "credentials.xml", "credentials.yml", "credentials.yaml", ".git-credentials", ".netrc", "_netrc",
    ".pgpass", "secrets.yml", "secrets.yaml", "secrets.json", ".s3cfg", ".boto", ".dockercfg", "client_secret.json",
    "service-account.json", "serviceaccount.json", ".htpasswd", "htpasswd",
}
_ENV_TEMPLATE = re.compile(r"\.(?:example|sample|template|dist|defaults?|tmpl|tpl)$|example|sample|template", re.IGNORECASE)


def _fp(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:32]


def classify_filename(rel_path: str, filename: str, extension: str) -> dict[str, Any] | None:
    """Return a finding template for sensitive file names, or None."""
    low = filename.lower()
    ext = (extension or "").lower()
    if ext in _KEYSTORE_EXT:
        return {"rule_id": "CIA-SEC-FILE-KEYSTORE", "title": f"Key store / credential container committed ({ext})", "severity": Severity.HIGH,
                "confidence": Confidence.MEDIUM, "verification_status": Verification.POTENTIAL, "cwe": "CWE-312",
                "description": "A file type that normally stores private keys or credentials is part of the source tree. Its content was not "
                               "inspected (binary or protected); whether it holds live keys is unknown.",
                "remediation": "Remove it from the repository and history, rotate the contained keys, and store key material in a key vault."}
    if low in _PRIVATE_KEY_NAMES or ext == ".key":
        return {"rule_id": "CIA-SEC-FILE-PRIVATE-KEY", "title": "Private key file committed", "severity": Severity.HIGH,
                "confidence": Confidence.MEDIUM, "verification_status": Verification.POTENTIAL, "cwe": "CWE-321",
                "description": "A file named like a private key is present. Content-based detection reports key material separately when the "
                               "file could be scanned.",
                "remediation": "Remove the key, rotate it and use a secret manager or SSH agent."}
    if (low == ".env" or low.startswith(".env.") or low.endswith(".env")) and not _ENV_TEMPLATE.search(low):
        return {"rule_id": "CIA-SEC-FILE-DOTENV", "title": "Environment file committed to source control", "severity": Severity.MEDIUM,
                "confidence": Confidence.MEDIUM, "verification_status": Verification.HEURISTIC, "cwe": "CWE-538",
                "description": "A .env file is part of the source tree. Such files usually hold environment-specific secrets; concrete secret "
                               "values found in it are reported as separate findings.",
                "remediation": "Commit only a template (.env.example) and keep real .env files out of version control."}
    if low in _CREDENTIAL_NAMES:
        sev = Severity.HIGH
        return {"rule_id": "CIA-SEC-FILE-CREDENTIALS", "title": f"Credential file committed ({filename})", "severity": sev,
                "confidence": Confidence.MEDIUM, "verification_status": Verification.POTENTIAL, "cwe": "CWE-312",
                "description": "A file whose name is used for stored credentials (password files, cloud CLI credentials, git credentials, ...) "
                               "is present.",
                "remediation": "Remove it from the repository and history and rotate any credentials it contains."}
    if low in ("terraform.tfstate", "terraform.tfstate.backup") or low.endswith(".tfstate"):
        return {"rule_id": "CIA-SEC-FILE-TFSTATE", "title": "Terraform state file committed", "severity": Severity.HIGH,
                "confidence": Confidence.HIGH, "verification_status": Verification.POTENTIAL, "cwe": "CWE-312",
                "description": "Terraform state stores resource attributes, often including passwords and keys, in plain text.",
                "remediation": "Use a remote, encrypted state backend and remove state files from the repository."}
    if low in (".bash_history", ".zsh_history", ".psql_history", ".mysql_history"):
        return {"rule_id": "CIA-SEC-FILE-SHELL-HISTORY", "title": "Shell history file committed", "severity": Severity.MEDIUM,
                "confidence": Confidence.MEDIUM, "verification_status": Verification.HEURISTIC, "cwe": "CWE-532",
                "description": "Shell/database client history frequently contains credentials typed on the command line.",
                "remediation": "Remove history files from the repository and review them for secrets."}
    return None


def _filename_findings(ctx: PipelineContext) -> int:
    with ctx.session() as s:
        content_hits = {
            (fid, rid)
            for fid, rid in s.execute(
                select(SecurityFinding.file_id, SecurityFinding.rule_id).where(
                    SecurityFinding.run_id == ctx.run_id, SecurityFinding.scanner == "cia", SecurityFinding.file_id.is_not(None)
                )
            ).all()
        }
        files_with_key_material = {fid for fid, rid in content_hits if rid == "CIA-SEC-SECRET-PRIVATE-KEY"}
        rows = s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.filename, FileRecord.extension, FileRecord.project_id, FileRecord.is_vendor,
                   FileRecord.analysis_status)
            .where(FileRecord.run_id == ctx.run_id)
        ).all()
    out = []
    for fid, rel, filename, ext, pid, is_vendor, status in rows:
        if is_vendor:
            continue
        tpl = classify_filename(rel, filename, ext)
        if tpl is None:
            continue
        if tpl["rule_id"] == "CIA-SEC-FILE-PRIVATE-KEY" and fid in files_with_key_material:
            continue  # content scan already confirmed key material in this file
        meta = {"analysis_status": status}
        out.append({**tpl, "run_id": ctx.run_id, "project_id": pid, "file_id": fid, "path": rel, "line": None, "category": "sensitive_file",
                    "finding_class": "secret", "evidence": f"file present: {rel}", "scanner": FILE_SCANNER,
                    "fingerprint": _fp(tpl["rule_id"], rel), "metadata_json": json.dumps(meta)})
    with ctx.session() as s:
        ctx.bulk_insert(s, SecurityFinding, out)
    return len(out)


def _apk_findings(ctx: PipelineContext) -> int:
    """Inspect every APK of the run without decompiling (cia.android.apk): findings + outputs/android_apks.json."""
    from cia.android.apk import inspect_apk, security_findings, summary_facts
    from cia.android.report import FACTS_FILE
    from cia.core.constants import ExtractionStatus

    with ctx.session() as s:
        rows = s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.project_id)
            .where(FileRecord.run_id == ctx.run_id, FileRecord.extension == ".apk",
                   FileRecord.extraction_status.in_([ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE]))
            .order_by(FileRecord.rel_path)
        ).all()
    out_file = ctx.outputs_dir / FACTS_FILE
    if not rows:
        if out_file.exists():
            out_file.unlink()  # a re-run without APKs must not keep an earlier list
        return 0
    facts_out, finding_rows = [], []
    for fid, rel, pid in rows[:MAX_APKS]:
        ctx.cancel.check()
        facts = inspect_apk(ctx.abs_path(rel), rel, ctx.settings)
        facts_out.append(summary_facts(facts))
        for f in security_findings(facts):
            key = f.pop("key")
            f.setdefault("secret_fingerprint", None)
            meta = {"apk": rel, "member": f["evidence"].split(":", 1)[0]}
            finding_rows.append({**f, "run_id": ctx.run_id, "project_id": pid, "file_id": fid, "scanner": APK_SCANNER,
                                 "fingerprint": _fp(f["rule_id"], rel, key), "metadata_json": json.dumps(meta)})
    out_file.write_text(json.dumps({"apks": facts_out, "inspected": len(facts_out), "found": len(rows)}, indent=1, default=str), encoding="utf-8")
    if len(rows) > MAX_APKS:
        ctx.event("warning", f"{len(rows)} APK files found; only the first {MAX_APKS} were inspected", code="apk_limit")
    with ctx.session() as s:
        ctx.bulk_insert(s, SecurityFinding, finding_rows)
    return len(facts_out)


def _advisory_findings(ctx: PipelineContext) -> int:
    with ctx.session() as s:
        deps = s.execute(
            select(Dependency).where(Dependency.run_id == ctx.run_id, Dependency.ecosystem.in_(["npm", "pypi", "maven", "nuget"]))
        ).scalars().all()
        s.expunge_all()
    out = []
    seen: set[tuple] = set()
    for d in deps:
        for m in match_dependency(d.ecosystem, d.name, d.version_spec, d.resolved_version):
            adv = m.advisory
            key = (d.project_id, adv.id, d.name.lower(), m.version)
            if key in seen:
                continue
            seen.add(key)
            exact = m.exact
            sev = adv.severity
            if not exact:
                sev = {Severity.CRITICAL: Severity.HIGH, Severity.HIGH: Severity.MEDIUM, Severity.MEDIUM: Severity.LOW}.get(sev, sev)
            version_note = (f"resolved/pinned version {m.version}" if exact else
                            f"declared range '{d.version_spec}' allows {m.version} (lower bound); the installed version is unknown (no lockfile)")
            desc = (f"{adv.summary} Affected component: {d.name} ({version_note}). Advisory: {adv.id}"
                    + (f" (also {', '.join(adv.aliases)})" if adv.aliases else "") + f". {DISCLAIMER}")
            out.append({
                "run_id": ctx.run_id, "project_id": d.project_id, "file_id": d.manifest_file_id, "path": d.manifest_path, "line": d.line,
                "rule_id": f"CIA-ADV-{adv.id}", "category": "malicious_package" if adv.kind == "malicious" else "vulnerable_dependency",
                "finding_class": "dependency", "severity": sev, "confidence": Confidence.HIGH if exact else Confidence.LOW,
                "verification_status": Verification.POTENTIAL if exact else Verification.HEURISTIC,
                "title": f"{d.name} {m.version}: {adv.title}"[:300], "description": desc[:3000],
                "evidence": f"{d.manifest_path}: {d.name} {d.version_spec or ''}{' -> ' + d.resolved_version if d.resolved_version else ''}".strip()[:300],
                "remediation": (f"Upgrade {d.name} to {adv.fixed_in} or later." if adv.fixed_in else
                                "Remove or replace this package; no fixed version exists." if adv.all_versions else
                                f"Remove the affected version of {d.name} and verify the integrity of systems that installed it."),
                "scanner": ADVISORY_SCANNER, "cwe": None, "fingerprint": _fp(adv.id, d.project_id, d.name, m.version),
                "metadata_json": json.dumps({"advisory": adv.id, "aliases": list(adv.aliases), "curated_on": CURATED_ON, "exact_version": exact,
                                             "ecosystem": d.ecosystem, "package": normalize_name(d.ecosystem, d.name)}),
            })
    with ctx.session() as s:
        ctx.bulk_insert(s, SecurityFinding, out)
    return len(out)


def _vuln_ids(meta: dict[str, Any]) -> set[str]:
    """All advisory identifiers (CVE/GHSA/PYSEC/...) a dependency finding carries, upper-cased."""
    ids: set[str] = set()
    v = meta.get("ids")
    if isinstance(v, list):
        ids |= {str(x).upper() for x in v}
    v = meta.get("aliases")
    if isinstance(v, list):
        ids |= {str(x).upper() for x in v}
    for k in ("vulnerability_id", "advisory"):
        if meta.get(k):
            ids.add(str(meta[k]).upper())
    return ids


def live_sca_scanners_ok(tool_status: dict[str, str]) -> list[str]:
    return sorted(t for t in LIVE_SCA_SCANNERS if tool_status.get(t) == "ok")


def curated_superseded_by_live(curated: list[tuple[int, str, set[str]]], live: dict[str, set[str]]) -> list[int]:
    """Ids of curated-advisory findings a live scanner already reported (same package, overlapping ids)."""
    return [fid for fid, pkg, ids in curated if pkg and ids & live.get(pkg, set())]


def _dedup_sca(ctx: PipelineContext) -> int:
    """When a live-database scanner ran, drop curated-advisory dependency findings it already covers.

    The curated embedded list is a best-effort offline fallback; a live scanner (osv-scanner/trivy) with
    a real vulnerability database supersedes it for any package+advisory it reports. Curated matches the
    live scanner did NOT report are kept (they still add value).
    """
    with ctx.session() as s:
        ok = {t for t, st in s.execute(
            select(ToolRun.tool, ToolRun.status).where(ToolRun.run_id == ctx.run_id, ToolRun.status == "ok")
        ).all()}
        if not (set(LIVE_SCA_SCANNERS) & ok):
            return 0
        rows = s.execute(
            select(SecurityFinding.id, SecurityFinding.scanner, SecurityFinding.metadata_json)
            .where(SecurityFinding.run_id == ctx.run_id, SecurityFinding.finding_class == "dependency")
        ).all()
        live: dict[str, set[str]] = defaultdict(set)
        curated: list[tuple[int, str, set[str]]] = []
        for fid, scanner, meta_json in rows:
            meta = json.loads(meta_json) if meta_json else {}
            pkg = str(meta.get("package") or "").lower()
            ids = _vuln_ids(meta)
            if scanner in LIVE_SCA_SCANNERS and pkg:
                live[pkg] |= ids
            elif scanner == ADVISORY_SCANNER:
                curated.append((fid, pkg, ids))
        drop = curated_superseded_by_live(curated, live)
        if drop:
            s.execute(delete(SecurityFinding).where(SecurityFinding.id.in_(drop)))
        return len(drop)


def plan_calibration(findings: list[dict[str, Any]], is_recreatable) -> tuple[dict[int, dict[str, Any]], list[int]]:
    """Decide how to merge findings that several scanners report at the same place (pure, testable).

    findings: dicts with id, scanner, path, line, cwe, severity, confidence. A group is the findings that
    share (path, line, cwe). When at least two *distinct* scanners corroborate a group, one survivor is kept
    (preferring a finding whose scanner is not re-created by the security phase, i.e. the static 'cia' scan,
    so deletions stay idempotent), calibrated to the group's max severity and high confidence; the remaining
    re-creatable duplicates are dropped. Returns ({survivor_id: calibration}, [ids to delete]).
    """
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for f in findings:
        if f.get("path") and f.get("line") and f.get("cwe"):
            groups[(f["path"], f["line"], f["cwe"])].append(f)
    updates: dict[int, dict[str, Any]] = {}
    deletes: list[int] = []
    for members in groups.values():
        scanners = sorted({m["scanner"] for m in members})
        if len(members) < 2 or len(scanners) < 2:
            continue
        survivor = sorted(members, key=lambda m: (is_recreatable(m["scanner"]), m["id"]))[0]
        max_sev = max(members, key=lambda m: SEVERITY_WEIGHT.get(m["severity"], 0.0))["severity"]
        updates[survivor["id"]] = {"severity": max_sev, "confidence": Confidence.HIGH,
                                   "corroborated_by": scanners, "merged_count": len(members)}
        deletes += [m["id"] for m in members if m["id"] != survivor["id"] and is_recreatable(m["scanner"])]
    return updates, deletes


def _calibrate_findings(ctx: PipelineContext) -> int:
    """Merge cross-scanner duplicates into one calibrated finding. Returns the number of rows removed."""
    with ctx.session() as s:
        rows = s.execute(
            select(SecurityFinding.id, SecurityFinding.scanner, SecurityFinding.path, SecurityFinding.line,
                   SecurityFinding.cwe, SecurityFinding.severity, SecurityFinding.confidence, SecurityFinding.metadata_json)
            .where(SecurityFinding.run_id == ctx.run_id)
        ).all()
        findings = [{"id": r[0], "scanner": r[1], "path": r[2], "line": r[3], "cwe": r[4],
                     "severity": r[5], "confidence": r[6]} for r in rows]
        meta_by_id = {r[0]: r[7] for r in rows}
        updates, deletes = plan_calibration(findings, lambda sc: sc in PHASE_SCANNERS)
        for fid, cal in updates.items():
            meta = json.loads(meta_by_id[fid]) if meta_by_id.get(fid) else {}
            meta["corroborated_by"] = cal["corroborated_by"]
            meta["merged_count"] = cal["merged_count"]
            s.execute(update(SecurityFinding).where(SecurityFinding.id == fid).values(
                severity=cal["severity"], confidence=cal["confidence"], metadata_json=json.dumps(meta)))
        if deletes:
            s.execute(delete(SecurityFinding).where(SecurityFinding.id.in_(deletes)))
    return len(deletes)


# ---- P3-1: reachability filtering for dependency-vulnerability findings --------------------------
# Package name -> imported top-level module for cases where they differ (PyPI).
_PYPI_IMPORT_ALIASES = {
    "pyyaml": "yaml", "beautifulsoup4": "bs4", "pillow": "pil", "scikit-learn": "sklearn",
    "scikit-image": "skimage", "python-dateutil": "dateutil", "pyjwt": "jwt", "opencv-python": "cv2",
    "msgpack-python": "msgpack", "protobuf": "google", "mysqlclient": "mysqldb", "psycopg2-binary": "psycopg2",
    "python-jose": "jose", "pycryptodome": "crypto", "pymongo": "pymongo", "websocket-client": "websocket",
}
_REACHABILITY_ECOSYSTEMS = ("pypi", "npm")
_CONF_DOWNRANK = {Confidence.HIGH: Confidence.MEDIUM, Confidence.MEDIUM: Confidence.LOW, Confidence.LOW: Confidence.LOW}


def _module_candidates(ecosystem: str, name: str) -> set[str]:
    n = (name or "").strip().lower()
    if not n:
        return set()
    if ecosystem == "npm":
        return {n}  # npm module specifier == package name (incl. @scope/name)
    cands = {n, n.replace("-", "_"), n.replace("-", "").replace("_", ""), n.replace(".", "_")}
    if n.startswith("python-"):
        cands.add(n[len("python-"):])
    alias = _PYPI_IMPORT_ALIASES.get(n)
    if alias:
        cands.add(alias)
    return {c for c in cands if c}


def _top_module(module: str) -> str:
    """Top-level import target of a module string ('requests.adapters'->'requests', 'lodash/fp'->'lodash')."""
    m = (module or "").strip().lower().replace("\\", "/")
    if m.startswith("@"):  # npm scoped package: @scope/name/sub -> @scope/name
        parts = m.split("/")
        return "/".join(parts[:2])
    return m.split("/")[0].split(".")[0]


def _declared_unused(ecosystem: str, package: str, imported: set[str]) -> bool:
    """True if none of the package's import names appear among the project's imports (never on empty imports)."""
    if not imported:
        return False
    return not (_module_candidates(ecosystem, package) & imported)


def _reachability_filter(ctx: PipelineContext) -> int:
    """Down-rank dependency-vuln findings for DIRECT deps a project declares but never imports.

    Only pypi/npm (where package->module mapping is tractable); only when the project records imports;
    confidence is lowered one notch and the finding is tagged, never dropped and never re-severitised
    (dynamic imports mean "unused" is uncertain). Returns the number of findings down-ranked.
    """
    with ctx.session() as s:
        direct: dict[int | None, dict[str, str]] = defaultdict(dict)  # project_id -> {normalized_name: ecosystem}
        for eco, name, pid in s.execute(
            select(Dependency.ecosystem, Dependency.name, Dependency.project_id)
            .where(Dependency.run_id == ctx.run_id, Dependency.is_direct.is_(True), Dependency.ecosystem.in_(_REACHABILITY_ECOSYSTEMS))
        ).all():
            direct[pid][normalize_name(eco, name)] = eco
        imported: dict[int | None, set[str]] = defaultdict(set)
        for module, pid, rel in s.execute(
            select(ImportRecord.module, ImportRecord.project_id, ImportRecord.is_relative).where(ImportRecord.run_id == ctx.run_id)
        ).all():
            if not rel and module:
                imported[pid].add(_top_module(module))
        rows = s.execute(
            select(SecurityFinding.id, SecurityFinding.project_id, SecurityFinding.confidence,
                   SecurityFinding.description, SecurityFinding.metadata_json)
            .where(SecurityFinding.run_id == ctx.run_id, SecurityFinding.finding_class == "dependency")
        ).all()
        n = 0
        for fid, pid, confidence, description, meta_json in rows:
            meta = json.loads(meta_json) if meta_json else {}
            pkg = str(meta.get("package") or "").strip()
            if not pkg or pid not in imported or not imported[pid]:
                continue
            proj_direct = direct.get(pid, {})
            eco = next((proj_direct[k] for k in (normalize_name("pypi", pkg), normalize_name("npm", pkg), pkg.lower()) if k in proj_direct), None)
            if eco is None:  # not a direct dependency we can map (e.g. transitive, or other ecosystem)
                continue
            if not _declared_unused(eco, pkg, imported[pid]):
                continue
            meta["reachability"] = "declared_not_imported"
            note = (" Reachability: this is a direct dependency, but the project's code does not appear to import it "
                    "(no matching import found) - it may be unused, so confidence was lowered. Dynamic imports are not "
                    "detected, so verify before dismissing.")
            s.execute(update(SecurityFinding).where(SecurityFinding.id == fid).values(
                confidence=_CONF_DOWNRANK.get(confidence, confidence),
                description=(description or "") + note, metadata_json=json.dumps(meta)))
            n += 1
    return n


# ---- P3-2: interprocedural / cross-file Python taint -------------------------------------------
def _interproc_taint(ctx: PipelineContext) -> int:
    """Whole-program (per project) Python taint: request input reaching an injection sink across calls.

    Reads each non-vendor, non-generated Python file of a project (read-only AST; nothing executed) and
    runs ``analyze_project_taint``. Findings sit under the ``cia-taint`` scanner, so a re-run of the
    security phase deletes and re-creates them idempotently. The per-function pass (scanner ``cia``,
    rule ``CIA-TAINT-*``) still runs during static analysis; this pass adds only the cross-function
    flows (rules ``CIA-TAINT-IP-*``) that the per-function pass cannot see.
    """
    if not getattr(ctx.settings.analysis, "interprocedural_taint", True):
        return 0
    with ctx.session() as s:
        rows = s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.project_id)
            .where(FileRecord.run_id == ctx.run_id, FileRecord.language == "Python",
                   FileRecord.is_vendor.is_(False), FileRecord.is_generated.is_(False))
            .order_by(FileRecord.rel_path)
        ).all()
    if not rows:
        return 0
    by_proj: dict[int | None, list[tuple[int, str]]] = defaultdict(list)
    for fid, rel, pid in rows:
        by_proj[pid].append((fid, rel))
    max_files = int(getattr(ctx.settings.analysis, "interproc_max_files", 2000))
    max_bytes = int(getattr(ctx.settings.analysis, "max_source_file_bytes", 2 * 1024 * 1024))
    out: list[dict[str, Any]] = []
    for pid, items in by_proj.items():
        ctx.cancel.check()
        files: dict[str, str] = {}
        fid_by_path: dict[str, int] = {}
        for fid, rel in items[:max_files]:
            try:
                p = ctx.abs_path(rel)
                if p.stat().st_size > max_bytes:
                    continue
                files[rel] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            fid_by_path[rel] = fid
        if not files:
            continue
        for f in analyze_project_taint(files):
            meta = {"analysis": "interprocedural_taint", "basis": "cross_function_data_flow", "flow_kind": f.kind,
                    "sink_location": f"{f.callee_path}:{f.callee_line}", "callee": f.callee_qual}
            out.append({
                "run_id": ctx.run_id, "project_id": pid, "file_id": fid_by_path.get(f.path), "path": f.path, "line": f.line,
                "rule_id": f.rule_id, "category": f.category, "finding_class": "vulnerability",
                "severity": f.severity, "confidence": f.confidence, "verification_status": Verification.POTENTIAL,
                "title": f.title[:300], "description": f.description[:3000], "evidence": f.evidence,
                "remediation": ("Use parameterised queries, pass command arguments as a list without a shell, or avoid "
                                "dynamic evaluation; validate and sanitise request input at the trust boundary."),
                "scanner": TAINT_SCANNER, "cwe": f.cwe,
                "fingerprint": _fp(f.rule_id, f.path, f.line, f.callee_qual), "metadata_json": json.dumps(meta)})
    with ctx.session() as s:
        ctx.bulk_insert(s, SecurityFinding, out)
    return len(out)


def _regex_project_taint(ctx: PipelineContext) -> int:
    """Cross-**file** taint for the regex engines (Java, JS/TS and C#), the project-level counterpart to the
    same-file pass that runs per file in ``scan_text``. Only flows that cross a file boundary are reported here,
    so same-file findings are not duplicated. Scanner ``cia-taint`` => idempotent on re-run.

    JS and TS are analysed together as one language group so a value can cross a ``.js`` <-> ``.ts`` boundary.
    """
    if not getattr(ctx.settings.analysis, "interprocedural_taint", True):
        return 0
    from cia.security.taint_project import analyze_csharp_project, analyze_java_project, analyze_js_project

    # (languages analysed together) -> analyzer
    groups: list[tuple[tuple[str, ...], Any]] = [
        (("Java",), analyze_java_project),
        (("JavaScript", "TypeScript"), analyze_js_project),
        (("C#",), analyze_csharp_project),
    ]
    max_files = int(getattr(ctx.settings.analysis, "interproc_max_files", 2000))
    max_bytes = int(getattr(ctx.settings.analysis, "max_source_file_bytes", 2 * 1024 * 1024))
    total = 0
    for languages, analyze in groups:
        with ctx.session() as s:
            rows = s.execute(
                select(FileRecord.id, FileRecord.rel_path, FileRecord.project_id)
                .where(FileRecord.run_id == ctx.run_id, FileRecord.language.in_(languages),
                       FileRecord.is_vendor.is_(False), FileRecord.is_generated.is_(False))
                .order_by(FileRecord.rel_path)
            ).all()
        if not rows:
            continue
        by_proj: dict[int | None, list[tuple[int, str]]] = defaultdict(list)
        for fid, rel, pid in rows:
            by_proj[pid].append((fid, rel))
        out: list[dict[str, Any]] = []
        for pid, items in by_proj.items():
            ctx.cancel.check()
            files: dict[str, str] = {}
            fid_by_path: dict[str, int] = {}
            for fid, rel in items[:max_files]:
                try:
                    p = ctx.abs_path(rel)
                    if p.stat().st_size > max_bytes:
                        continue
                    files[rel] = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                fid_by_path[rel] = fid
            if not files:
                continue
            for f in analyze(files):
                meta = dict(f.metadata)
                out.append({
                    "run_id": ctx.run_id, "project_id": pid, "file_id": fid_by_path.get(f.path), "path": f.path,
                    "line": f.line, "rule_id": f.rule_id, "category": f.category, "finding_class": "vulnerability",
                    "severity": f.severity, "confidence": f.confidence, "verification_status": f.verification,
                    "title": f.title[:300], "description": f.description[:3000], "evidence": f.evidence,
                    "remediation": f.remediation, "scanner": TAINT_SCANNER, "cwe": f.cwe,
                    "fingerprint": _fp(f.rule_id, f.path, f.line, meta.get("callee", "")), "metadata_json": json.dumps(meta)})
        if out:
            with ctx.session() as s:
                ctx.bulk_insert(s, SecurityFinding, out)
            total += len(out)
    return total


def risk_summary(findings: list[tuple[str, str, str, str, str]]) -> dict[str, Any]:
    """findings: list of (severity, confidence, verification_status, finding_class, rule_id)."""
    sev = Counter(f[0] for f in findings)
    conf = Counter(f[1] for f in findings)
    ver = Counter(f[2] for f in findings)
    cls = Counter(f[3] for f in findings)
    rules = Counter(f[4] for f in findings)
    raw = sum(SEVERITY_WEIGHT.get(f[0], 0.0) * CONFIDENCE_FACTOR.get(f[1], 0.3) for f in findings)
    index = round(100.0 * (1.0 - math.exp(-raw / RISK_SCALE)), 1)
    return {
        "total_findings": len(findings),
        "by_severity": {k: sev.get(k, 0) for k in Severity.ORDER},
        "by_confidence": dict(conf),
        "by_verification": dict(ver),
        "by_class": dict(cls),
        "top_rules": rules.most_common(5),
        "security_risk_index": index,
        "risk_index_basis": "heuristic",
        "risk_index_formula": (
            "raw = sum(severity_weight x confidence_factor) with severity weights critical=10, high=5, medium=2, low=0.5, info=0 and "
            f"confidence factors high=1.0, medium=0.6, low=0.3; index = 100 x (1 - exp(-raw / {RISK_SCALE:g})), 0-100"
        ),
        "risk_index_inputs": {"raw_score": round(raw, 2)},
        "statement": NOT_EVIDENCE_OF_SECURITY,
    }


def risk_band(index: float, has_critical: bool) -> str:
    """A coarse, explainable band for the 0-100 risk index. Any critical finding forces 'critical'."""
    if has_critical:
        return "critical"
    if index >= 50:
        return "high"
    if index >= 20:
        return "medium"
    return "low"


def portfolio_risk(findings: list[tuple[str, str, str, str, str]], projects_at_risk: int = 0) -> dict[str, Any]:
    """Portfolio-level security risk score: the same heuristic as ``risk_summary`` applied across every security
    finding in the run (not per project). Deterministic and formula-based — not a prediction and not evidence of
    security. ``findings`` are (severity, confidence, verification_status, finding_class, rule_id) tuples."""
    rs = risk_summary(findings)
    idx = rs["security_risk_index"]
    has_critical = rs["by_severity"].get("critical", 0) > 0
    return {
        "portfolio_risk_index": idx,
        "band": risk_band(idx, has_critical),
        "basis": "heuristic",
        "formula": rs["risk_index_formula"],
        "total_findings": rs["total_findings"],
        "by_severity": rs["by_severity"],
        "projects_at_risk": projects_at_risk,
        "raw_score": rs["risk_index_inputs"]["raw_score"],
        "statement": NOT_EVIDENCE_OF_SECURITY,
    }


def _project_risk(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        rows = s.execute(
            select(SecurityFinding.project_id, SecurityFinding.severity, SecurityFinding.confidence, SecurityFinding.verification_status,
                   SecurityFinding.finding_class, SecurityFinding.rule_id).where(SecurityFinding.run_id == ctx.run_id)
        ).all()
        pids = [p for (p,) in s.execute(select(Project.id).where(Project.run_id == ctx.run_id)).all()]
        tools = {t: st for t, st in s.execute(select(ToolRun.tool, ToolRun.status).where(ToolRun.run_id == ctx.run_id)).all()}
    per: dict[int | None, list] = defaultdict(list)
    for pid, *rest in rows:
        if rest[4] == "CIA-SEC-SCAN-LIMITED":
            continue
        per[pid].append(tuple(rest))
    live_sca = live_sca_scanners_ok(tools)
    coverage_note = {
        "external_tools": {t: tools.get(t, "not run") for t in EXTERNAL_TOOLS},
        "dependency_vulnerability_scan": (
            f"live vulnerability-database scan via {', '.join(live_sca)}; embedded curated list (curated {CURATED_ON}) "
            "kept as an offline fallback for packages the scanner did not report"
            if live_sca else
            f"embedded curated list only (curated {CURATED_ON}); this is NOT a vulnerability database - no live SCA "
            "scanner (osv-scanner/trivy) ran, so install one for real dependency vulnerability coverage"
        ),
        "advisory_list": f"embedded list curated {CURATED_ON} (not a vulnerability database)",
    }
    with ctx.session() as s:
        for pid in pids:
            summary = risk_summary(per.get(pid, []))
            summary["scan_coverage"] = coverage_note
            s.execute(update(Project).where(Project.id == pid).values(risk_json=json.dumps(summary)))


def run_security_scan(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        s.execute(delete(SecurityFinding).where(SecurityFinding.run_id == ctx.run_id, SecurityFinding.scanner.in_(PHASE_SCANNERS)))
        s.execute(delete(ToolRun).where(ToolRun.run_id == ctx.run_id, ToolRun.tool.in_(EXTERNAL_TOOLS)))
    ctx.progress(total=5, done=0, message="file-name checks", force=True)
    n_files = _filename_findings(ctx)
    ctx.cancel.check()
    ctx.progress(done=1, message="Android packages (APK)", force=True)
    n_apk = _apk_findings(ctx)
    ctx.cancel.check()
    ctx.progress(done=2, message="dependency advisories", force=True)
    n_adv = _advisory_findings(ctx)
    ctx.cancel.check()
    ctx.progress(done=3, message="external tools", force=True)
    statuses = run_external_tools(ctx)
    ctx.cancel.check()
    n_dedup = _dedup_sca(ctx)
    n_taint = _interproc_taint(ctx)
    n_taint += _regex_project_taint(ctx)  # cross-file Java + JS/TS taint
    ctx.cancel.check()
    n_merged = _calibrate_findings(ctx)
    n_unused = _reachability_filter(ctx)
    ctx.progress(done=4, message="risk summaries", force=True)
    _project_risk(ctx)
    ran = [t for t, st in statuses.items() if st == "ok"]
    live = live_sca_scanners_ok(statuses)
    dedup_note = f"; {n_dedup} curated advisory match(es) superseded by {', '.join(live)}" if n_dedup else ""
    taint_note = f"; {n_taint} interprocedural taint finding(s)" if n_taint else ""
    merge_note = f"; {n_merged} cross-tool duplicate(s) merged" if n_merged else ""
    unused_note = f"; {n_unused} down-ranked as declared-but-not-imported" if n_unused else ""
    ctx.progress(done=5, message=f"{n_files} sensitive-file findings, {n_apk} APK(s) inspected, {n_adv} advisory matches{dedup_note}{taint_note}{merge_note}{unused_note}; "
                 f"external tools run: {', '.join(ran) or 'none'}", force=True)
