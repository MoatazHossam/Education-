"""The bundled Semgrep ruleset (config/semgrep/cia-rules.yml).

The structural test runs everywhere (no semgrep binary needed) and guards the metadata CIA relies on
(cia_severity / confidence / cwe / category / remediation). The scan test runs only where semgrep is
installed - it validates that the rules parse and fire on vulnerable fixtures without false positives on
safe code.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

RULES_FILE = Path(__file__).resolve().parents[1] / "config" / "semgrep" / "cia-rules.yml"
ALLOWED_LANGS = {"python", "javascript", "typescript", "java", "csharp", "php", "go", "ruby", "c", "cpp", "kotlin", "scala", "rust"}
ALLOWED_SEVERITY = {"ERROR", "WARNING", "INFO"}
CONF = {"high", "medium", "low"}
CIA_SEV = {"critical", "high", "medium", "low", "info"}


def _rules() -> list[dict]:
    data = yaml.safe_load(RULES_FILE.read_text(encoding="utf-8"))
    return data["rules"]


def test_ruleset_structure_and_metadata():
    rules = _rules()
    assert len(rules) >= 25, "ruleset should have grown with the P1-2 packs"
    ids = [r["id"] for r in rules]
    assert len(ids) == len(set(ids)), "duplicate rule ids"
    for r in rules:
        rid = r["id"]
        assert rid.startswith("cia-"), rid
        langs = r.get("languages") or []
        assert langs and set(langs) <= ALLOWED_LANGS, (rid, langs)
        assert r.get("severity") in ALLOWED_SEVERITY, (rid, r.get("severity"))
        assert r.get("message"), rid
        # each rule carries exactly one top-level matcher
        assert sum(k in r for k in ("pattern", "patterns", "pattern-either")) == 1, rid
        md = r.get("metadata") or {}
        assert md.get("category"), rid
        assert re.fullmatch(r"CWE-\d+", str(md.get("cwe", ""))), (rid, md.get("cwe"))
        assert md.get("confidence") in CONF, (rid, md.get("confidence"))
        assert md.get("cia_severity") in CIA_SEV, (rid, md.get("cia_severity"))
        assert md.get("remediation"), rid


def test_language_coverage():
    langs = {ln for r in _rules() for ln in r["languages"]}
    assert {"python", "javascript", "typescript", "java", "csharp", "php", "go"} <= langs


VULN = {
    "vuln.py": "import os, hashlib, ssl, tempfile, jwt\n"
               "os.system(cmd)\nhashlib.md5(data)\napp.run(debug=True)\n"
               "ctx = ssl._create_unverified_context()\njwt.decode(tok, verify=False)\ntempfile.mktemp()\n",
    "vuln.go": "package main\nimport (\"crypto/md5\"; \"crypto/tls\")\n"
               "func main() {\n _ = &tls.Config{InsecureSkipVerify: true}\n _ = md5.New()\n}\n",
    "vuln.php": "<?php\nsystem($_GET[\"cmd\"]);\n",
    "safe.py": "import os, hashlib\nos.system(\"ls -la\")\nh = hashlib.md5(data, usedforsecurity=False)\n",
}


def test_semgrep_rules_fire_and_validate(tmp_path):
    semgrep = shutil.which("semgrep")
    if not semgrep:
        pytest.skip("semgrep is not installed")
    for name, body in VULN.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    out = tmp_path / "out.json"
    env = {"SEMGREP_SEND_METRICS": "off", "SEMGREP_ENABLE_VERSION_CHECK": "0", "PATH": "/usr/bin:/bin:/usr/local/bin"}
    cp = subprocess.run(
        [semgrep, "scan", "--config", str(RULES_FILE), "--metrics=off", "--disable-version-check",
         "--json", "--quiet", "--output", str(out), str(tmp_path)],
        capture_output=True, text=True, env={**env}, timeout=300,
    )
    assert cp.returncode in (0, 1), cp.stderr[-800:]
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data.get("errors") == [], data.get("errors")  # the config parses cleanly
    fired = {r["check_id"].split(".")[-1] for r in data["results"]}
    expected = {"cia-python-os-system-nonliteral", "cia-python-weak-hash", "cia-python-ssl-unverified",
                "cia-python-jwt-verify-disabled", "cia-go-insecure-tls", "cia-go-weak-hash", "cia-php-command-request"}
    assert expected <= fired, sorted(expected - fired)
    safe_hits = [r for r in data["results"] if r["path"].endswith("safe.py")]
    assert not safe_hits, [r["check_id"] for r in safe_hits]  # literal command + usedforsecurity=False are not flagged
