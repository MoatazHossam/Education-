"""Security-detection benchmark: measure CIA's precision / recall on a labelled corpus.

This turns "how accurate is CIA?" into a number with a method behind it. A corpus file carries inline
ground-truth markers (``BENCH-VULN:`` / ``BENCH-SAFE:``); the harness runs CIA's real per-file security scan
over each file, matches findings to the markers, and reports precision, recall and F1 per category and overall.

Honest by construction: the result is only ever "P/R on <this corpus>, <date>, <version>" - benchmark numbers
are not a promise about any particular real-world codebase, and the corpus only covers the categories it labels.
"""

from cia.benchmark.scoring import Counts, Expectation, Finding, score, summarize

__all__ = ["Counts", "Expectation", "Finding", "score", "summarize"]
