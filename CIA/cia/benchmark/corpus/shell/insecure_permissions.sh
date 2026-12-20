#!/usr/bin/env bash
# Benchmark corpus — incorrect default permissions (CWE-276).

chmod 666 /var/data/shared          # BENCH-VULN: insecure_permissions cwe=CWE-276

chmod o+w /srv/uploads              # BENCH-VULN: insecure_permissions cwe=CWE-276




# A least-privilege mode on an unrelated path is fine and must not be flagged.
chmod 750 /opt/app/bin              # BENCH-SAFE: insecure_permissions
