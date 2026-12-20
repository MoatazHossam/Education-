"""Benchmark corpus — incorrect default permissions (CWE-276)."""

import os


def vuln_world_writable(path):
    os.chmod(path, 0o777)  # BENCH-VULN: insecure_permissions cwe=CWE-276


def vuln_permissive_umask():
    os.umask(0)            # BENCH-VULN: insecure_permissions cwe=CWE-276


def safe_owner_only(path):
    os.chmod(path, 0o640)  # BENCH-SAFE: insecure_permissions
