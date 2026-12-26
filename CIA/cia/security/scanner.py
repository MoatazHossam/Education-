"""Per-file security text scanner (runs inside analysis worker processes).

``scan_text`` combines:
  * secret detection (cia.security.secrets) - every language, including docs/config/text,
  * language-aware pattern rules (cia.security.rules),
  * procedural Dockerfile checks (unpinned base image, missing USER).

Limits and their visibility:
  * Lines longer than ``analysis.max_line_length_for_patterns`` are scanned only up to that length
    (minified/generated content); patterns beyond the cut are not seen.
  * The scan stops when ``analysis.per_file_time_budget_seconds`` is exceeded.
  When either limit applies, ``scan_text`` appends ONE informational record
  (rule ``CIA-SEC-SCAN-LIMITED``, severity info) describing how much was not scanned, so reduced
  coverage is never silent. ``scan_text_with_notes`` returns the findings without that record plus the
  notes, for callers that want to surface them as analysis notes instead.

Secret values never leave this module: evidence is the masked line, plus a keyed fingerprint.
"""

from __future__ import annotations

import re
import time
from typing import Any

from cia.analyzers.base import FileTask, SecurityRec
from cia.core.constants import Confidence, Severity, Verification
from cia.core.masking import mask_in_text, mask_value, redact_line, secret_fingerprint
from cia.inventory.filetypes import is_test_path
from cia.security import rules as R
from cia.security import secrets as S
from cia.security.taint import analyze_python_taint

SCANNER_VERSION = "1.0.0"
SCANNER_NAME = "cia"
MAX_EVIDENCE = 240
LIMITED_RULE_ID = "CIA-SEC-SCAN-LIMITED"
_CONF_DOWN = {Confidence.HIGH: Confidence.MEDIUM, Confidence.MEDIUM: Confidence.LOW, Confidence.LOW: Confidence.LOW}
TEST_NOTE = " The file is in a test location, so this is more likely fixture data; confidence was lowered."
# Rules whose prefilter keywords are compiled into one regex per language (fast path).
_PREFILTER_CACHE: dict[tuple[str | None, str], tuple[list[R.PatternRule], re.Pattern[str] | None]] = {}


def _rules_and_prefilter(language: str | None, rel_lower: str) -> tuple[list[R.PatternRule], re.Pattern[str] | None]:
    # File-name scoped rules depend on the path; cache by (language, whether a filename rule applies).
    rules = R.rules_for(language, rel_lower)
    key = (language, "|".join(r.rule_id for r in rules))
    hit = _PREFILTER_CACHE.get(key)
    if hit is not None:
        return hit
    kws = sorted({k for r in rules for k in r.keywords}, key=len, reverse=True)
    pre = re.compile("|".join(re.escape(k) for k in kws)) if kws and all(r.keywords for r in rules) else None
    _PREFILTER_CACHE[key] = (rules, pre)
    return rules, pre


