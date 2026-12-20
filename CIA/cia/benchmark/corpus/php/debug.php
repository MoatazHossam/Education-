<?php
// Benchmark corpus — debug exposure (CWE-209), PHP display_errors.

function vuln_display_errors() {
    ini_set("display_errors", "1");   // BENCH-VULN: debug_exposure cwe=CWE-209
}

function safe_display_errors() {
    ini_set("display_errors", "0");   // BENCH-SAFE: debug_exposure
}
