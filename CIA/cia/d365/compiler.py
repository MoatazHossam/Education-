"""Optional integration with Microsoft D365 F&O build tooling (xppc / Best Practice).

Policy:
  * Tooling is only *located* (configured paths, then well-known development-VM locations). CIA never
    downloads, installs or registers Microsoft tools.
  * The compiler is executed ONLY when ``d365.allow_compiler_runs: true`` is set explicitly AND the tooling
    is found. The command compiles into a CIA-owned output folder of the run workspace.
  * Database synchronisation, deployment, package deployment and other destructive operations are never
    executed.
  * When tooling is missing, CIA records the limitation; it never simulates a successful compilation.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as DET

COMMON_XPPC = [
    "K:/AosService/PackagesLocalDirectory/bin/xppc.exe",
    "C:/AosService/PackagesLocalDirectory/bin/xppc.exe",
    "J:/AosService/PackagesLocalDirectory/bin/xppc.exe",
    "C:/AOSService/PackagesLocalDirectory/bin/xppc.exe",
]
FORBIDDEN_ARGS = ("sync", "deploy", "dbsync", "syncengine", "deploypackage", "-publish")


def detect_d365_tooling(settings) -> dict[str, Any]:
    st = settings.d365
    candidates = [st.xppc_path] if st.xppc_path else []
    if st.packages_dir:
        candidates.append(str(Path(st.packages_dir) / "bin" / "xppc.exe"))
    candidates += COMMON_XPPC
    xppc = next((c for c in candidates if c and Path(c).is_file()), None)
    pkg_dir = st.packages_dir or (str(Path(xppc).parent.parent) if xppc else "")
    out: dict[str, Any] = {"xppc": xppc, "version": None, "packages_dir": pkg_dir or None,
                           "reference_packages_dir": st.reference_packages_dir or None,
                           "build_tools_path": st.build_tools_path or None,
                           "allowed": bool(st.allow_compiler_runs)}
    if xppc:
        out["version"] = _file_version(Path(xppc))
        out["note"] = "X++ compiler found" + ("" if st.allow_compiler_runs else "; execution not authorised (d365.allow_compiler_runs: false)")
    else:
        out["note"] = ("Microsoft X++ compiler (xppc.exe) not found in configured or standard locations; "
                       "set d365.xppc_path / d365.packages_dir on a D365 development machine to enable compiler diagnostics")
    return out


def _file_version(path: Path) -> str | None:
    try:
        st = path.stat()
        return f"xppc.exe ({st.st_size} bytes, sha256 {hashlib.sha256(path.read_bytes()).hexdigest()[:12]})"
    except OSError:
        return None


def build_command(tooling: dict[str, Any], package: str, out_dir: Path, settings) -> list[str]:
    """xppc command for ONE package: compile + best practice log into CIA's output folder."""
    st = settings.d365
    metadata = tooling.get("packages_dir") or st.packages_dir
    ref = st.reference_packages_dir or metadata
    cmd = [
        tooling["xppc"],
        f"-metadata={metadata}",
        f"-modelmodule={package}",
        f"-output={out_dir / 'bin'}",
        f"-referenceFolder={ref}",
        f"-log={out_dir / (package + '.compile.log')}",
        f"-xmlLog={out_dir / (package + '.compile.xml')}",
    ]
    for a in cmd:
        if any(f in a.lower() for f in FORBIDDEN_ARGS):
            raise ValueError(f"refusing forbidden compiler argument: {a}")
    return cmd


def run_compiler(ctx, tooling: dict[str, Any], models: list[dict[str, Any]]) -> dict[str, Any]:
    """Execute xppc for each custom package (explicitly authorised only). Returns diagnostics rows."""
    settings = ctx.settings
    if not settings.d365.allow_compiler_runs or not tooling.get("xppc"):
        return {"status": "skipped", "diagnostics": [], "note": "not authorised or not available"}
    out_root = ctx.outputs_dir / "d365_compiler"
    out_root.mkdir(parents=True, exist_ok=True)
    packages = sorted({m["package"] for m in models if m.get("package")})
    rows: list[dict[str, Any]] = []
    status = "ok"
    commands = []
    t0 = time.monotonic()
    last_exit = None
    for pkg in packages:
        out_dir = out_root / pkg
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = build_command(tooling, pkg, out_dir, settings)
        commands.append(" ".join(cmd))
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True, timeout=settings.d365.compiler_timeout_seconds,
                                stdin=subprocess.DEVNULL, cwd=str(out_dir))
            last_exit = cp.returncode
            (out_dir / "stdout.txt").write_text(cp.stdout or "", encoding="utf-8")
            (out_dir / "stderr.txt").write_text(cp.stderr or "", encoding="utf-8")
        except subprocess.TimeoutExpired:
            status = "timeout"
            continue
        except OSError as exc:
            return {"status": "failed", "diagnostics": rows, "error": str(exc), "command": "; ".join(commands)}
        xml_log = out_dir / f"{pkg}.compile.xml"
        if xml_log.exists():
            rows.extend(parse_compiler_xml(ctx.run_id, xml_log.read_text(encoding="utf-8", errors="replace"), pkg))
        else:
            log = out_dir / f"{pkg}.compile.log"
            if log.exists():
                rows.extend(parse_compiler_log(ctx.run_id, log.read_text(encoding="utf-8", errors="replace"), pkg))
    return {"status": status, "diagnostics": rows, "command": "; ".join(commands)[:4000], "duration": time.monotonic() - t0,
            "exit_code": last_exit, "output": str(out_root), "note": "Microsoft compiler executed (explicitly authorised)"}


