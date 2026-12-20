"""SARIF 2.1.0 export for CIA security findings.

SARIF (Static Analysis Results Interchange Format, OASIS 2.1.0) is the format GitHub code-scanning ingests and
most IDEs read. Exporting it lets CIA's findings show up as code-scanning alerts and inline editor markers
without any custom glue.

Design notes:

- **Pure builder.** :func:`build_sarif` takes plain finding dicts and returns a SARIF document (a ``dict``),
  so it is trivially testable and has no DB/IO dependency. The report pipeline and the ``cia findings`` CLI
  both feed it.
- **Honest severity.** CIA's severities map to SARIF ``level`` (error/warning/note) *and* to GitHub's numeric
  ``security-severity`` so alerts rank correctly. Nothing is inflated: ``info`` stays note / 0.0.
- **Stable fingerprints.** Each result carries CIA's drift-resistant fingerprint as a SARIF
  ``partialFingerprints`` entry, so code-scanning tracks the *same* alert across runs even when line numbers
  move — the same property the triage baseline relies on.
- **Masked evidence only.** The message carries the already-masked evidence snippet; secret values are never
  emitted (callers pass evidence that CIA has already masked).
"""

from __future__ import annotations

import re
from typing import Any, Iterable

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
INFORMATION_URI = "https://github.com/MoatazHossam/Education-"

# CIA severity -> SARIF result level (error | warning | note | none).
_LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}

# CIA severity -> GitHub code-scanning numeric security-severity (string).
# GitHub buckets: >=9.0 critical, 7.0-8.9 high, 4.0-6.9 medium, 0.1-3.9 low.
_SECURITY_SEVERITY = {"critical": "9.5", "high": "8.0", "medium": "5.0", "low": "3.0", "info": "0.0"}

_CWE_RE = re.compile(r"CWE[-_]?(\d+)", re.IGNORECASE)


def _level(severity: str | None) -> str:
    return _LEVEL.get((severity or "").lower(), "warning")


def _security_severity(severity: str | None) -> str:
    return _SECURITY_SEVERITY.get((severity or "").lower(), "5.0")


def _cwe_number(cwe: str | None) -> str | None:
    if not cwe:
        return None
    m = _CWE_RE.search(cwe)
    return m.group(1) if m else None


def _rule_name(rule_id: str) -> str:
    """A camelCase-ish name for the rule (SARIF ``name`` is optional, display-only)."""
    parts = re.split(r"[-_]+", rule_id or "")
    return "".join(p[:1].upper() + p[1:].lower() for p in parts if p) or (rule_id or "Rule")


def _start_line(line: Any) -> int:
    try:
        n = int(line)
    except (TypeError, ValueError):
        return 1
    return n if n >= 1 else 1


def _message(f: dict) -> str:
    title = (f.get("title") or f.get("rule_id") or "Security finding").strip()
    evidence = (f.get("evidence") or "").strip()
    if evidence:
        ev = evidence if len(evidence) <= 200 else evidence[:197] + "…"
        return f"{title} — evidence: {ev}"
    return title


def _rule_object(f: dict) -> dict:
    rule_id = f.get("rule_id") or "CIA-UNKNOWN"
    severity = f.get("severity")
    title = (f.get("title") or rule_id).strip()
    description = (f.get("description") or "").strip() or title
    remediation = (f.get("remediation") or "").strip()
    cwe = f.get("cwe")
    cwe_num = _cwe_number(cwe)

    tags = ["security"]
    category = (f.get("category") or "").strip()
    if category:
        tags.append(category)
    if cwe_num:
        tags.append(f"external/cwe/cwe-{cwe_num}")

    props: dict[str, Any] = {"tags": tags, "security-severity": _security_severity(severity)}
    if cwe:
        props["cwe"] = cwe

    rule: dict[str, Any] = {
        "id": rule_id,
        "name": _rule_name(rule_id),
        "shortDescription": {"text": title},
        "fullDescription": {"text": description},
        "defaultConfiguration": {"level": _level(severity)},
        "properties": props,
    }
    # Prefer a curated suggested-fix guidance for the rule help; fall back to the stored remediation.
    help_text = (f.get("fix_guidance") or "").strip() or remediation
    if help_text:
        rule["help"] = {"text": help_text}
    if cwe_num:
        rule["helpUri"] = f"https://cwe.mitre.org/data/definitions/{cwe_num}.html"
    return rule


