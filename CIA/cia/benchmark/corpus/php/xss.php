<?php
// Benchmark corpus — cross-site scripting (CWE-79).

function vuln_echo_get() {
    echo $_GET["name"];                                    // BENCH-VULN: xss cwe=CWE-79
}

function vuln_print_post() {
    print $_POST["comment"];                               // BENCH-VULN: xss cwe=CWE-79
}

function safe_escaped() {
    echo htmlspecialchars($_GET["name"], ENT_QUOTES);      // BENCH-SAFE: xss
}
