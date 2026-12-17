"""Android packages section for the main reports (same shape as the D365 section: title, summary, KPIs, tables)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FACTS_FILE = "android_apks.json"
LIMITATIONS = [
    "APK contents are inventoried without decompiling: DEX bytecode and compiled resources are not analysed, so code-level "
    "issues inside an APK are not reported.",
    "Exported components are a manifest fact; whether they are reachable in a harmful way needs review of the component's code.",
    "Android App Bundles (.aab), split APK sets (.apks, .xapk) and nested archives inside an APK are not inspected.",
]


def load_apk_facts(outputs_dir: Path) -> list[dict[str, Any]]:
    p = Path(outputs_dir) / FACTS_FILE
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data.get("apks", []) if isinstance(data, dict) else []


def _yes(v: str | None) -> str:
    return {"true": "yes", "false": "no"}.get((v or "").lower(), "not set")


def build_android_section(apks: list[dict[str, Any]]) -> dict[str, Any]:
    pkgs, perms, comps, libs = [], [], [], []
    unreadable = 0
    for a in apks:
        m = a.get("manifest") or {}
        if not m:
            unreadable += 1
        app = m.get("application") or {}
        sig = a.get("signing") or {}
        certs = sig.get("certificates") or []
        cert = certs[0] if certs else {}
        name = m.get("package") or "(manifest not readable)"
        pkgs.append([a.get("path"), name, f"{m.get('version_name') or '-'} ({m.get('version_code') or '-'})", m.get("min_sdk"), m.get("target_sdk"),
                     _yes(app.get("debuggable")), _yes(app.get("allowBackup")), _yes(app.get("usesCleartextTraffic")),
                     ", ".join(sig.get("schemes") or []) or "unsigned", cert.get("subject") or "-",
                     ", ".join(a.get("frameworks") or []) or "-", (a.get("dex") or {}).get("files", 0), a.get("secret_findings", 0),
                     "; ".join(a.get("errors") or [])])
        dangerous = set(m.get("dangerous_permissions") or [])
        for p in m.get("permissions") or []:
            perms.append([name, p, "yes" if p in dangerous else "no"])
        for c in m.get("components") or []:
            if c.get("exported"):
                comps.append([name, c.get("type"), c.get("name"), c.get("permission") or "-",
                              "launcher (expected)" if c.get("launcher") else ("explicit" if (c.get("exported_attr") or "").lower() == "true" else "implicit (intent filter)")])
        for abi, names in (a.get("native_libs") or {}).items():
            libs.append([name, abi, len(names), ", ".join(names[:12]) + (" ..." if len(names) > 12 else "")])
    dangerous_total = sum(len((a.get("manifest") or {}).get("dangerous_permissions") or []) for a in apks)
    summary = [
        f"{len(apks)} Android package(s) (APK) inspected without decompiling: manifest, permissions, exported components, native "
        "libraries, frameworks, signature and secrets in text files inside the APK.",
        "Findings (debuggable builds, debug certificates, cleartext traffic, backups, exported components, old target SDK, secrets) are "
        "listed with the security findings (category 'android', scanner cia-apk).",
    ]
    if unreadable:
        summary.append(f"{unreadable} APK(s) could not be read completely; see the Notes column.")
    return {
        "title": "Android packages (APK)",
        "summary": summary,
        "kpis": [{"label": "APKs", "value": len(apks)},
                 {"label": "Permissions requested", "value": len(perms)},
                 {"label": "Runtime (dangerous) permissions", "value": dangerous_total},
                 {"label": "Exported components", "value": len(comps)},
                 {"label": "Secrets in APK text files", "value": sum(a.get("secret_findings", 0) for a in apks)}],
        "tables": [
            {"title": "Packages", "columns": ["Path", "Package", "Version", "Min SDK", "Target SDK", "Debuggable", "Allow backup",
                                                     "Cleartext traffic", "Signature", "Signer", "Frameworks", "DEX files", "Secrets", "Notes"],
             "rows": pkgs},
            {"title": "Permissions", "columns": ["Package", "Permission", "Runtime (dangerous)"], "rows": perms},
            {"title": "Exported components", "columns": ["Package", "Type", "Component", "Protected by permission", "How exported"], "rows": comps},
            {"title": "Native libraries", "columns": ["Package", "ABI", "Libraries", "Names"], "rows": libs},
        ],
        "limitations": LIMITATIONS,
    }
