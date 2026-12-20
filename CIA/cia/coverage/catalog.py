"""Collect CIA's live detector catalogue: which CWEs CIA actually has a check for.

The catalogue is built by *introspecting the running code* - the pattern-rule table and the hard-coded-secret
rules - plus a small declared table of detectors that do not live in those tables (taint, filename, APK, SCA,
IaC; see ``reference.EXTRA_DETECTORS``). Because it reads the live rules, the matrix tracks the code: delete a
rule and its CWE drops out of coverage automatically.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cia.coverage.reference import EXTRA_DETECTORS


@dataclass
class CweEntry:
    """Everything in CIA that maps to one CWE."""

    cwe: str
    bases: set[str] = field(default_factory=set)       # detection techniques: pattern, secret, data-flow, ...
    scanners: set[str] = field(default_factory=set)     # scanner/phase names that emit it
    rule_ids: set[str] = field(default_factory=set)     # concrete rule identifiers (for auditability)
    languages: set[str] = field(default_factory=set)    # languages the detectors apply to ({"*"} = any)


@dataclass
class Catalog:
    """CIA's detector catalogue, keyed by CWE, plus category-only detector bases."""

    cwes: dict[str, CweEntry] = field(default_factory=dict)
    # OWASP category id -> detector bases that serve it without a numbered CWE (e.g. {"A05": {"iac"}}).
    owasp_bases: dict[str, set[str]] = field(default_factory=dict)

    def entry(self, cwe: str) -> CweEntry:
        e = self.cwes.get(cwe)
        if e is None:
            e = CweEntry(cwe=cwe)
            self.cwes[cwe] = e
        return e

    def covered_cwes(self) -> set[str]:
        return set(self.cwes)


def _add(catalog: Catalog, cwe: str, basis: str, scanner: str, rule_id: str | None, languages) -> None:
    entry = catalog.entry(cwe)
    entry.bases.add(basis)
    entry.scanners.add(scanner)
    if rule_id:
        entry.rule_ids.add(rule_id)
    if languages:
        entry.languages.update(languages)
    else:
        entry.languages.add("*")


def build_catalog() -> Catalog:
    """Introspect CIA and return its CWE detector catalogue."""
    catalog = Catalog()

    # 1. Pattern rules (cia/security/rules.py) - the bulk of the catalogue.
    from cia.security.rules import RULES

    for rule in RULES:
        cwe = getattr(rule, "cwe", None)
        if not cwe:
            continue
        langs = rule.languages if getattr(rule, "languages", None) else None
        _add(catalog, cwe, "pattern", "cia-security", rule.rule_id, langs)

    # 2. Hard-coded secret rules (cia/security/secrets.py).
    try:
        from cia.security.secrets import ALL_SECRET_RULES

        for rule in ALL_SECRET_RULES:
            cwe = getattr(rule, "cwe", None)
            if not cwe:
                continue
            _add(catalog, cwe, "secret", "cia-secrets", getattr(rule, "rule_id", None), None)
    except Exception:  # pragma: no cover - secrets module shape is stable, but never let coverage crash a scan
        pass

    # 3. Declared extra detectors (taint, filename, APK, SCA, IaC) that are not in the tables above.
    for det in EXTRA_DETECTORS:
        for cwe in det.cwes:
            _add(catalog, cwe, det.basis, det.scanner, None, det.languages or None)
        # Category-level detectors with no numbered CWE still earn their OWASP category.
        if det.basis == "iac":
            catalog.owasp_bases.setdefault("A05", set()).add("iac")
        if det.basis == "sca":
            catalog.owasp_bases.setdefault("A06", set()).add("sca")

    return catalog
