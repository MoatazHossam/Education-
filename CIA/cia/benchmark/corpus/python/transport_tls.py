"""Benchmark corpus — disabled TLS verification (CWE-295)."""

import requests


def vuln_verify_false(url):
    return requests.get(url, verify=False)  # BENCH-VULN: insecure_transport cwe=CWE-295


def safe_verify_true(url):
    return requests.get(url, verify=True)  # BENCH-SAFE: insecure_transport
