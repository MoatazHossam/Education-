"""Tests for the OWASP/CWE coverage matrix (cia.coverage)."""

from __future__ import annotations

import json

from cia.coverage import build_catalog, build_report
from cia.coverage.catalog import Catalog
from cia.coverage.matrix import COVERED, NONE, PARTIAL, build_report as build_report_from
from cia.coverage.reference import CWE_TOP25_2023, OWASP_TOP10_2021


# --- catalogue introspection ------------------------------------------------


def test_catalog_includes_core_pattern_cwes():
    cat = build_catalog()
    # A handful of CWEs that must come from the live pattern-rule table.
    for cwe in ("CWE-89", "CWE-78", "CWE-79", "CWE-502", "CWE-22"):
        assert cwe in cat.cwes, f"{cwe} missing from catalogue"
        assert "pattern" in cat.cwes[cwe].bases


def test_catalog_includes_hardcoded_secret_cwe():
    cat = build_catalog()
    assert "CWE-798" in cat.cwes
    assert "secret" in cat.cwes["CWE-798"].bases


def test_catalog_includes_declared_extra_detectors():
    cat = build_catalog()
    # Data-flow taint, committed-file, APK, and category-only SCA/IaC.
    assert "data-flow" in cat.cwes["CWE-89"].bases
    assert "committed-file" in cat.cwes["CWE-532"].bases
    assert "apk-manifest" in cat.cwes["CWE-926"].bases
    assert cat.owasp_bases.get("A05") == {"iac"}
    assert cat.owasp_bases.get("A06") == {"sca"}


def test_catalog_records_rule_ids_for_auditability():
    cat = build_catalog()
    assert cat.cwes["CWE-89"].rule_ids, "SQLi should list concrete rule ids"


# --- Top 25 mapping ---------------------------------------------------------


def test_top25_direct_hits_are_covered():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    for cwe in ("CWE-79", "CWE-89", "CWE-78", "CWE-22", "CWE-352", "CWE-502", "CWE-798"):
        assert by_cwe[cwe].status == COVERED


def test_top25_child_coverage_is_credited_to_parent():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    # CWE-94 (code injection) is covered via CIA's CWE-95 (eval injection).
    assert by_cwe["CWE-94"].status == COVERED
    assert "CWE-95" in by_cwe["CWE-94"].matched_cwes
    # CWE-77 (command injection) via CWE-78 (OS command injection).
    assert by_cwe["CWE-77"].status == COVERED
    assert "CWE-78" in by_cwe["CWE-77"].matched_cwes


def test_top25_memory_safety_is_not_covered_and_honest():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    for cwe in ("CWE-787", "CWE-416", "CWE-125", "CWE-476", "CWE-190", "CWE-119"):
        row = by_cwe[cwe]
        assert row.status == NONE, f"{cwe} should be out of scope"
        assert not row.detectors
        assert "out of scope" in row.note


def test_top25_ssrf_now_covered():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    # SSRF (CWE-918) is detected by pattern rules + the Python taint engine.
    assert by_cwe["CWE-918"].status == COVERED
    assert by_cwe["CWE-918"].detectors  # a detector is listed


def test_top25_race_still_not_covered():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    assert by_cwe["CWE-362"].status == NONE


def test_top25_auth_authz_now_covered():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    # Authentication (287), missing-authn-for-critical-function (306), missing (862) and
    # incorrect (863) authorization now have dedicated pattern rules.
    for cwe in ("CWE-287", "CWE-306", "CWE-862", "CWE-863"):
        assert by_cwe[cwe].status == COVERED, f"{cwe} should be covered"
        assert by_cwe[cwe].detectors


def test_top25_privilege_and_permissions_now_covered():
    report = build_report()
    by_cwe = {r.cwe: r for r in report.top25}
    # Improper privilege management (269) and incorrect default permissions (276).
    for cwe in ("CWE-269", "CWE-276"):
        assert by_cwe[cwe].status == COVERED, f"{cwe} should be covered"
        assert by_cwe[cwe].detectors


