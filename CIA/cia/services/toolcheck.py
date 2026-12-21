"""Discovery and safe invocation of optional external tools.

Rules:
* Tools are only *found* (PATH or ``tools.paths``); CIA never downloads or installs anything.
* Commands run without a shell, with a timeout, with output captured to files in the run workspace.
* Tools are configured so that they do not execute code from the analysed projects (see each runner).
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cia.core.config import CIASettings

VERSION_ARGS: dict[str, list[str]] = {
    "ruff": ["--version"],
    "eslint": ["--version"],
    "semgrep": ["--version"],
    "gitleaks": ["version"],
    "trivy": ["--version"],
    "osv-scanner": ["--version"],
    "checkov": ["--version"],
    "syft": ["version"],
    "pylint": ["--version"],
    "radon": [],  # python library, version via importlib.metadata
    "git": ["--version"],
    "xppc": [],
}
OPTIONAL_TOOLS = ["ruff", "eslint", "pylint", "radon", "semgrep", "gitleaks", "trivy", "osv-scanner", "checkov", "syft"]


@dataclass
class ToolResult:
    tool: str
    status: str  # ok|failed|timeout|missing
    exit_code: int | None
    duration: float
    stdout_path: Path | None
    stderr_tail: str
    command: str


def find_tool(name: str, settings: CIASettings) -> str | None:
    explicit = settings.tools.paths.get(name)
    if explicit:
        return explicit if Path(explicit).exists() else None
    found = shutil.which(name)
    if found:
        return found
    # Tools installed into CIA's own virtual environment (e.g. pip install ruff semgrep).
    scripts = Path(sys.executable).parent
    for cand in _tool_candidates(name, os.name == "nt"):
        p = scripts / cand
        if p.exists():
            return str(p)
    return None


def _tool_candidates(name: str, windows: bool) -> list[str]:
    """Filenames to probe in the venv's scripts dir, most-preferred first. On Windows a pip console script
    exists both as ``name.exe`` (a real launcher) and as an extension-less ``name`` (a plain Python
    entry-point script); the extension-less one cannot be executed directly - running it raises
    "[WinError 193] %1 is not a valid Win32 application" - so the executable forms must come first."""
    if windows:
        return [f"{name}.exe", f"{name}.cmd", f"{name}.bat", name]
    return [name, f"{name}.exe", f"{name}.cmd"]


def _pick_version(name: str, text: str) -> str | None:
    """Reduce a tool's version output to a single version string.

    Most tools print the version on the first line, but some print a multi-line block
    whose first line is the product name, not the version - e.g. ``syft version`` prints
    ``Application: syft`` then ``Version: 1.0.1``. For those, take the ``Version:`` line.
    """
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    if not lines:
        return None
    if name == "syft":
        for ln in lines:
            if ln.lower().startswith("version:"):
                val = ln.split(":", 1)[1].strip()
                if val:
                    return val[:120]
    return lines[0][:120]


def tool_version(name: str, path: str | None) -> str | None:
    if name == "radon":
        try:
            from importlib.metadata import version

            return version("radon")
        except Exception:
            return None
    if not path:
        return None
    args = VERSION_ARGS.get(name, ["--version"])
    if not args:
        return None
    try:
        cp = subprocess.run([path, *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, env=safe_env())
        return _pick_version(name, cp.stdout or cp.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        return None


def safe_env() -> dict[str, str]:
    """Environment for external tools: no proxies to user code, telemetry off, no git hooks/fsmonitor."""
    env = dict(os.environ)
    env.update(
        {
            "SEMGREP_SEND_METRICS": "off",
            "SEMGREP_ENABLE_VERSION_CHECK": "0",
            "TRIVY_NO_PROGRESS": "true",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        env.pop(k, None)
    return env


def run_tool(tool: str, cmd: list[str], out_dir: Path, timeout: int, cwd: Path | None = None, tag: str = "",
             extra_env: dict[str, str] | None = None) -> ToolResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = out_dir / f"{tool}{('-' + tag) if tag else ''}.out"
    err_path = out_dir / f"{tool}{('-' + tag) if tag else ''}.err"
    t0 = time.monotonic()
    printable = " ".join(cmd)
    try:
        with open(stdout_path, "wb") as so, open(err_path, "wb") as se:
            env = safe_env()
            if extra_env:
                env.update(extra_env)
            cp = subprocess.run(cmd, stdout=so, stderr=se, stdin=subprocess.DEVNULL, timeout=timeout, cwd=str(cwd) if cwd else None, env=env)
        tail = err_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        return ToolResult(tool, "ok", cp.returncode, time.monotonic() - t0, stdout_path, tail, printable)
    except subprocess.TimeoutExpired:
        return ToolResult(tool, "timeout", None, time.monotonic() - t0, stdout_path, f"timed out after {timeout}s", printable)
    except OSError as exc:
        return ToolResult(tool, "failed", None, time.monotonic() - t0, None, str(exc), printable)


def detect_all(settings: CIASettings) -> list[dict[str, Any]]:
    rows = []
    for name in OPTIONAL_TOOLS:
        enabled = settings.tools.is_enabled(name)
        path = find_tool(name, settings) if name != "radon" else "python-library"
        ver = tool_version(name, path if name != "radon" else None)
        if name == "radon":
            status = "ok" if ver else "missing"
        else:
            status = "ok" if path else "missing"
        if not enabled:
            status = "disabled"
        rows.append({"tool": name, "status": status, "version": ver, "path": path if path != "python-library" else "(python library)"})
    try:
        from cia.d365.compiler import detect_d365_tooling

        d = detect_d365_tooling(settings)
        rows.append({"tool": "xppc", "status": "ok" if d.get("xppc") else "missing", "version": d.get("version"), "note": d.get("note")})
    except Exception:
        rows.append({"tool": "xppc", "status": "missing", "version": None, "note": "D365 F&O tooling not configured"})
    return rows


# Optional security scanners, what each ADDS, and the honest coverage CIA falls back to WITHOUT it.
# CIA never downloads or installs these; this map lets the user see exactly what a missing tool costs,
# so an absent scanner is an explained, bounded reduction — not a silent gap. Order = rough value.
TOOL_CAPABILITIES: tuple[tuple[str, str, str], ...] = (
    ("osv-scanner", "dependency vulnerabilities checked against the live OSV.dev advisory database (offline-DB mode)",
     "dependency scan falls back to CIA's embedded curated advisory list — a best-effort snapshot, NOT a live vulnerability database"),
    ("trivy", "dependency CVEs against a live, dated vulnerability database (plus extra secret rules)",
     "no live vulnerability database unless osv-scanner is present; otherwise the embedded curated list only"),
    ("semgrep", "the bundled Semgrep ruleset (config/semgrep/cia-rules.yml) on top of CIA's own rules",
     "CIA's own built-in pattern + data-flow rules only (still the core of the scan)"),
    ("gitleaks", "broad secret detection (entropy + a large community rule pack)",
     "CIA's built-in secret shapes and offline verifiers only"),
    ("checkov", "deep infrastructure-as-code misconfiguration scan (Dockerfile, Compose, Kubernetes, Terraform, …)",
     "CIA's built-in Dockerfile/Compose checks only; no deep IaC misconfiguration scan"),
    ("syft", "a standalone CycloneDX / SPDX SBOM of detected components",
     "CIA's own dependency inventory only; no standalone SBOM export"),
)


def capability_report(settings: CIASettings) -> list[dict[str, Any]]:
    """Per optional security scanner: whether it is installed, what it adds, and what CIA does without it.

    Pure view over :func:`detect_all` — drives ``cia capabilities`` and the end-of-run banner, so the user
    always knows the exact coverage impact of a missing tool (Horizon 3: no silent dependency anxiety)."""
    status = {r["tool"]: r["status"] for r in detect_all(settings)}
    out: list[dict[str, Any]] = []
    for tool, adds, without in TOOL_CAPABILITIES:
        st = status.get(tool, "missing")
        out.append({"tool": tool, "installed": st == "ok", "status": st, "adds": adds, "without": without})
    return out


def live_sca_available(report: list[dict[str, Any]]) -> bool:
    """True if at least one live-database SCA scanner (osv-scanner or trivy) is installed."""
    return any(r["installed"] for r in report if r["tool"] in ("osv-scanner", "trivy"))


def doctor_report(settings: CIASettings) -> list[str]:
    from cia import __version__
    from cia.core.resources import disk_free_bytes, snapshot
    from cia.database.session import integrity_check

    lines = [f"CIA {__version__}", f"Python {sys.version.split()[0]} on {platform.platform()}"]
    if sys.version_info < (3, 11):
        lines.append("ERROR: Python 3.11 or newer is required")
    snap = snapshot(settings.home_path)
    lines.append(
        f"CPU logical={snap['cpu_count_logical']} physical={snap['cpu_count_physical']}; RAM {snap['ram_total_bytes'] / 1024**3:.1f} GiB "
        f"({snap['ram_used_percent']}% used); workers configured={settings.analysis.workers}"
    )
    lines.append(f"Free disk at workspace: {disk_free_bytes(settings.workspace_dir) / 1024**3:.1f} GiB ({settings.workspace_dir})")
    chk = integrity_check(settings.database_path)
    lines.append(f"Database {settings.database_path}: {'OK' if chk['ok'] else 'PROBLEM ' + str(chk)}")
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        busy = sk.connect_ex((settings.server.host, settings.server.port)) == 0
    lines.append(f"Port {settings.server.port}: {'in use (CIA running or another program)' if busy else 'free'}")
    for row in detect_all(settings):
        lines.append(f"tool {row['tool']:<9} {row['status']:<9} {row.get('version') or ''}")
    lines.append(f"AI layer: {'ENABLED (' + settings.ai.provider + ')' if settings.ai.enabled else 'disabled (default, nothing is sent externally)'}")
    return lines
