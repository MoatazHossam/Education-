"""Benchmark corpus — code injection via dynamic evaluation (CWE-95)."""

import ast


def vuln_eval(expr):
    return eval(expr)  # BENCH-VULN: code_injection cwe=CWE-95


def vuln_exec(src):
    exec(src)  # BENCH-VULN: code_injection cwe=CWE-95


def safe_literal_eval(expr):
    return ast.literal_eval(expr)  # BENCH-SAFE: code_injection


def safe_json(expr):
    import json
    return json.loads(expr)  # BENCH-SAFE: code_injection