def test_top25_partial_rows_have_matched_cwes_but_different_id():
    report = build_report()
    for row in report.top25:
        if row.status == PARTIAL:
            assert row.matched_cwes, f"{row.cwe} partial but no matched cwes"
            assert row.cwe not in row.matched_cwes


def test_every_top25_entry_appears_once():
    report = build_report()
    assert len(report.top25) == 25
    assert len({r.cwe for r in report.top25}) == 25
    assert {r.cwe for r in report.top25} == {e.cwe for e in CWE_TOP25_2023}


# --- OWASP mapping ----------------------------------------------------------


def test_owasp_injection_and_crypto_covered():
    report = build_report()
    by_id = {r.ident: r for r in report.owasp}
    assert by_id["A03"].status == COVERED
    assert by_id["A02"].status == COVERED
    assert "CWE-89" in by_id["A03"].covered_cwes


def test_owasp_components_covered_via_sca_capability():
    report = build_report()
    by_id = {r.ident: r for r in report.owasp}
    assert by_id["A06"].status == COVERED
    assert "sca" in by_id["A06"].detectors


def test_owasp_misconfig_covered_includes_iac():
    report = build_report()
    by_id = {r.ident: r for r in report.owasp}
    assert by_id["A05"].status == COVERED
    assert "iac" in by_id["A05"].detectors


def test_owasp_insecure_design_still_not_covered():
    report = build_report()
    by_id = {r.ident: r for r in report.owasp}
    assert by_id["A04"].status == NONE


def test_owasp_ssrf_now_covered():
    report = build_report()
    by_id = {r.ident: r for r in report.owasp}
    assert by_id["A10"].status == COVERED
    assert "CWE-918" in by_id["A10"].covered_cwes


def test_every_owasp_entry_appears_once():
    report = build_report()
    assert len(report.owasp) == 10
    assert {r.ident for r in report.owasp} == {e.ident for e in OWASP_TOP10_2021}


# --- coverage reacts to the live catalogue ----------------------------------


def test_removing_a_detector_drops_coverage():
    """The matrix is gated on the live catalogue, not a static assertion."""
    cat = build_catalog()
    # Drop SQL injection from a *copy* of the catalogue and rebuild.
    trimmed = Catalog(cwes={k: v for k, v in cat.cwes.items() if k != "CWE-89"},
                      owasp_bases=dict(cat.owasp_bases))
    report = build_report_from(trimmed)
    by_cwe = {r.cwe: r for r in report.top25}
    assert by_cwe["CWE-89"].status == NONE


# --- counts and serialization -----------------------------------------------


def test_counts_sum_to_totals():
    report = build_report()
    t = report.top25_counts()
    o = report.owasp_counts()
    assert sum(t.values()) == 25
    assert sum(o.values()) == 10


def test_to_json_is_valid_and_has_disclaimer():
    report = build_report()
    data = json.loads(report.to_json())
    assert data["catalog_cwe_count"] >= 25
    assert "static" in data["disclaimer"].lower()
    assert data["standard_versions"]["cwe_top25"] == "2023"
    assert data["standard_versions"]["owasp_top10"] == "2021"


def test_markdown_renders_both_tables_and_honesty_note():
    report = build_report()
    md = report.to_markdown()
    assert "CWE Top 25 (2023)" in md
    assert "OWASP Top 10 (2021)" in md
    assert "cia benchmark" in md  # cross-reference to quality measurement
    assert "static" in md.lower()
    # does not over-claim
    assert "catches every instance" in md


def test_covered_rows_always_list_a_detector():
    report = build_report()
    for row in report.top25:
        if row.status in (COVERED, PARTIAL):
            assert row.detectors, f"{row.cwe} is {row.status} but lists no detector"
    for row in report.owasp:
        if row.status == COVERED:
            assert row.detectors, f"{row.ident} is covered but lists no detector"
