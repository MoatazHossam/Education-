#!/usr/bin/env python3
"""Measure CIA's X++ security detectors on *real, third-party* open-source X++ — an honest cross-check.

CIA's own ``cia benchmark`` measures a curated in-repo corpus and reports 100% on it. This script instead
runs the production X++ security aggregate (``cia.d365.rules.find_xpp_security``) over real Dynamics 365 F&O
/ AX X++ that CIA's authors did not write, so the output reflects how the detectors behave off the synthetic
corpus. See ``docs/EXTERNAL_MEASUREMENT.md`` for a worked run and its triage.

This is **not** a precision/recall benchmark: real code has no ground-truth label set, so recall is not
measurable and every hit is a *candidate to review*, not proof of a vulnerability. What it does measure is
hit volume, hit density, robustness (parse errors / crashes), and — once a human triages the dumped hits —
how many are faithful detections versus false pattern matches.

The X++ sources are third-party and large, so they are **not** vendored here. Clone some genuine D365 F&O /
AX repositories once (no auth needed; verify by content that the ``.xpp`` files are X++, not the unrelated
C/C++ sources that also use the ``.xpp`` extension), then run this script against the clone root:

    root=/tmp/xpp_real
    mkdir -p "$root"
    for r in TrudAX/TRUDScripts mazzy-ax/SysUtil mazzy-ax/SysEnumerators hugginssd/D365FO-Customizations; do
      git clone --depth 1 "https://github.com/$r" "$root/$(echo "$r" | tr / __)"
    done

    python scripts/measure_external_xpp.py --root "$root" --out /tmp/xpp_hits.json

It never executes the scanned code: it only reads each file as text and runs the static detectors.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from cia.d365.rules import find_xpp_security


def main() -> int:
    ap = argparse.ArgumentParser(description="Run CIA's X++ security detectors over real .xpp source.")
    ap.add_argument("--root", required=True, type=Path, help="Directory tree to scan for *.xpp files.")
    ap.add_argument("--out", type=Path, help="Optional path to write the full per-hit JSON for triage.")
    args = ap.parse_args()

    files = sorted(args.root.rglob("*.xpp"))
    total_lines = 0
    scanned = 0
    errors = 0
    hits: list[dict] = []

    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            errors += 1
            continue
        scanned += 1
        lines = text.split("\n")
        total_lines += len(lines)
        rel = str(f.relative_to(args.root))
        repo = rel.split("/", 1)[0]
        try:
            found = find_xpp_security(text)
        except Exception:  # noqa: BLE001 - a crash on real code is itself a measurement result
            errors += 1
            continue
        for h in found:
            if not h.get("detection"):
                continue
            ln = h.get("line", 0)
            src = lines[ln - 1].strip() if 1 <= ln <= len(lines) else ""
            hits.append({
                "repo": repo, "file": rel, "line": ln, "rule_id": h.get("rule_id", "?"),
                "cwe": h.get("cwe"), "category": h.get("category"), "sink": h.get("sink"),
                "basis": h.get("basis"), "tainted": h.get("tainted"), "src": src[:200],
            })

    per_rule = dict(Counter(h["rule_id"] for h in hits).most_common())
    per_repo = dict(Counter(h["repo"] for h in hits).most_common())
    kloc = total_lines / 1000 or 1
    summary = {
        "files_scanned": scanned, "files_error": errors, "total_lines": total_lines,
        "total_hits": len(hits), "hits_per_kloc": round(len(hits) / kloc, 3),
        "per_rule": per_rule, "per_repo": per_repo,
    }
    print(json.dumps(summary, indent=2))
    if args.out:
        args.out.write_text(json.dumps({"summary": summary, "hits": hits}, indent=2))
        print(f"\nPer-hit detail (for manual triage) written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