def build_sarif(
    findings: Iterable[dict],
    *,
    tool_version: str = "",
    tool_name: str = "CIA",
    information_uri: str = INFORMATION_URI,
) -> dict:
    """Build a SARIF 2.1.0 document from CIA finding dicts.

    Each finding dict may carry: ``rule_id``, ``path``, ``line``, ``severity``, ``category``, ``title``,
    ``description``, ``remediation``, ``evidence`` (already masked), ``cwe``, ``scanner`` and ``fingerprint``.
    Only ``rule_id`` is strictly needed; everything else degrades gracefully.
    """
    rules: list[dict] = []
    rule_index: dict[str, int] = {}
    results: list[dict] = []

    for f in findings:
        rule_id = f.get("rule_id") or "CIA-UNKNOWN"
        if rule_id not in rule_index:
            rule_index[rule_id] = len(rules)
            rules.append(_rule_object(f))
        idx = rule_index[rule_id]

        result: dict[str, Any] = {
            "ruleId": rule_id,
            "ruleIndex": idx,
            "level": _level(f.get("severity")),
            "message": {"text": _message(f)},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": f.get("path") or "UNKNOWN"},
                        "region": {"startLine": _start_line(f.get("line"))},
                    }
                }
            ],
            "properties": {"security-severity": _security_severity(f.get("severity"))},
        }
        fp = f.get("fingerprint")
        if fp:
            result["partialFingerprints"] = {"ciaStableFingerprint/v1": fp}
        scanner = f.get("scanner")
        if scanner:
            result["properties"]["cia-scanner"] = scanner
        fix_summary = (f.get("fix_summary") or "").strip()
        if fix_summary:
            result["properties"]["suggestedFix"] = fix_summary
        results.append(result)

    driver: dict[str, Any] = {"name": tool_name, "informationUri": information_uri, "rules": rules}
    if tool_version:
        driver["version"] = tool_version

    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [{"tool": {"driver": driver}, "results": results, "columnKind": "utf16CodeUnits"}],
    }


def finding_dicts_from_rows(rows: Iterable[Any]) -> list[dict]:
    """Map DB SecurityFinding rows (or any objects with the same attributes) to SARIF finding dicts.

    Evidence is masked here as a safety net, and the drift-resistant fingerprint is computed from the stored
    (already-masked) evidence so it matches the triage baseline.
    """
    from cia.reporting.common import safe_evidence
    from cia.security.fixes import suggest_fix
    from cia.triage.core import stable_fingerprint

    out: list[dict] = []
    for r in rows:
        evidence = getattr(r, "evidence", "") or ""
        fix = suggest_fix(r.rule_id, r.category, r.cwe, r.remediation or "")
        out.append({
            "rule_id": r.rule_id,
            "path": r.path,
            "line": r.line,
            "severity": r.severity,
            "category": r.category,
            "title": r.title or "",
            "description": r.description or "",
            "remediation": r.remediation or "",
            "evidence": safe_evidence(evidence, 200),
            "cwe": r.cwe,
            "scanner": r.scanner,
            "fingerprint": stable_fingerprint(r.rule_id, r.path, evidence, r.line),
            "fix_summary": fix.summary,
            "fix_guidance": fix.help_text(),
        })
    return out


def write_sarif(ctx: Any, session: Any, path: Any) -> Any:
    """Report-pipeline entrypoint: write every security finding of a run as a SARIF file."""
    import json
    from pathlib import Path

    from cia.database.models import SecurityFinding
    from cia.reporting.context import iter_model

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ident = getattr(ctx, "identity", None)
    tool_version = (ident or {}).get("cia_version", "") if isinstance(ident, dict) else ""
    rows = list(iter_model(session, SecurityFinding, ctx.run_id))
    doc = build_sarif(finding_dicts_from_rows(rows), tool_version=tool_version)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
