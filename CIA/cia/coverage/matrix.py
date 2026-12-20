"""Compute and render the coverage matrix.

Honesty contract (do not weaken): a CWE/category is "covered" when CIA has a detector *mapped* to it. It does
NOT mean CIA finds every instance of that weakness - detection *quality* is what ``cia benchmark`` measures, and
this report links to it. CIA is a static, local analyzer, so memory-safety, concurrency, and design-level
weaknesses are out of scope and shown as "not covered" by design, not as gaps to be fixed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from cia.coverage.catalog import Catalog, build_catalog
from cia.coverage.reference import (
    CWE_NAMES,
    CWE_TOP25_2023,
    OWASP_TOP10_2021,
    OwaspEntry,
    Top25Entry,
)

COVERED = "covered"
PARTIAL = "partial"
NONE = "none"

# Weakness families CIA does not target, with the honest reason (for the report's footnotes). Keyed by CWE.
OUT_OF_SCOPE: dict[str, str] = {
    "CWE-787": "memory safety (C/C++) - not a static memory analyzer",
    "CWE-416": "memory safety (use-after-free) - needs a C/C++ memory analyzer",
    "CWE-125": "memory safety (out-of-bounds read) - needs a C/C++ memory analyzer",
    "CWE-476": "null-pointer dereference - needs type/flow analysis per language",
    "CWE-190": "integer overflow - needs value-range analysis",
    "CWE-119": "memory buffer bounds - not a static memory analyzer",
    "CWE-362": "race conditions - needs concurrency analysis, not pattern matching",
    "CWE-434": "unrestricted file upload - requires framework-aware data-flow not yet modeled",
    "CWE-918": "SSRF - no request-sink taint model yet (candidate for a future rule)",
}


@dataclass
class Top25Row:
    rank: int
    cwe: str
    name: str
    status: str
    detectors: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    matched_cwes: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class OwaspRow:
    ident: str
    name: str
    status: str
    covered_cwes: list[str] = field(default_factory=list)
    partial_cwes: list[str] = field(default_factory=list)
    detectors: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class CoverageReport:
    top25: list[Top25Row]
    owasp: list[OwaspRow]
    catalog_cwes: list[str]

    # --- summary counts -----------------------------------------------------
    def top25_counts(self) -> dict[str, int]:
        c = {COVERED: 0, PARTIAL: 0, NONE: 0}
        for r in self.top25:
            c[r.status] += 1
        return c

    def owasp_counts(self) -> dict[str, int]:
        c = {COVERED: 0, PARTIAL: 0, NONE: 0}
        for r in self.owasp:
            c[r.status] += 1
        return c

    # --- serialization ------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "standard_versions": {"cwe_top25": "2023", "owasp_top10": "2021"},
            "catalog_cwe_count": len(self.catalog_cwes),
            "catalog_cwes": self.catalog_cwes,
            "summary": {"cwe_top25": self.top25_counts(), "owasp_top10": self.owasp_counts()},
            "cwe_top25": [
                {
                    "rank": r.rank, "cwe": r.cwe, "name": r.name, "status": r.status,
                    "detectors": r.detectors, "languages": r.languages,
                    "matched_cwes": r.matched_cwes, "note": r.note,
                }
                for r in self.top25
            ],
            "owasp_top10": [
                {
                    "id": r.ident, "name": r.name, "status": r.status,
                    "covered_cwes": r.covered_cwes, "partial_cwes": r.partial_cwes,
                    "detectors": r.detectors, "note": r.note,
                }
                for r in self.owasp
            ],
            "disclaimer": (
                "'covered' means CIA has a detector mapped to the weakness, not that it finds every instance. "
                "Detection quality is measured separately by 'cia benchmark'. CIA is a static, local analyzer; "
                "memory-safety, concurrency, and design-level weaknesses are out of scope."
            ),
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def to_markdown(self) -> str:
        return render_markdown(self)


def _cwe_status(entry: Top25Entry, catalog: Catalog) -> tuple[str, list[str]]:
    """Return (status, matched CIA CWEs) for a Top 25 entry against the live catalogue."""
    covered = set(catalog.cwes)
    full = {entry.cwe} | set(entry.satisfied_by)
    hit_full = sorted(full & covered, key=_cwe_key)
    if hit_full:
        return COVERED, hit_full
    hit_partial = sorted(set(entry.partial_by) & covered, key=_cwe_key)
    if hit_partial:
        return PARTIAL, hit_partial
    return NONE, []


def _collect_detectors(cwes: list[str], catalog: Catalog) -> tuple[list[str], list[str]]:
    bases: set[str] = set()
    langs: set[str] = set()
    for c in cwes:
        e = catalog.cwes.get(c)
        if e:
            bases.update(e.bases)
            langs.update(e.languages)
    ordered_langs = [] if langs == {"*"} else sorted(x for x in langs if x != "*")
    return sorted(bases), ordered_langs


def _cwe_key(cwe: str) -> int:
    try:
        return int(cwe.split("-")[1])
    except (IndexError, ValueError):
        return 0


def _build_top25(catalog: Catalog) -> list[Top25Row]:
    rows: list[Top25Row] = []
    for entry in CWE_TOP25_2023:
        status, matched = _cwe_status(entry, catalog)
        detectors, langs = _collect_detectors(matched, catalog)
        note = ""
        if status == NONE and entry.cwe in OUT_OF_SCOPE:
            note = "out of scope: " + OUT_OF_SCOPE[entry.cwe]
        elif status == PARTIAL:
            note = "partial: a narrower/related weakness is detected, not the full class"
        rows.append(Top25Row(
            rank=entry.rank, cwe=entry.cwe, name=entry.name, status=status,
            detectors=detectors, languages=langs, matched_cwes=matched, note=note,
        ))
    return rows


def _build_owasp(catalog: Catalog) -> list[OwaspRow]:
    rows: list[OwaspRow] = []
    covered_set = set(catalog.cwes)
    for entry in OWASP_TOP10_2021:
        covered_cwes = sorted(set(entry.cwes) & covered_set, key=_cwe_key)
        # A representative CWE is "partial" for the category if CIA only partially covers it in the Top 25 sense;
        # for OWASP we keep it simple: direct catalogue hits are the covered set. Category-only detectors
        # (iac/sca) count as coverage for their category.
        extra_bases = catalog.owasp_bases.get(entry.ident, set())
        detectors, _ = _collect_detectors(covered_cwes, catalog)
        detectors = sorted(set(detectors) | extra_bases)

        if covered_cwes or extra_bases:
            # Covered if we hit a representative CWE or have a dedicated capability; partial if only one of many.
            status = COVERED if (len(covered_cwes) >= 1 or extra_bases) else PARTIAL
        else:
            status = NONE

        note = ""
        if status == NONE:
            if entry.ident == "A04":
                note = "out of scope: insecure design is an architecture/review concern, not a static pattern"
            elif entry.ident == "A10":
                note = "out of scope: no SSRF taint model yet (candidate for a future rule)"
        rows.append(OwaspRow(
            ident=entry.ident, name=entry.name, status=status,
            covered_cwes=covered_cwes, partial_cwes=[], detectors=detectors, note=note,
        ))
    return rows


def build_report(catalog: Catalog | None = None) -> CoverageReport:
    catalog = catalog or build_catalog()
    return CoverageReport(
        top25=_build_top25(catalog),
        owasp=_build_owasp(catalog),
        catalog_cwes=sorted(catalog.cwes, key=_cwe_key),
    )


# --- markdown rendering -----------------------------------------------------

_MARK = {COVERED: "✅ covered", PARTIAL: "🟡 partial", NONE: "⬜ not covered"}


def render_markdown(report: CoverageReport) -> str:
    t = report.top25_counts()
    o = report.owasp_counts()
    lines: list[str] = []
    lines.append("# CIA Security Coverage Matrix")
    lines.append("")
    lines.append(
        "This maps CIA's detectors to the **CWE Top 25 (2023)** and the **OWASP Top 10 (2021)**. "
        "A row is **covered** when CIA has a detector mapped to that weakness."
    )
    lines.append("")
    lines.append(
        "> **What this does and does not say.** \"Covered\" means a detector exists and is mapped here - "
        "*not* that CIA catches every instance of the weakness. How *well* each detector performs is measured "
        "separately by `cia benchmark` (precision/recall). CIA is a **static, local** analyzer, so whole "
        "families - memory safety, concurrency, and design-level flaws - are out of scope and shown as "
        "not covered on purpose."
    )
    lines.append("")
    lines.append(f"CIA's detector catalogue carries **{len(report.catalog_cwes)} distinct CWEs**.")
    lines.append("")

    # CWE Top 25
    lines.append("## CWE Top 25 (2023)")
    lines.append("")
    lines.append(
        f"**{t[COVERED]} covered · {t[PARTIAL]} partial · {t[NONE]} not covered** out of 25."
    )
    lines.append("")
    lines.append("| # | CWE | Weakness | Status | CIA detectors | Notes |")
    lines.append("|---|-----|----------|--------|---------------|-------|")
    for r in report.top25:
        det = ", ".join(r.detectors) if r.detectors else "—"
        via = ""
        if r.matched_cwes and r.matched_cwes != [r.cwe]:
            via = " (via " + ", ".join(r.matched_cwes) + ")"
        lines.append(
            f"| {r.rank} | {r.cwe} | {r.name} | {_MARK[r.status]}{via} | {det} | {r.note or ''} |"
        )
    lines.append("")

    # OWASP Top 10
    lines.append("## OWASP Top 10 (2021)")
    lines.append("")
    lines.append(
        f"**{o[COVERED]} covered · {o[PARTIAL]} partial · {o[NONE]} not covered** out of 10."
    )
    lines.append("")
    lines.append("| ID | Category | Status | Covered CWEs | CIA detectors | Notes |")
    lines.append("|----|----------|--------|--------------|---------------|-------|")
    for r in report.owasp:
        cwes = ", ".join(r.covered_cwes) if r.covered_cwes else "—"
        det = ", ".join(r.detectors) if r.detectors else "—"
        lines.append(
            f"| {r.ident} | {r.name} | {_MARK[r.status]} | {cwes} | {det} | {r.note or ''} |"
        )
    lines.append("")
    lines.append("---")
    lines.append(
        "_Detector bases: **pattern** = regex/AST pattern rule · **secret** = hard-coded-secret rule · "
        "**data-flow** = taint tracking · **committed-file** = sensitive file in the repo · "
        "**apk-manifest** = Android package analysis · **sca** = dependency advisories · "
        "**iac** = infrastructure-as-code misconfiguration._"
    )
    lines.append("")
    return "\n".join(lines)
