<?php
// Benchmark corpus — SQL injection in PHP (CWE-89).
function vuln_request($conn) {
    return mysqli_query($conn, "SELECT * FROM users WHERE id = " . $_GET["id"]); // BENCH-VULN: sql_injection cwe=CWE-89
}
function safe_prepared($pdo, $id) {
    $stmt = $pdo->prepare("SELECT * FROM users WHERE id = ?"); // BENCH-SAFE: sql_injection
    return $stmt->execute([$id]);
}
