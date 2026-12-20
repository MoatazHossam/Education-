<?php
// Benchmark corpus — server-side request forgery (CWE-918).

function vuln_curl_request() {
    $ch = curl_init();
    curl_setopt($ch, CURLOPT_URL, $_GET["url"]); // BENCH-VULN: ssrf cwe=CWE-918
    return curl_exec($ch);
}

function vuln_fgc_request() {
    return file_get_contents($_GET["u"]); // BENCH-VULN: ssrf cwe=CWE-918 BENCH-VULN: path_traversal cwe=CWE-98
}

function safe_static() {
    return file_get_contents("https://api.example.com/health"); // BENCH-SAFE: ssrf
}
