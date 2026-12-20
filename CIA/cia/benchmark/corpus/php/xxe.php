<?php
// Benchmark corpus — XML external entity (CWE-611).

function vuln_noent($xml) {
    return simplexml_load_string($xml, "SimpleXMLElement", LIBXML_NOENT);  // BENCH-VULN: xxe cwe=CWE-611
}

function safe_default($xml) {
    return simplexml_load_string($xml);   // BENCH-SAFE: xxe
}
