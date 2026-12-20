"""Benchmark corpus — SQL injection (CWE-89). Inline markers are the ground truth."""


def vuln_fstring(cur, name):
    cur.execute(f"SELECT * FROM users WHERE name = '{name}'")  # BENCH-VULN: sql_injection cwe=CWE-89


def vuln_concat(cur, name):
    cur.execute("SELECT * FROM users WHERE name = '" + name + "'")  # BENCH-VULN: sql_injection cwe=CWE-89


def vuln_format(cur, name):
    cur.execute("SELECT * FROM users WHERE name = '{}'".format(name))  # BENCH-VULN: sql_injection cwe=CWE-89


def safe_parameterized(cur, name):
    cur.execute("SELECT * FROM users WHERE name = %s", (name,))  # BENCH-SAFE: sql_injection


def safe_static(cur):
    cur.execute("SELECT COUNT(*) FROM users")  # BENCH-SAFE: sql_injection
