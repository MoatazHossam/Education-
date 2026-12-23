"""Portfolio security risk score (heuristic) and its band. See cia/security/phase.portfolio_risk."""

from __future__ import annotations

from cia.security.phase import portfolio_risk, risk_band


def _f(severity, confidence="high"):
    return (severity, confidence, "potential_vulnerability", "vulnerability", "CIA-X")


def test_empty_is_zero_low():
    r = portfolio_risk([])
    assert r["portfolio_risk_index"] == 0.0 and r["band"] == "low"
    assert r["total_findings"] == 0 and r["projects_at_risk"] == 0
    assert "Absence of findings" in r["statement"]


def test_band_thresholds():
    assert risk_band(0, False) == "low"
    assert risk_band(19.9, False) == "low"
    assert risk_band(20, False) == "medium"
    assert risk_band(49.9, False) == "medium"
    assert risk_band(50, False) == "high"
    assert risk_band(5, True) == "critical"       # any critical finding forces 'critical'
    assert risk_band(99, False) == "high"


def test_critical_finding_forces_critical_band():
    r = portfolio_risk([_f("critical")])
    assert r["band"] == "critical" and r["by_severity"]["critical"] == 1


def test_more_and_worse_findings_raise_the_index_monotonically():
    one_low = portfolio_risk([_f("low")])["portfolio_risk_index"]
    one_high = portfolio_risk([_f("high")])["portfolio_risk_index"]
    many_high = portfolio_risk([_f("high")] * 5)["portfolio_risk_index"]
    assert 0 < one_low < one_high < many_high <= 100


def test_confidence_lowers_the_contribution():
    hi = portfolio_risk([_f("high", "high")])["portfolio_risk_index"]
    lo = portfolio_risk([_f("high", "low")])["portfolio_risk_index"]
    assert lo < hi


def test_projects_at_risk_is_passed_through():
    r = portfolio_risk([_f("high")], projects_at_risk=3)
    assert r["projects_at_risk"] == 3
