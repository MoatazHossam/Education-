"""Coverage matrix: map CIA's security checks to the CWE Top 25 and the OWASP Top 10.

This answers "which well-known weakness classes does CIA have a check for?" - honestly. "Covered" means a
detector is *mapped* to that weakness, not that CIA catches every instance of it (how *well* it detects is what
`cia benchmark` measures). CIA is a static, local tool, so whole classes (memory safety, concurrency, design,
SSRF) are out of scope and shown as not covered.
"""

from cia.coverage.catalog import build_catalog
from cia.coverage.matrix import CoverageReport, build_report

__all__ = ["build_catalog", "build_report", "CoverageReport"]
