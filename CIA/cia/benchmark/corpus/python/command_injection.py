"""Benchmark corpus — OS command injection (CWE-78)."""

import os
import subprocess


def vuln_system_concat(host):
    os.system("ping -c 1 " + host)  # BENCH-VULN: command_injection cwe=CWE-78


def vuln_popen_fstring(name):
    os.popen(f"cat /var/log/{name}.log")  # BENCH-VULN: command_injection cwe=CWE-78


def vuln_shell_true(cmd):
    subprocess.run(cmd, shell=True)  # BENCH-VULN: command_injection cwe=CWE-78


def safe_argv(host):
    subprocess.run(["ping", "-c", "1", host])  # BENCH-SAFE: command_injection


def safe_static(_):
    os.system("ls -la /tmp")  # BENCH-SAFE: command_injection
