"""Parsers for optional external tools, using synthetic tool output (the tools themselves are not required)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

from cia.security.external import gitleaks_config, map_severity, parse_checkov, parse_gitleaks, parse_osv, parse_semgrep, parse_trivy, parse_trivy_version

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


def _ctx_with_excludes(dirs):
    return SimpleNamespace(settings=SimpleNamespace(analysis=SimpleNamespace(excluded_dir_names=list(dirs))))


def test_gitleaks_config_excludes_vendor_and_cache_dirs(tmp_path):
    """Regression: gitleaks must honour the pipeline's directory exclusions. Without a config it scans
    the whole tree (virtualenvs, __pycache__, vendored code) that semgrep and CIA's own scanners skip."""
    ctx = _ctx_with_excludes(["node_modules", ".venv", "__pycache__", "third-party", ".git"])
    cfg = gitleaks_config(ctx, tmp_path)
    assert cfg is not None and cfg.exists()
    data = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert data["extend"]["useDefault"] is True  # keeps the built-in secret rules
    patterns = data["allowlist"]["paths"]
    assert len(patterns) == 5

    def allowlisted(path: str) -> bool:
        return any(re.search(p, path) for p in patterns)

    # excluded directories at any depth are skipped
    assert allowlisted("proj/.venv/lib/python3.11/site-packages/boto3/creds.py")
    assert allowlisted("node_modules/pkg/index.js")
    assert allowlisted("cia/core/__pycache__/masking.cpython-311.pyc")
    assert allowlisted("a/third-party/x.py")  # '-' and the dir name are treated literally
    assert allowlisted(".git/config")
    # real source under the project is NOT allowlisted
    assert not allowlisted("cia/security/rules.py")
    assert not allowlisted("src/app/venv_helper.py")  # substring of a name, not a path segment


def test_gitleaks_config_none_when_no_excludes(tmp_path):
    assert gitleaks_config(_ctx_with_excludes([]), tmp_path) is None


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


def test_osv_parser_live_sca():
    data = {"results": [{
        "source": {"path": str(ROOT / "svc/requirements.txt"), "type": "lockfile"},
        "packages": [{
            "package": {"name": "requests", "version": "2.19.1", "ecosystem": "PyPI", "purl": "pkg:pypi/requests@2.19.1"},
            "groups": [{"ids": ["PYSEC-2018-28", "GHSA-x84v-xcm2-53pg"],
                        "aliases": ["CVE-2018-18074", "GHSA-x84v-xcm2-53pg", "PYSEC-2018-28"], "max_severity": "7.5"}],
            "vulnerabilities": [{"id": "PYSEC-2018-28", "summary": "Requests before 2.20.0 sends auth to redirect host",
                                 "details": "Long details here.",
                                 "affected": [{"ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.20.0"}]}]}]}],
        }],
    }]}
    out = parse_osv(data, ROOT)
    assert len(out) == 1
    f = out[0]
    assert f["path"] == "svc/requirements.txt" and f["scanner"] == "osv-scanner"
    assert f["finding_class"] == "dependency" and f["category"] == "vulnerable_dependency"
    assert f["severity"] == "high"  # CVSS 7.5 -> high
    assert f["rule_id"] == "OSV-CVE-2018-18074"  # a CVE alias is preferred as the display id
    assert "2.20.0" in f["remediation"]
    assert f["metadata"]["package"] == "requests" and f["metadata"]["fixed"] == "2.20.0"
    assert {"CVE-2018-18074", "PYSEC-2018-28", "GHSA-x84v-xcm2-53pg"} <= set(f["metadata"]["ids"])


def test_curated_fallback_dedup_logic():
    from cia.security.phase import curated_superseded_by_live

    live = {"requests": {"CVE-2023-32681", "GHSA-J8R2-6X86-Q33Q"}, "lodash": {"CVE-2021-23337"}}
    curated = [
        (1, "requests", {"CVE-2023-32681"}),   # same package + id as a live finding -> superseded
        (2, "lodash", {"CVE-2021-23337"}),      # superseded
        (3, "pyyaml", {"CVE-2020-14343"}),      # no live finding for pyyaml -> kept
        (4, "requests", {"CVE-2099-00000"}),    # same package, different id -> kept
    ]
    assert sorted(curated_superseded_by_live(curated, live)) == [1, 2]


def test_vuln_ids_union():
    from cia.security.phase import _vuln_ids

    assert _vuln_ids({"ids": ["cve-2021-1"], "aliases": ["GHSA-x"], "vulnerability_id": "CVE-2021-2", "advisory": "CVE-2021-3"}) == {
        "CVE-2021-1", "GHSA-X", "CVE-2021-2", "CVE-2021-3"}


