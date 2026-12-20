"""Benchmark corpus — debug exposure (CWE-489), Flask debug server."""

from flask import Flask

app = Flask(__name__)


def run_vuln():
    app.run(host="0.0.0.0", debug=True)    # BENCH-VULN: debug_exposure cwe=CWE-489


def run_safe():
    app.run(host="127.0.0.1", debug=False)  # BENCH-SAFE: debug_exposure
