"""Microsoft Dynamics 365 Finance & Operations (D365 F&O) specialised intelligence module.

Components:
  xpp.py          X++ tokenizer + declaration-level structural parser + statement pattern detection
  xpp_analyzer.py LanguageAnalyzer used by the generic static-analysis phase for X++/D365 files
  metadata.py     Ax* metadata XML parsers (tables, forms, entities, security, reports, descriptors ...)
  rules.py        CIA static rules for X++ / metadata (best practice, performance, security, upgrade)
  phase.py        pipeline phase ``d365``: inventory, cross-reference graph, audits, catalogs
  compiler.py     optional Microsoft tooling detection / explicitly authorised compiler runs
  report.py       D365 section for the main reports + dedicated D365 deliverables
  labels.py       label translation coverage across languages (MD-LBL-002/003)
  custom_rules.py organisational rules from d365.custom_rules_file (declarative YAML, source org_rule)
  sample.py       synthetic D365 F&O repository (tests and sample archive)

Epistemic rules (enforced in every output):
  * CIA performs token/structure-level analysis of X++; it is NOT the X++ compiler and never claims
    full semantic understanding.
  * Microsoft compiler / Best Practice diagnostics are only reported when the Microsoft tools actually ran.
  * Performance findings are static risk indicators or runtime-verification requirements, never runtime facts.
  * Security/SoD findings are candidates; a complete SoD assessment needs business rules and
    user-role assignment data, which a source archive does not contain.
"""

# Bump on any change to what the D365 analyzer emits (components, metadata, fields): it is the X++/D365
# analyzer's version and feeds the per-file analysis cache key, so a stale cache is reused unless it changes.
# 1.1.0: db_table components now carry the real column list + business key (was a field count only).
MODULE_VERSION = "1.1.0"

SOURCE_LABELS = {
    "ms_compiler": "Microsoft compiler diagnostic",
    "ms_best_practice": "Microsoft Best Practice diagnostic",
    "cia_static": "CIA static-analysis finding",
    "org_rule": "Organisation rule (d365.custom_rules_file)",
    "ai": "AI-assisted observation",
}
CLASSIFICATION_LABELS = {
    "confirmed_metadata_issue": "Confirmed metadata issue",
    "static_risk_indicator": "Static risk indicator",
    "runtime_verification_required": "Runtime verification required",
    "observation": "Observation",
}