def test_plan_calibration_cross_tool_merge():
    from cia.security.phase import PHASE_SCANNERS, plan_calibration

    rec = lambda sc: sc in PHASE_SCANNERS  # noqa: E731 - test helper
    findings = [
        # static 'cia' + semgrep flag the same line/CWE -> merge, keep cia (not re-created), bump severity+confidence
        {"id": 1, "scanner": "cia", "path": "a.py", "line": 7, "cwe": "CWE-502", "severity": "medium", "confidence": "medium"},
        {"id": 2, "scanner": "semgrep", "path": "a.py", "line": 7, "cwe": "CWE-502", "severity": "high", "confidence": "medium"},
        # gitleaks + cia secret at the same place -> merge, keep cia
        {"id": 4, "scanner": "gitleaks", "path": "c.env", "line": 1, "cwe": "CWE-798", "severity": "high", "confidence": "medium"},
        {"id": 5, "scanner": "cia", "path": "c.env", "line": 1, "cwe": "CWE-798", "severity": "high", "confidence": "low"},
        # lone finding -> untouched
        {"id": 3, "scanner": "cia", "path": "b.py", "line": 3, "cwe": "CWE-89", "severity": "high", "confidence": "low"},
        # same scanner twice -> NOT corroboration, no merge
        {"id": 6, "scanner": "semgrep", "path": "d.py", "line": 9, "cwe": "CWE-95", "severity": "low", "confidence": "low"},
        {"id": 7, "scanner": "semgrep", "path": "d.py", "line": 9, "cwe": "CWE-95", "severity": "low", "confidence": "low"},
    ]
    updates, deletes = plan_calibration(findings, rec)
    assert sorted(deletes) == [2, 4]  # only the re-creatable duplicates
    assert updates[1]["severity"] == "high" and updates[1]["confidence"] == "high"
    assert updates[1]["corroborated_by"] == ["cia", "semgrep"] and updates[1]["merged_count"] == 2
    assert updates[5]["corroborated_by"] == ["cia", "gitleaks"]
    assert 3 not in updates and 6 not in updates and 7 not in updates  # lone + single-scanner groups untouched


def test_plan_calibration_all_recreatable_and_guards():
    from cia.security.phase import plan_calibration

    rec = lambda sc: True  # noqa: E731 - everything re-creatable here
    findings = [
        {"id": 10, "scanner": "semgrep", "path": "x.py", "line": 2, "cwe": "CWE-78", "severity": "medium", "confidence": "low"},
        {"id": 11, "scanner": "trivy", "path": "x.py", "line": 2, "cwe": "CWE-78", "severity": "critical", "confidence": "high"},
        # no line -> never grouped
        {"id": 12, "scanner": "osv-scanner", "path": "req.txt", "line": None, "cwe": "CWE-400", "severity": "high", "confidence": "high"},
    ]
    updates, deletes = plan_calibration(findings, rec)
    assert deletes == [11]  # survivor is the lowest id (10), the other re-creatable dup is removed
    assert updates[10]["severity"] == "critical"  # max severity wins
    assert 12 not in updates  # a finding without a line is not merged


def test_checkov_parser_misconfigurations():
    data = [
        {"check_type": "dockerfile", "results": {"failed_checks": [
            {"check_id": "CKV_DOCKER_3", "check_name": "Ensure a user is created", "severity": None,
             "file_abs_path": str(ROOT / "svc/Dockerfile"), "file_line_range": [1, 4], "resource": "svc/Dockerfile.FROM",
             "guideline": "Add a non-root USER."}]}},
        {"check_type": "terraform", "results": {"failed_checks": [
            {"check_id": "CKV_AWS_24", "check_name": "Security group allows 0.0.0.0/0 on port 22", "severity": "HIGH",
             "file_abs_path": str(ROOT / "infra/main.tf"), "file_line_range": [5, 12], "resource": "aws_security_group.sg"}]}},
    ]
    out = parse_checkov(data, ROOT)
    assert len(out) == 2
    by = {o["rule_id"]: o for o in out}
    d = by["CHECKOV-CKV_DOCKER_3"]
    assert d["path"] == "svc/Dockerfile" and d["line"] == 1 and d["finding_class"] == "misconfiguration"
    assert d["category"] == "misconfiguration" and d["severity"] == "medium"  # no severity -> default medium
    assert "non-root USER" in d["remediation"] and d["scanner"] == "checkov"
    tf = by["CHECKOV-CKV_AWS_24"]
    assert tf["path"] == "infra/main.tf" and tf["line"] == 5 and tf["severity"] == "high"  # HIGH -> high
    assert tf["metadata"]["framework"] == "terraform"


def test_checkov_parser_single_block_and_empty():
    # a single dict (not a list) is accepted; no failed_checks -> no findings
    assert parse_checkov({"check_type": "kubernetes", "results": {"failed_checks": []}}, ROOT) == []
    assert parse_checkov(None, ROOT) == []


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


def test_tool_candidates_prefer_executable_on_windows():
    """On Windows a pip console script exists both as ``name`` (a plain entry-point script, which cannot be
    executed - "[WinError 193] %1 is not a valid Win32 application") and ``name.exe``; the .exe must win.
    On POSIX the plain name is the executable and comes first."""
    from cia.services.toolcheck import _tool_candidates

    win = _tool_candidates("checkov", True)
    assert win[0] == "checkov.exe"          # a real launcher is tried before the extension-less script
    assert win.index("checkov.exe") < win.index("checkov")
    assert win == ["checkov.exe", "checkov.cmd", "checkov.bat", "checkov"]
    assert _tool_candidates("checkov", False)[0] == "checkov"  # POSIX: the plain name is the executable
