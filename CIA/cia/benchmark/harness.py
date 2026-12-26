"""Benchmark harness: parse labelled corpus files, run CIA's real per-file security scan, score the result.

Ground truth lives inline in each corpus file, so line numbers never drift:
  * ``BENCH-VULN: <category>[ cwe=CWE-xx]`` on a line  -> that line holds a real vulnerability of <category>.
  * ``BENCH-SAFE: <category>[ cwe=CWE-xx]`` on a line  -> that line is a benign look-alike that must NOT be flagged.
A file may carry many markers. The category id is CIA's own (e.g. ``sql_injection``, ``command_injection``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cia import __version__
from cia.analyzers.base import FileTask
from cia.benchmark.scoring import Expectation, Finding, score, summarize, unmatched_findings
from cia.core.config import CIASettings
from cia.security.scanner import LIMITED_RULE_ID, scan_text

_MARKER = re.compile(r"BENCH-(VULN|SAFE):\s*([A-Za-z_][\w-]*)(?:\s+cwe=(CWE-\d+))?", re.IGNORECASE)
# File extension -> CIA language name (as cia.security.rules expects).
_LANG = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".java": "Java", ".kt": "Kotlin", ".cs": "C#", ".xpp": "X++", ".php": "PHP", ".rb": "Ruby", ".go": "Go",
    ".rs": "Rust", ".swift": "Swift", ".scala": "Scala", ".dart": "Dart", ".pl": "Perl", ".pm": "Perl",
    ".ex": "Elixir", ".exs": "Elixir", ".hs": "Haskell", ".lua": "Lua",
    ".groovy": "Groovy", ".gradle": "Groovy",
    ".c": "C", ".cpp": "C++", ".sql": "SQL", ".sh": "Shell", ".ps1": "PowerShell",
}
CASE_EXTENSIONS = tuple(_LANG)


def language_for(path: str) -> str | None:
    return _LANG.get(Path(path).suffix.lower())


def parse_markers(rel_path: str, text: str) -> list[Expectation]:
    """Extract the inline ground-truth markers from one corpus file."""
    out: list[Expectation] = []
    for i, line in enumerate(text.splitlines(), start=1):
        for kind, category, cwe in _MARKER.findall(line):
            out.append(Expectation(path=rel_path, line=i, category=category.lower(),
                                   kind="vuln" if kind.upper() == "VULN" else "safe",
                                   cwe=(cwe.upper() or None) or None))
    return out


def run_file(rel_path: str, text: str, settings: CIASettings) -> list[Finding]:
    """Run CIA's real per-file security scan (pattern rules + secrets + Python taint) and map to Findings.

    This is the same ``scan_text`` the analysis worker uses, so the benchmark measures the shipping detector,
    not a reimplementation. Phase-level detectors (live SCA, external tools, filename/IaC) are out of this
    per-file scope and are benchmarked separately."""
    lang = language_for(rel_path)
    task = FileTask(file_id=1, abs_path="/benchmark/" + rel_path, rel_path=rel_path, filename=Path(rel_path).name,
                    language=lang, file_type="source", size=len(text), sha256="0" * 64, encoding="utf-8",
                    line_count=text.count("\n") + 1, is_test=False)
    findings: list[Finding] = []
    for rec in scan_text(text, None, task, settings):
        if rec.rule_id == LIMITED_RULE_ID:
            continue  # informational "scan was limited" record, not a detection
        findings.append(Finding(path=rel_path, line=rec.line, category=rec.category, cwe=rec.cwe))
    if lang == "X++":
        # X++ security detection lives in the D365 phase, not scan_text; score the same shipping functions here
        # so the X++ corpus measures the real detectors. Each hit carries `detection` (the data-flow/tainted
        # injection hits and the unsafe-XML config hits), which is what a benchmark labels as a real finding.
        from cia.d365.rules import find_xpp_security
        for hit in find_xpp_security(text):
            if hit["detection"]:
                findings.append(Finding(path=rel_path, line=hit["line"], category=hit["category"], cwe=hit["cwe"]))
    return findings


@dataclass
class BenchmarkReport:
    corpus: str
    cia_version: str
    generated_at: str
    line_tolerance: int
    cases: int
    files: int
    metrics: dict[str, Any]
    unmatched: list[dict[str, Any]]

    def to_json(self) -> str:
        return json.dumps({
            "benchmark": "CIA security detection",
            "corpus": self.corpus, "cia_version": self.cia_version, "generated_at": self.generated_at,
            "line_tolerance": self.line_tolerance, "labelled_cases": self.cases, "files": self.files,
            "metrics": self.metrics, "unmatched_findings": self.unmatched,
            "disclaimer": ("Precision/recall are measured on this labelled corpus only, for the categories it "
                           "covers, with this CIA version on this date. Benchmark performance is not a guarantee "
                           "for any particular real-world codebase, and absence of findings is never evidence of "
                           "security."),
        }, indent=2)

    def to_markdown(self) -> str:
        m = self.metrics
        lines = [
            "# CIA security-detection benchmark",
            "",
            f"- Corpus: `{self.corpus}`",
            f"- CIA version: {self.cia_version}",
            f"- Generated: {self.generated_at}",
            f"- Labelled cases: {self.cases} across {self.files} files (line tolerance ±{self.line_tolerance})",
            "",
            "| Category | Precision | Recall | F1 | TP | FP | FN | TN |",
            "|---|--:|--:|--:|--:|--:|--:|--:|",
        ]

        def pct(v: float | None) -> str:
            return "-" if v is None else f"{v * 100:.1f}%"

        for cat, r in m["by_category"].items():
            lines.append(f"| {cat} | {pct(r['precision'])} | {pct(r['recall'])} | {pct(r['f1'])} | "
                         f"{r['tp']} | {r['fp']} | {r['fn']} | {r['tn']} |")
        o = m["overall"]
        lines.append(f"| **overall** | **{pct(o['precision'])}** | **{pct(o['recall'])}** | **{pct(o['f1'])}** | "
                     f"{o['tp']} | {o['fp']} | {o['fn']} | {o['tn']} |")
        lines += [
            "",
            "Precision = TP / (TP + FP) measured on safe (look-alike) cases; Recall = TP / (TP + FN) measured on "
            "vulnerable cases; F1 is their harmonic mean.",
            "",
            "> These numbers describe this corpus only, for the categories it labels, with this CIA version on "
            "this date. They are not a guarantee for any real codebase, and absence of findings is never evidence "
            "of security.",
        ]
        if self.unmatched:
            lines += ["", f"_{len(self.unmatched)} finding(s) of a tracked category matched no labelled case "
                          "(candidate labels to add)._"]
        return "\n".join(lines) + "\n"


def run_benchmark(corpus_dir: Path, settings: CIASettings | None = None, tol: int = 2) -> BenchmarkReport:
    settings = settings or CIASettings()
    corpus_dir = Path(corpus_dir)
    expectations: list[Expectation] = []
    findings: list[Finding] = []
    files = 0
    for path in sorted(corpus_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _LANG:
            continue
        rel = path.relative_to(corpus_dir).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        markers = parse_markers(rel, text)
        if not markers:
            continue  # only labelled files count
        files += 1
        expectations += markers
        findings += run_file(rel, text, settings)
    counts = score(expectations, findings, tol)
    report = BenchmarkReport(
        corpus=str(corpus_dir), cia_version=__version__,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        line_tolerance=tol, cases=len(expectations), files=files,
        metrics=summarize(counts),
        unmatched=[{"path": f.path, "line": f.line, "category": f.category, "cwe": f.cwe}
                   for f in unmatched_findings(expectations, findings, tol)],
    )
    return report


# Default corpus shipped with CIA.
DEFAULT_CORPUS = Path(__file__).resolve().parent / "corpus"

__all__ = ["BenchmarkReport", "DEFAULT_CORPUS", "CASE_EXTENSIONS", "parse_markers", "run_file", "run_benchmark",
           "language_for"]
