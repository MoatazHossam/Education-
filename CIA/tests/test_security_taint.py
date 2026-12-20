"""Intraprocedural Python taint analysis (security roadmap P2-1)."""

from __future__ import annotations

from cia.core.config import CIASettings
from cia.security.scanner import scan_text
from cia.security.taint import analyze_python_taint
from tests.test_security_secrets import _task


def rules(src: str) -> list[str]:
    return sorted(r.rule_id for r in analyze_python_taint(src))


# ------------------------------------------------------------------ data flow fires
def test_sqli_string_building():
    assert rules('def v(request):\n cur.execute("SELECT * FROM u WHERE n=" + request.form["n"])\n') == ["CIA-TAINT-SQLI"]
    assert rules('def v(request):\n q = f"SELECT {request.args[\'n\']}"\n cur.execute(q)\n') == ["CIA-TAINT-SQLI"]
    assert rules('def v(request):\n cur.execute("SELECT %s" % request.args["n"])\n') == ["CIA-TAINT-SQLI"]
    assert rules('def v(request):\n cur.execute("SELECT {}".format(request.args["n"]))\n') == ["CIA-TAINT-SQLI"]


def test_command_and_code_injection():
    assert rules('import os\ndef v(request):\n os.system("ping " + request.args["h"])\n') == ["CIA-TAINT-CMDI"]
    assert rules('import os\ndef v(request):\n os.popen(request.args["c"])\n') == ["CIA-TAINT-CMDI"]
    assert rules('import subprocess\ndef v(request):\n subprocess.run("ls " + request.args["d"], shell=True)\n') == ["CIA-TAINT-CMDI"]
    assert rules('import subprocess\ndef v(request):\n subprocess.getoutput(request.args["c"])\n') == ["CIA-TAINT-CMDI"]
    assert rules('def v(request):\n eval(request.args["x"])\n') == ["CIA-TAINT-CODE"]


def test_input_source_and_multi_statement_flow():
    assert rules('import os\ndef v():\n name = input()\n cmd = "echo " + name\n os.system(cmd)\n') == ["CIA-TAINT-CMDI"]


def test_ssrf_request_sinks_fire():
    assert rules('import requests\ndef v(request):\n requests.get(request.args["url"])\n') == ["CIA-TAINT-SSRF"]
    assert rules('import httpx\ndef v(request):\n httpx.post(request.args["u"], data={})\n') == ["CIA-TAINT-SSRF"]
    # requests.request(method, url) -> the URL is the second positional argument.
    assert rules('import requests\ndef v(request):\n requests.request("GET", request.args["u"])\n') == ["CIA-TAINT-SSRF"]
    # urlopen, both import styles, via a multi-statement flow.
    assert rules('from urllib.request import urlopen\ndef v(request):\n u = request.args["u"]\n urlopen(u)\n') == ["CIA-TAINT-SSRF"]
    assert rules('import urllib.request\ndef v(request):\n urllib.request.urlopen(request.args["u"])\n') == ["CIA-TAINT-SSRF"]


def test_ssrf_constant_url_is_safe():
    assert rules('import requests\ndef v():\n requests.get("https://api.example.com/health")\n') == []
    assert rules('import requests\ndef v(cfg):\n requests.get(cfg.API_URL)\n') == []


# ------------------------------------------------------------------ safe code is NOT flagged
def test_parameterised_query_is_safe():
    assert rules('def v(request):\n cur.execute("SELECT * FROM u WHERE n=%s", (request.form["n"],))\n') == []


def test_sanitised_and_constant_are_safe():
    assert rules('def v(request):\n i = int(request.args["id"])\n cur.execute(f"SELECT * FROM u WHERE id={i}")\n') == []
    assert rules('import os\ndef v():\n cur.execute("SELECT 1")\n os.system("ls -la")\n') == []
    assert rules('import shlex, os\ndef v(request):\n os.system("ls " + shlex.quote(request.args["d"]))\n') == []


def test_subprocess_without_shell_is_safe():
    assert rules('import subprocess\ndef v(request):\n subprocess.run(["ls", request.args["d"]])\n') == []


def test_intraprocedural_only_does_not_cross_functions():
    src = ('def get(request):\n return request.args["x"]\n'
           'def v(request):\n y = get(request)\n cur.execute("SELECT " + y)\n')
    assert rules(src) == []  # taint is not followed across the get() call (interprocedural is P3-2)


def test_reassignment_clears_taint():
    src = ('def v(request):\n x = request.args["n"]\n x = "safe-constant"\n cur.execute("SELECT " + x)\n')
    assert rules(src) == []


def test_syntax_error_yields_no_findings():
    assert analyze_python_taint("def (:\n  oops") == []


# ------------------------------------------------------------------ integration through scan_text
def test_taint_finding_flows_through_scan_text():
    src = 'def v(request):\n cur.execute("DELETE FROM u WHERE id=" + request.args["id"])\n'
    recs = scan_text(src, None, _task("app/views.py", "Python"), CIASettings())
    taint = [r for r in recs if r.rule_id == "CIA-TAINT-SQLI"]
    assert taint and taint[0].finding_class == "vulnerability" and taint[0].cwe == "CWE-89"
    assert taint[0].scanner == "cia" and taint[0].metadata.get("analysis") == "intraprocedural_taint"
