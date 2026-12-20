"""Benchmark corpus — debug exposure (CWE-489), a Django settings module.

The filename matters: the Django DEBUG rule only fires in a settings*.py module.
"""

DEBUG = True        # BENCH-VULN: debug_exposure cwe=CWE-489

ALLOWED_HOSTS = ["example.com"]