def _window(text: str, center: int) -> str:
    text = text.strip()
    if len(text) <= MAX_EVIDENCE:
        return text
    start = max(0, min(center - MAX_EVIDENCE // 2, len(text) - MAX_EVIDENCE))
    return ("…" if start else "") + text[start : start + MAX_EVIDENCE] + ("…" if start + MAX_EVIDENCE < len(text) else "")


def _secret_evidence(line: str, value: str, kind: str) -> str:
    # Replace the secret with a sentinel that redact_line leaves alone, redact anything else that looks
    # sensitive on the line, then put the masked form in place of the sentinel.
    sentinel = "${CIA_MASKED_VALUE}"
    masked = redact_line(line.replace(value, sentinel)).replace(sentinel, mask_value(value, kind))
    if value in masked:
        masked = mask_in_text(masked, value, kind)
    pos = masked.find(mask_value(value, kind))
    ev = _window(masked, max(pos, 0))
    if value in ev:  # defensive: the raw value must never be returned
        return f"[evidence withheld: line contains a {kind}]"
    return ev


def _pattern_evidence(line: str, pos: int) -> str:
    return _window(redact_line(line), pos)


def scan_text_with_notes(text: str, lines: list[str] | None, task: FileTask, settings: Any) -> tuple[list[SecurityRec], list[str]]:
    lines = lines if lines is not None else text.splitlines()
    rel_lower = task.rel_path.lower()
    language = task.language
    is_test = task.is_test or is_test_path(task.rel_path)
    max_len = int(getattr(settings.analysis, "max_line_length_for_patterns", 4000))
    budget = float(getattr(settings.analysis, "per_file_time_budget_seconds", 20.0))
    rules, prefilter = _rules_and_prefilter(language, rel_lower)
    findings: list[SecurityRec] = []
    notes: list[str] = []
    seen: set[tuple[str, int, str]] = set()
    truncated = 0
    t0 = time.monotonic()
    stopped_at: int | None = None
    has_user_instruction = False
    docker_stages: set[str] = set()

    def add(rec: SecurityRec, dedup_value: str) -> None:
        key = (rec.rule_id, rec.line or 0, dedup_value)
        if key in seen:
            return
        seen.add(key)
        if is_test:
            rec.confidence = _CONF_DOWN.get(rec.confidence, rec.confidence)
            rec.description = (rec.description or "") + TEST_NOTE
            rec.metadata["test_location"] = True
        findings.append(rec)

    for idx, raw in enumerate(lines):
        if idx % 500 == 0 and idx and time.monotonic() - t0 > budget:
            stopped_at = idx
            break
        line = raw
        if len(line) > max_len:
            truncated += 1
            line = line[:max_len]
        lower = line.lower()
        lineno = idx + 1
        # ---- secrets
        if S.line_may_contain_secret(lower):
            for m in S.find_secrets(line, lower, language):
                rule = m.rule
                kind = rule.kind
                desc = rule.description or rule.title + "."
                sv = m.extra.get("shape_verification")
                if sv == "confirmed":
                    desc += f" Format verified offline: {m.extra.get('shape_reason', '')}."
                elif sv == "failed":
                    desc += (f" The value matches the {kind} pattern but failed an offline structural check "
                             f"({m.extra.get('shape_reason', '')}), so it may be a false positive.")
                meta: dict[str, Any] = {"value_length": len(m.value), "masked_value": mask_value(m.value, kind)}
                meta.update({k: v for k, v in m.extra.items() if k != "value"})
                add(
                    SecurityRec(
                        rule_id=rule.rule_id,
                        category="hardcoded_secret",
                        finding_class="secret",
                        severity=m.severity,
                        confidence=m.confidence,
                        verification=m.verification or rule.verification,
                        title=rule.title,
                        line=lineno,
                        description=desc,
                        evidence=_secret_evidence(line, m.value, kind),
                        remediation=rule.remediation,
                        cwe=rule.cwe,
                        secret_fingerprint=secret_fingerprint(m.value),
                        scanner=SCANNER_NAME,
                        metadata=meta,
                    ),
                    secret_fingerprint(m.value),
                )
        # ---- pattern rules
        if rules and (prefilter is None or prefilter.search(lower)):
            for rule in rules:
                if rule.keywords and not any(k in lower for k in rule.keywords):
                    continue
                m = rule.regex.search(line)
                if not m:
                    continue
                if rule.negative is not None and rule.negative.search(line):
                    continue
                if rule.file_negative is not None:
                    if rule.file_negative.search(text):
                        continue
                add(
                    SecurityRec(
                        rule_id=rule.rule_id,
                        category=rule.category,
                        finding_class=rule.finding_class,
                        severity=rule.severity,
                        confidence=rule.confidence,
                        verification=rule.verification,
                        title=rule.title,
                        line=lineno,
                        description=rule.description,
                        evidence=_pattern_evidence(line, m.start()),
                        remediation=rule.remediation,
                        cwe=rule.cwe,
                        scanner=SCANNER_NAME,
                    ),
                    "",
                )
        # ---- procedural Dockerfile checks
        if language == "Dockerfile":
            stripped = line.strip()
            up = stripped.upper()
            if up.startswith("USER ") or up == "USER":
                has_user_instruction = True
            elif up.startswith("FROM "):
                rec = _check_from(stripped, lineno, docker_stages)
                if rec is not None:
                    add(rec, "")
    # ---- data-flow (taint): request input reaching an injection sink
    if language == "Python":
        for rec in analyze_python_taint(text):
            add(rec, rec.evidence)
    elif language in ("JavaScript", "TypeScript"):
        # same-file (intra + cross-function) taint for JS/TS
        from cia.security.taint_js import analyze_js_taint

        for rec in analyze_js_taint(text):
            add(rec, rec.evidence)
    elif language == "Java":
        # same-file (intra + cross-function) taint for Java
        from cia.security.taint_java import analyze_java_taint

        for rec in analyze_java_taint(text):
            add(rec, rec.evidence)
    elif language == "C#":
        # same-file (intra + cross-function) taint for C# / .NET
        from cia.security.taint_csharp import analyze_csharp_taint

        for rec in analyze_csharp_taint(text):
            add(rec, rec.evidence)
    if language == "Dockerfile" and not has_user_instruction and stopped_at is None and lines:
        r = R.DOCKER_NO_USER
        add(
            SecurityRec(rule_id=r.rule_id, category=r.category, finding_class=r.finding_class, severity=r.severity, confidence=r.confidence,
                        verification=r.verification, title=r.title, line=1, description=r.description, evidence="(no USER instruction in file)",
                        remediation=r.remediation, cwe=r.cwe, scanner=SCANNER_NAME),
            "",
        )
    if truncated:
        notes.append(f"{truncated} line(s) longer than analysis.max_line_length_for_patterns ({max_len}) were scanned only up to that length")
    if stopped_at is not None:
        notes.append(
            f"security scan stopped at line {stopped_at} of {len(lines)}: analysis.per_file_time_budget_seconds ({budget}s) exceeded"
        )
    return findings, notes


def _check_from(stripped: str, lineno: int, stages: set[str]) -> SecurityRec | None:
    parts = stripped.split()
    toks = [t for t in parts[1:] if not t.startswith("--")]
    if not toks:
        return None
    image = toks[0]
    if len(toks) >= 3 and toks[1].lower() == "as":
        stages.add(toks[2].lower())
    if image.lower() in stages or image.lower() == "scratch" or "$" in image or "@sha256:" in image:
        return None
    last = image.rsplit("/", 1)[-1]
    tag = last.split(":", 1)[1] if ":" in last else None
    if tag is not None and tag.lower() != "latest":
        return None
    r = R.DOCKER_UNPINNED_BASE
    return SecurityRec(rule_id=r.rule_id, category=r.category, finding_class=r.finding_class, severity=r.severity, confidence=r.confidence,
                       verification=r.verification, title=r.title, line=lineno, description=r.description, evidence=_window(stripped, 0),
                       remediation=r.remediation, cwe=r.cwe, scanner=SCANNER_NAME, metadata={"image": image})


def scan_text(text: str, lines: list[str] | None, task: FileTask, settings: Any) -> list[SecurityRec]:
    """Entry point used by cia.analyzers.worker. See the module docstring for limit handling."""
    findings, notes = scan_text_with_notes(text, lines, task, settings)
    if notes:
        findings.append(
            SecurityRec(
                rule_id=LIMITED_RULE_ID,
                category="scan_coverage",
                finding_class="weakness",
                severity=Severity.INFO,
                confidence=Confidence.HIGH,
                verification=Verification.CONFIRMED,
                title="Security scan of this file was limited",
                line=None,
                description="Parts of this file were not pattern-scanned: " + "; ".join(notes) + ".",
                evidence="",
                remediation="Review the file manually or raise the limit in the configuration.",
                scanner=SCANNER_NAME,
                metadata={"notes": notes},
            )
        )
    return findings


__all__ = ["LIMITED_RULE_ID", "SCANNER_VERSION", "scan_text", "scan_text_with_notes"]
