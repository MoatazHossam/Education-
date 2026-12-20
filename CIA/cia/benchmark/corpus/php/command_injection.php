<?php
// Benchmark corpus — command injection in PHP (CWE-78).
function vuln_system() {
    system("ping -c 1 " . $_GET["host"]); // BENCH-VULN: command_injection cwe=CWE-78
}
function safe_static() {
    system("uptime"); // BENCH-SAFE: command_injection
}
