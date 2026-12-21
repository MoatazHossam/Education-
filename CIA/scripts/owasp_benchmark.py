#!/usr/bin/env python3
"""Score CIA against the *external, independent* OWASP Benchmark (Java) — an honest cross-check.

CIA's own ``cia benchmark`` measures a curated in-repo corpus. This script instead runs CIA's real scanner
over the public OWASP Benchmark v1.2 (2 740 labelled Java test cases) and scores it against that project's
ground-truth CSV, so the precision/recall it reports are measured on a dataset CIA's authors did not write.

The OWASP Benchmark test sources are GPL-licensed and large, so they are **not** vendored here. Fetch them
once (no auth needed), then run this script:

    BASE=https://raw.githubusercontent.com/OWASP-Benchmark/BenchmarkJava/master
    mkdir -p /tmp/owasp/testcode
    curl -sS "$BASE/expectedresults-1.2.csv" -o /tmp/owasp/expectedresults-1.2.csv
    tail -n +2 /tmp/owasp/expectedresults-1.2.csv | cut -d, -f1 | tr -d ' ' | \
      xargs -P24 -I{} sh -c 'curl -sS "$0/src/main/java/org/owasp/benchmark/testcode/{}.java" \
        -o /tmp/owasp/testcode/{}.java' "$BASE"

    python scripts/owasp_benchmark.py --testcode /tmp/owasp/testcode --csv /tmp/owasp/expectedresults-1.2.csv

Scoring (the OWASP Benchmark convention): each test file is one case. For its declared category it is a
*true positive* if CIA reports a weakness of the mapped category in that file, a *false negative* otherwise;
a non-vulnerable case is a *false positive* if CIA reports that category, else a *true negative*. The
"Benchmark score" is Youden's J = TPR − FPR. Categories CIA does not target are reported honestly (recall 0).
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

# OWASP Benchmark category -> the CIA finding category that would flag it (None = CIA does not target it).
CAT_MAP = {
    "sqli": "sql_injection",
    "cmdi": "command_injection",
    "pathtraver": "path_traversal",
    "xss": "xss",
    "crypto": "insecure_crypto",
    "hash": "insecure_crypto",
    "weakrand": "insecure_crypto",  # CIA groups weak-random (CWE-338) under insecure_crypto
    "trustbound": None,
    "securecookie": None,
    "ldapi": None,
    "xpathi": None,
}


class _C:
    __slots__ = ("tp", "fp", "fn", "tn")

    def __init__(self):
        self.tp = self.fp = self.fn = self.tn = 0

    @property
    def recall(self):
        d = self.tp + self.fn
        return self.tp / d if d else None

    @property
    def precision(self):
        d = self.tp + self.fp
        return self.tp / d if d else None

    @property
    def fpr(self):
        d = self.fp + self.tn
        return self.fp / d if d else None


def _pct(v):
    return "—" if v is None else f"{v * 100:.1f}%"


def main() -> int:
    ap = argparse.ArgumentParser(description="Score CIA against the OWASP Benchmark (Java).")
    ap.add_argument("--testcode", required=True, help="Directory of BenchmarkTest*.java files.")
    ap.add_argument("--csv", required=True, help="expectedresults-1.2.csv ground truth.")
    ap.add_argument("--helpers", help="Directory of OWASP helper classes (enables cross-file taint).")
    ap.add_argument("--out", help="Write the Markdown report here (also printed).")
    args = ap.parse_args()

    from cia.benchmark.harness import run_file
    from cia.core.config import load_settings
    from cia.security.taint_project import analyze_java_project

    settings = load_settings()
    testdir = Path(args.testcode)

    rows = []
    with open(args.csv, newline="", encoding="utf-8") as fh:
        for row in csv.reader(fh):
            if not row or row[0].startswith("#") or row[0].strip() == "":
                continue
            name = row[0].strip()
            if not name.startswith("BenchmarkTest"):
                continue
            rows.append((name, row[1].strip(), row[2].strip().lower() == "true"))

    # cross-file pass: run the project (cross-file) taint over all test files + helpers once, index by file
    xf: dict[str, set[str]] = {}
    pfiles: dict[str, str] = {}
    for name, _c, _v in rows:
        src = testdir / f"{name}.java"
        if src.is_file():
            pfiles[f"{name}.java"] = src.read_text(encoding="utf-8", errors="replace")
    if args.helpers:
        for h in Path(args.helpers).glob("*.java"):
            pfiles[f"helpers/{h.name}"] = h.read_text(encoding="utf-8", errors="replace")
    for f in analyze_java_project(pfiles):
        xf.setdefault(f.path, set()).add(f.category)

    per: dict[str, _C] = {c: _C() for c in CAT_MAP}
    overall = _C()
    scanned = missing = 0
    for name, cat, is_vuln in rows:
        src = testdir / f"{name}.java"
        if not src.is_file():
            missing += 1
            continue
        scanned += 1
        text = src.read_text(encoding="utf-8", errors="replace")
        found = {f.category for f in run_file(f"{name}.java", text, settings)} | xf.get(f"{name}.java", set())
        mapped = CAT_MAP.get(cat)
        flagged = mapped is not None and mapped in found
        c = per[cat]
        if is_vuln:
            if flagged:
                c.tp += 1
                overall.tp += 1
            else:
                c.fn += 1
                overall.fn += 1
        else:
            if flagged:
                c.fp += 1
                overall.fp += 1
            else:
                c.tn += 1
                overall.tn += 1

    lines = [
        "# CIA vs OWASP Benchmark v1.2 (external, independent)",
        "",
        f"- Test cases scored: {scanned}" + (f" ({missing} source files missing)" if missing else ""),
        "- Dataset: OWASP Benchmark v1.2 — 2 740 labelled Java cases, authored by the OWASP project (not CIA).",
        "",
        "| OWASP category | CIA targets? | Precision | Recall | TP | FP | FN | TN |",
        "|---|:--:|--:|--:|--:|--:|--:|--:|",
    ]
    for cat in sorted(per, key=lambda k: (CAT_MAP[k] is None, k)):
        c = per[cat]
        if c.tp + c.fp + c.fn + c.tn == 0:
            continue
        targets = "yes" if CAT_MAP[cat] else "no"
        lines.append(f"| {cat} | {targets} | {_pct(c.precision)} | {_pct(c.recall)} | {c.tp} | {c.fp} | {c.fn} | {c.tn} |")
    lines.append(f"| **overall** |  | **{_pct(overall.precision)}** | **{_pct(overall.recall)}** | "
                 f"{overall.tp} | {overall.fp} | {overall.fn} | {overall.tn} |")
    tpr = overall.recall or 0.0
    fpr = overall.fpr or 0.0
    lines += [
        "",
        f"**OWASP Benchmark score (Youden's J = TPR − FPR): {(tpr - fpr) * 100:.1f}%** "
        f"(TPR {tpr * 100:.1f}%, FPR {fpr * 100:.1f}%).",
        "",
        "> Honest reading: CIA's Java detection is static pattern rules + same-file and cross-file data-flow, "
        "measured on an external set (pass --helpers to enable the cross-file pass). Categories CIA does not "
        "target (LDAP/XPath injection, trust boundary, secure cookie) score recall 0. Weak-hash recall is "
        "bounded by config-driven algorithm names CIA does not trace (literal weak algorithms are caught). "
        "Numbers describe this dataset and this CIA version only.",
    ]
    report = "\n".join(lines)
    print(report)
    if args.out:
        Path(args.out).write_text(report + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
