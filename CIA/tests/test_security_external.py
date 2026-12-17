"""Parsers for optional external tools, using synthetic tool output (the tools themselves are not required)."""

from __future__ import annotations

import json
from pathlib import Path

from cia.security.external import map_severity, parse_gitleaks, parse_semgrep, parse_trivy, parse_trivy_version

ROOT = Path("/work/run/extracted")
FAKE = "Zq8" + "Lm2" + "Xv9" + "Rt4" + "Pk7"


def test_gitleaks_parser_masks_and_relativises():
    data = [{"RuleID": "generic-api-key", "File": str(ROOT / "svc/.env"), "StartLine": 3, "Description": "Generic API Key",
             "Match": f"API_KEY={FAKE}", "Secret": FAKE, "Entropy": 4.1}]
    out = parse_gitleaks(data, ROOT)
    assert len(out) == 1
    f = out[0]
    assert f["path"] == "svc/.env" and f["line"] == 3 and f["rule_id"] == "GITLEAKS-generic-api-key"
    assert FAKE not in json.dumps(f)
    assert f["scanner"] == "gitleaks" and f["finding_class"] == "secret"


def test_semgrep_parser():
    data = {"results": [{"check_id": "config.semgrep.cia-python-yaml-unsafe-load", "path": "app/x.py", "start": {"line": 7},
                         "extra": {"message": "yaml.load without a safe Loader", "severity": "ERROR", "lines": "cfg = yaml.load(f)",
                                   "metadata": {"category": "deserialization", "cwe": "CWE-502", "confidence": "high", "cia_severity": "high"}}}],
            "errors": []}
    out = parse_semgrep(data, ROOT)
    assert out[0]["path"] == "app/x.py" and out[0]["line"] == 7
    assert out[0]["rule_id"] == "SEMGREP-cia-python-yaml-unsafe-load"
    assert out[0]["severity"] == "high" and out[0]["cwe"] == "CWE-502"


def test_trivy_parser_vuln_misconfig_secret():
    data = {"Results": [
        {"Target": "web/package-lock.json", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-2021-23337", "PkgName": "lodash", "InstalledVersion": "4.17.15", "FixedVersion": "4.17.21",
             "Severity": "HIGH", "Title": "Command injection"}]},
        {"Target": "Dockerfile", "Misconfigurations": [
            {"ID": "DS002", "Title": "Image user should not be 'root'", "Severity": "HIGH", "Message": "Specify a USER",
             "CauseMetadata": {"StartLine": 1}}]},
        {"Target": "cfg/app.yml", "Secrets": [{"RuleID": "aws-access-key-id", "Title": "AWS Access Key ID", "Severity": "CRITICAL",
                                               "StartLine": 4, "Match": "key: ****"}]},
    ]}
    out = parse_trivy(data, ROOT)
    kinds = sorted(o["finding_class"] for o in out)
    assert kinds == ["dependency", "misconfiguration", "secret"]
    v = [o for o in out if o["finding_class"] == "dependency"][0]
    assert v["severity"] == "high" and "4.17.21" in v["remediation"]


def test_trivy_version_db_metadata():
    text = json.dumps({"Version": "0.58.0", "VulnerabilityDB": {"Version": 2, "UpdatedAt": "2026-11-30T06:12:00Z", "NextUpdate": "2026-12-01T06:12:00Z"}})
    info = parse_trivy_version(text)
    assert info["version"] == "0.58.0"
    assert info["vulnerability_db"]["UpdatedAt"].startswith("2026-11-30")
    assert parse_trivy_version("not json") == {}


def test_map_severity():
    assert map_severity("ERROR") == "high"
    assert map_severity("WARNING") == "medium"
    assert map_severity("CRITICAL") == "critical"
    assert map_severity(None) == "medium"


def test_pick_version_syft_multiline():
    """syft prints 'Application: syft' then 'Version: X'; take the Version line, not line 0."""
    from cia.services.toolcheck import _pick_version

    syft_out = "Application:    syft\nVersion:        1.0.1\nBuildDate:      2024-03-06T19:51:27Z\nGitCommit:      1b121ac"
    assert _pick_version("syft", syft_out) == "1.0.1"
    # Single-line tools keep their first line unchanged.
    assert _pick_version("gitleaks", "8.18.4") == "8.18.4"
    assert _pick_version("semgrep", "1.189.0\n") == "1.189.0"
    assert _pick_version("syft", "") is None
