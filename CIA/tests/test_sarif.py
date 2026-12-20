"""Tests for SARIF 2.1.0 export (cia.reporting.sarif.build_sarif)."""

from __future__ import annotations

from cia.reporting.sarif import SARIF_VERSION, build_sarif


def _finding(**kw):
    base = {
        "rule_id": "CIA-SEC-SSRF-PY",
        "path": "app/x.py",
        "line": 10,
        "severity": "high",
        "category": "ssrf",
        "title": "Server-side request forgery",
        "description": "User input reaches an HTTP client.",
        "remediation": "Validate and allow-list the destination host.",
        "evidence": 'requests.get("http://" + host)',
        "cwe": "CWE-918",
        "scanner": "cia",
        "fingerprint": "abc123def456",
    }
    base.update(kw)
    return base


def test_top_level_shape():
    doc = build_sarif([_finding()], tool_version="9.9.9")
    assert doc["version"] == SARIF_VERSION
    assert doc["$schema"].endswith("sarif-2.1.0.json")
    assert len(doc["runs"]) == 1
    driver = doc["runs"][0]["tool"]["driver"]
    assert driver["name"] == "CIA"
    assert driver["version"] == "9.9.9"
    assert driver["informationUri"]
    assert doc["runs"][0]["columnKind"] == "utf16CodeUnits"


def test_empty_findings_is_valid():
    doc = build_sarif([])
    run = doc["runs"][0]
    assert run["results"] == []
    assert run["tool"]["driver"]["rules"] == []
    # version is omitted (not empty-string) when not supplied
    assert "version" not in run["tool"]["driver"]


def test_result_location_and_fingerprint():
    doc = build_sarif([_finding()])
    res = doc["runs"][0]["results"][0]
    assert res["ruleId"] == "CIA-SEC-SSRF-PY"
    assert res["ruleIndex"] == 0
    assert res["level"] == "error"  # high -> error
    loc = res["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "app/x.py"
    assert loc["region"]["startLine"] == 10
    assert res["partialFingerprints"]["ciaStableFingerprint/v1"] == "abc123def456"
    assert res["properties"]["security-severity"] == "8.0"
    assert res["properties"]["cia-scanner"] == "cia"


def test_severity_to_level_and_security_severity():
    cases = {
        "critical": ("error", "9.5"),
        "high": ("error", "8.0"),
        "medium": ("warning", "5.0"),
        "low": ("note", "3.0"),
        "info": ("note", "0.0"),
    }
    for sev, (level, secsev) in cases.items():
        doc = build_sarif([_finding(severity=sev)])
        res = doc["runs"][0]["results"][0]
        assert res["level"] == level, sev
        assert res["properties"]["security-severity"] == secsev, sev


def test_rule_carries_cwe_tag_and_helpuri():
    doc = build_sarif([_finding()])
    rule = doc["runs"][0]["tool"]["driver"]["rules"][0]
    assert rule["id"] == "CIA-SEC-SSRF-PY"
    assert "security" in rule["properties"]["tags"]
    assert "external/cwe/cwe-918" in rule["properties"]["tags"]
    assert "ssrf" in rule["properties"]["tags"]
    assert rule["helpUri"] == "https://cwe.mitre.org/data/definitions/918.html"
    assert rule["help"]["text"].startswith("Validate")
    assert rule["defaultConfiguration"]["level"] == "error"
    assert rule["properties"]["security-severity"] == "8.0"
    assert rule["fullDescription"]["text"] == "User input reaches an HTTP client."


def test_rules_are_deduped_by_rule_id():
    f1 = _finding(path="a.py", line=1, fingerprint="fp1")
    f2 = _finding(path="b.py", line=2, fingerprint="fp2")
    doc = build_sarif([f1, f2])
    rules = doc["runs"][0]["tool"]["driver"]["rules"]
    results = doc["runs"][0]["results"]
    assert len(rules) == 1  # same rule_id -> one rule object
    assert len(results) == 2
    assert {r["ruleIndex"] for r in results} == {0}


def test_multiple_rules_get_distinct_indices():
    f1 = _finding(rule_id="CIA-SEC-SSRF-PY", fingerprint="fp1")
    f2 = _finding(rule_id="CIA-SEC-SQLI-PY", cwe="CWE-89", category="sql_injection", fingerprint="fp2")
    doc = build_sarif([f1, f2])
    rules = doc["runs"][0]["tool"]["driver"]["rules"]
    results = doc["runs"][0]["results"]
    assert [r["id"] for r in rules] == ["CIA-SEC-SSRF-PY", "CIA-SEC-SQLI-PY"]
    assert results[0]["ruleIndex"] == 0
    assert results[1]["ruleIndex"] == 1
    # the second rule's CWE helpUri reflects its own CWE
    assert rules[1]["helpUri"].endswith("/89.html")


def test_missing_line_defaults_to_one():
    for bad in (None, 0, -5, "nope"):
        doc = build_sarif([_finding(line=bad)])
        region = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"]
        assert region["startLine"] == 1


def test_message_includes_title_and_evidence():
    doc = build_sarif([_finding()])
    text = doc["runs"][0]["results"][0]["message"]["text"]
    assert "Server-side request forgery" in text
    assert "requests.get" in text


def test_message_without_evidence_is_just_title():
    doc = build_sarif([_finding(evidence="")])
    text = doc["runs"][0]["results"][0]["message"]["text"]
    assert text == "Server-side request forgery"


def test_no_cwe_means_no_helpuri_or_cwe_tag():
    doc = build_sarif([_finding(cwe=None)])
    rule = doc["runs"][0]["tool"]["driver"]["rules"][0]
    assert "helpUri" not in rule
    assert not any(t.startswith("external/cwe/") for t in rule["properties"]["tags"])


def test_missing_path_falls_back_to_placeholder():
    doc = build_sarif([_finding(path=None)])
    uri = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert uri == "UNKNOWN"


def test_long_evidence_is_truncated_in_message():
    doc = build_sarif([_finding(evidence="x" * 500)])
    text = doc["runs"][0]["results"][0]["message"]["text"]
    assert "…" in text
    assert len(text) < 300


def test_fix_guidance_populates_rule_help_and_result_property():
    doc = build_sarif([_finding(fix_guidance="Parameterise the query.", fix_summary="Use bound params")])
    rule = doc["runs"][0]["tool"]["driver"]["rules"][0]
    res = doc["runs"][0]["results"][0]
    assert rule["help"]["text"] == "Parameterise the query."  # curated guidance wins over remediation
    assert res["properties"]["suggestedFix"] == "Use bound params"


def test_remediation_used_as_help_when_no_fix_guidance():
    doc = build_sarif([_finding(fix_guidance="")])
    rule = doc["runs"][0]["tool"]["driver"]["rules"][0]
    assert rule["help"]["text"].startswith("Validate")  # falls back to remediation
