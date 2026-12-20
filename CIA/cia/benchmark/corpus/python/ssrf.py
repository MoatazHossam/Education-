"""Benchmark corpus — server-side request forgery (CWE-918)."""

import requests
from urllib.request import urlopen


def vuln_concat(host):
    return requests.get("http://" + host + "/status")  # BENCH-VULN: ssrf cwe=CWE-918


def vuln_fstring(host):
    return requests.get(f"http://{host}/status")  # BENCH-VULN: ssrf cwe=CWE-918


def vuln_taint_from_request(request):
    target = request.args.get("url")
    return urlopen(target).read()  # BENCH-VULN: ssrf cwe=CWE-918


def safe_static(_):
    return requests.get("https://api.example.com/health")  # BENCH-SAFE: ssrf


def safe_constant(cfg):
    return requests.get(cfg.API_URL)  # BENCH-SAFE: ssrf
