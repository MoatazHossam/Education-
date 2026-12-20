"""Benchmark corpus — JWT signature verification disabled (CWE-347)."""

import jwt


def vuln_no_verify(tok):
    return jwt.decode(tok, options={"verify_signature": False})  # BENCH-VULN: weak_authentication cwe=CWE-347


def safe_verify(tok, key):
    return jwt.decode(tok, key, algorithms=["HS256"])  # BENCH-SAFE: weak_authentication
