"""Pure scoring for the security benchmark: match findings to labelled cases, compute precision/recall/F1.

No CIA runtime, I/O or globals here, so it is cheap to unit-test. The scoring model is the standard one used
by SAST benchmarks (e.g. the OWASP Benchmark):

* a **vuln** case (a real vulnerability of category C at a line) is a *true positive* if the tool reports
  category C within a small line window of it, else a *false negative*;
* a **safe** case (a benign construct of category C that a weak detector might flag) is a *false positive* if
  the tool reports category C there, else a *true negative*.

Precision = TP / (TP + FP), Recall = TP / (TP + FN), F1 = 2PR / (P + R) - per category and overall.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Expectation:
    """One labelled case from the corpus. ``kind`` is 'vuln' (should be flagged) or 'safe' (must not be)."""

    path: str
    line: int
    category: str
    kind: str  # "vuln" | "safe"
    cwe: str | None = None


@dataclass(frozen=True)
class Finding:
    """One security finding CIA produced for a corpus file (the fields the benchmark scores on)."""

    path: str
    line: int | None
    category: str
    cwe: str | None = None


@dataclass
class Counts:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0

    @property
    def precision(self) -> float | None:
        d = self.tp + self.fp
        return self.tp / d if d else None

    @property
    def recall(self) -> float | None:
        d = self.tp + self.fn
        return self.tp / d if d else None

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        if p is None or r is None:
            return None
        return 2 * p * r / (p + r) if (p + r) else 0.0


def _matches(exp: Expectation, f: Finding, tol: int) -> bool:
    """A finding matches an expectation when it is the same file, same category (or same CWE) and within
    ``tol`` lines. A finding with no line is matched on category/CWE alone (file-level detectors)."""
    if exp.path != f.path:
        return False
    same_cat = exp.category == f.category or (exp.cwe is not None and exp.cwe == f.cwe)
    if not same_cat:
        return False
    if f.line is None:
        return True
    return abs(f.line - exp.line) <= tol


def score(expectations: list[Expectation], findings: list[Finding], tol: int = 2) -> dict[str, Counts]:
    """Per-category Counts over the whole corpus. A category only appears if the corpus labels it."""
    counts: dict[str, Counts] = defaultdict(Counts)
    for exp in expectations:
        c = counts[exp.category]
        hit = any(_matches(exp, f, tol) for f in findings)
        if exp.kind == "vuln":
            if hit:
                c.tp += 1
            else:
                c.fn += 1
        else:  # safe
            if hit:
                c.fp += 1
            else:
                c.tn += 1
    return dict(counts)


def overall(counts: dict[str, Counts]) -> Counts:
    tot = Counts()
    for c in counts.values():
        tot.tp += c.tp
        tot.fp += c.fp
        tot.fn += c.fn
        tot.tn += c.tn
    return tot


def unmatched_findings(expectations: list[Expectation], findings: list[Finding], tol: int = 2) -> list[Finding]:
    """Findings (of a category the corpus tracks) that matched no labelled case - a hint to add labels.
    Not folded into precision: precision is measured only on the dedicated 'safe' cases."""
    tracked = {e.category for e in expectations} | {e.cwe for e in expectations if e.cwe}
    out: list[Finding] = []
    for f in findings:
        if f.category not in tracked and f.cwe not in tracked:
            continue
        if not any(_matches(e, f, tol) for e in expectations):
            out.append(f)
    return out


def summarize(counts: dict[str, Counts]) -> dict:
    """A plain-dict summary (per-category + overall) ready to serialise into a report."""
    def row(c: Counts) -> dict:
        return {"tp": c.tp, "fp": c.fp, "fn": c.fn, "tn": c.tn,
                "precision": c.precision, "recall": c.recall, "f1": c.f1}

    return {
        "by_category": {cat: row(c) for cat, c in sorted(counts.items())},
        "overall": row(overall(counts)),
    }


__all__ = ["Counts", "Expectation", "Finding", "score", "overall", "unmatched_findings", "summarize"]
