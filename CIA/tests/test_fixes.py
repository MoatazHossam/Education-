"""Tests for suggested fixes (cia.security.fixes)."""

from __future__ import annotations

from cia.security.fixes import FIX_BY_CATEGORY, FixSuggestion, suggest_fix


def test_every_live_rule_category_has_a_curated_fix():
    """Coverage guard: every category CIA's pattern rules emit must have a curated suggestion."""
    from cia.security.rules import RULES

    categories = {r.category for r in RULES}
    missing = sorted(c for c in categories if c not in FIX_BY_CATEGORY)
    assert not missing, f"categories without a curated fix: {missing}"


def test_suggest_by_exact_category():
    sg = suggest_fix(rule_id="CIA-SEC-SQLI-PY-FSTRING", category="sql_injection", cwe="CWE-89")
    assert sg is FIX_BY_CATEGORY["sql_injection"]
    assert "parameteri" in sg.summary.lower()
    assert sg.example_before and sg.example_after


def test_suggest_falls_back_to_kind_segment_when_category_unknown():
    # category not recognised, but the rule id KIND (SSRF) maps to a category.
    sg = suggest_fix(rule_id="CIA-SEC-SSRF-RUST", category="mystery", cwe=None)
    assert sg is FIX_BY_CATEGORY["ssrf"]


def test_suggest_by_cwe_fallback_for_secret():
    sg = suggest_fix(rule_id="CIA-SECRET-AWS", category="secret", cwe="CWE-798")
    assert "secret" in sg.summary.lower()
    assert "rotate" in sg.help_text().lower()


def test_sca_category_maps_to_dependency_upgrade():
    sg = suggest_fix(rule_id="OSV-1234", category="vulnerable_dependency", cwe=None)
    assert "upgrade" in sg.summary.lower() or "patched" in sg.summary.lower()


def test_generic_fallback_uses_stored_remediation():
    sg = suggest_fix(rule_id="X-UNKNOWN", category="totally-unknown", cwe="CWE-99999",
                     remediation="Do the specific thing the rule advises.")
    assert sg.guidance == "Do the specific thing the rule advises."


def test_generic_fallback_without_remediation_is_still_actionable():
    sg = suggest_fix(rule_id="X", category="nope", cwe=None, remediation="")
    assert sg.summary
    assert sg.guidance  # never empty


def test_as_dict_shape():
    d = FIX_BY_CATEGORY["command_injection"].as_dict()
    assert set(d) >= {"summary", "guidance"}
    assert "example" in d and set(d["example"]) == {"before", "after"}
    assert isinstance(d.get("references", []), list)


def test_help_text_includes_example_and_refs():
    txt = FIX_BY_CATEGORY["ssrf"].help_text()
    assert "Example" in txt
    assert "avoid:" in txt and "prefer:" in txt
    assert "See:" in txt


def test_help_text_without_example_is_just_summary_and_guidance():
    sg = FixSuggestion("Do X.", "Here is how.")
    txt = sg.help_text()
    assert "Example" not in txt
    assert txt.startswith("Do X.")
    assert "Here is how." in txt