def _diag(run_id: str, pkg: str, source: str, rule: str, severity: str, message: str, path: str | None, line: int | None,
          artifact_type: str | None, artifact: str | None) -> dict[str, Any]:
    return {"run_id": run_id, "project_id": None, "package_name": pkg, "model_name": None, "artifact_type": artifact_type,
            "artifact_name": artifact, "path": path, "line": line, "rule_id": rule, "category": "compiler" if source == "ms_compiler" else "best_practice",
            "severity": severity, "source": source, "classification": "confirmed_metadata_issue" if source == "ms_compiler" and severity in ("critical", "high") else "observation",
            "message": message[:2000], "evidence": None, "remediation": "See the Microsoft diagnostic documentation for this code.",
            "fingerprint": hashlib.sha256(f"{source}|{rule}|{path}|{line}|{message}".encode()).hexdigest()[:32], "metadata_json": json.dumps({"tool": "xppc"})}


_SEV = {"error": "high", "warning": "medium", "info": "info", "informational": "info", "bestpractice": "low"}


def parse_compiler_xml(run_id: str, text: str, pkg: str) -> list[dict[str, Any]]:
    """Parse an xppc XML log (element names vary by version; matched case-insensitively)."""
    try:
        root = DET.fromstring(text.encode("utf-8"))
    except Exception:
        return parse_compiler_log(run_id, text, pkg)
    rows = []
    for el in root.iter():
        tag = el.tag.split("}")[-1].lower() if isinstance(el.tag, str) else ""
        if tag not in ("diagnostic", "error", "warning", "message", "bestpracticediagnostic"):
            continue
        if not list(el) and not el.attrib:
            continue  # a field of a diagnostic (e.g. <Message>text</Message>), not a diagnostic itself
        vals = {c.tag.split("}")[-1].lower(): (c.text or "").strip() for c in list(el)}
        vals.update({k.lower(): v for k, v in el.attrib.items()})
        msg = vals.get("message") or vals.get("text") or (el.text or "").strip()
        if not msg:
            continue
        sev_raw = (vals.get("severity") or tag).lower()
        is_bp = "bp" in (vals.get("diagnostictype", "") + vals.get("code", "")).lower() or "bestpractice" in tag
        rows.append(_diag(run_id, pkg, "ms_best_practice" if is_bp else "ms_compiler", vals.get("code") or vals.get("id") or tag.upper(),
                          _SEV.get(sev_raw, "medium"), msg, vals.get("path") or vals.get("file") or vals.get("elementpath"),
                          int(vals["line"]) if (vals.get("line") or "").isdigit() else None, vals.get("elementtype"), vals.get("elementname")))
    return rows


_LOG_RE = re.compile(r"^(?P<path>[^()\n]+?)\((?P<line>\d+)(?:,\d+)?\)\s*:\s*(?P<sev>error|warning|info)\s*(?P<code>[A-Za-z]*\d*)\s*:\s*(?P<msg>.+)$", re.I)


def parse_compiler_log(run_id: str, text: str, pkg: str) -> list[dict[str, Any]]:
    rows = []
    for line in text.splitlines():
        m = _LOG_RE.match(line.strip())
        if not m:
            continue
        code = m.group("code") or m.group("sev").upper()
        src = "ms_best_practice" if code.upper().startswith("BP") else "ms_compiler"
        rows.append(_diag(run_id, pkg, src, code, _SEV.get(m.group("sev").lower(), "medium"), m.group("msg"), m.group("path").strip(),
                          int(m.group("line")), None, None))
    return rows
