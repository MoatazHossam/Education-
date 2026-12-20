"""Benchmark corpus — insecure cryptography: fast hash used for passwords (CWE-916/327)."""

import hashlib


def vuln_md5_password(password):
    return hashlib.md5(password.encode()).hexdigest()  # BENCH-VULN: insecure_crypto cwe=CWE-916


def vuln_sha1_password(password):
    return hashlib.sha1(password.encode()).hexdigest()  # BENCH-VULN: insecure_crypto cwe=CWE-916


def safe_sha256_checksum(data):
    return hashlib.sha256(data).hexdigest()  # BENCH-SAFE: insecure_crypto
