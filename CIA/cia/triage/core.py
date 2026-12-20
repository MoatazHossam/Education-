"""Core triage types: the normalized Finding, the drift-resistant fingerprint, and apply_triage()."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

# Severity order for thresholds / --fail-on (high number = worse).
SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}

_WS = re.compile(r"\s+")


def _norm_evidence(evidence: str) -> str:
    """Collapse whitespace so trivial reformatting does not change a finding's identity."""
    return _WS.sub(" ", (evidence or "").strip())


def stable_fingerprint(rule_id: str, path: str | None, evidence: str = "", line: int | None = None) -> str:
    """A fingerprint that survives line moves.

    Keyed on (rule_id, path, normalized evidence). Line number is used *only* as a last resort when there is
    no evidence snippet, because it drifts as the file changes.
    """
    path = path or ""
    norm = _norm_evidence(evidence)
    key = f"{rule_id}|{path}|{norm}" if norm else f"{rule_id}|{path}|L{line if line is not None else '?'}"
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:32]


@dataclass
class Finding:
    """A normalized security finding for triage (decoupled from the DB model)."""

    rule_id: str
    path: str | None
    line: int | None
    severity: str
    category: str
    title: str = ""
    evidence: str = ""
    cwe: str | None = None
    scanner: str = "cia"

    @property
    def fingerprint(self) -> str:
        return stable_fingerprint(self.rule_id, self.path, self.evidence, self.line)

    def severity_rank(self) -> int:
        return SEVERITY_ORDER.get((self.severity or "").lower(), 0)


@dataclass
class TriageResult:
    """Outcome of applying suppression + baseline to a list of findings."""

    shown: list[Finding] = field(default_factory=list)       # what the user should see
    suppressed: list[Finding] = field(default_factory=list)   # dropped by .ciaignore
    baselined: list[Finding] = field(default_factory=list)    # pre-existing (in the baseline), hidden by --new-only
    total: int = 0

    def counts(self) -> dict[str, int]:
        return {"total": self.total, "shown": len(self.shown),
                "suppressed": len(self.suppressed), "baselined": len(self.baselined)}

    def worst_shown_rank(self) -> int:
        return max((f.severity_rank() for f in self.shown), default=-1)


def apply_triage(findings, suppression=None, baseline_fingerprints=None, *,
                 new_only: bool = False, min_severity: str | None = None) -> TriageResult:
    """Filter ``findings`` through suppression, an optional baseline, and an optional severity floor.

    Order: severity floor -> suppression (.ciaignore) -> baseline (new-only). A finding removed by an earlier
    stage is not reconsidered by a later one, so the buckets never overlap.
    """
    baseline_fingerprints = set(baseline_fingerprints or ())
    min_rank = SEVERITY_ORDER.get((min_severity or "").lower(), None) if min_severity else None
    res = TriageResult(total=len(findings))

    for f in findings:
        if min_rank is not None and f.severity_rank() < min_rank:
            continue  # below the requested floor: not shown, not counted in any bucket
        if suppression is not None and suppression.matches(f.rule_id, f.path, f.fingerprint):
            res.suppressed.append(f)
            continue
        if new_only and f.fingerprint in baseline_fingerprints:
            res.baselined.append(f)
            continue
        res.shown.append(f)
    return res
