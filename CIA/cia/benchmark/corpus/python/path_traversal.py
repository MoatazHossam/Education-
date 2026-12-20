"""Benchmark corpus — path traversal from request data (CWE-22)."""

import os

from flask import request, send_file


def vuln_send_request(_):
    return send_file(request.args["f"])  # BENCH-VULN: path_traversal cwe=CWE-22


def safe_fixed_path(_):
    return send_file(os.path.join("/data", "fixed.txt"))  # BENCH-SAFE: path_traversal
