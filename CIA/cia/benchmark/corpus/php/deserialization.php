<?php
// Benchmark corpus — unsafe deserialization in PHP (CWE-502).
function vuln_unserialize() {
    return unserialize($_COOKIE["state"]); // BENCH-VULN: deserialization cwe=CWE-502
}
function safe_json() {
    return json_decode($_COOKIE["state"], true); // BENCH-SAFE: deserialization
}
