// Benchmark corpus — SQL injection (CWE-89), Groovy / groovy.sql.Sql.

def vulnRows(sql, id) {
    return sql.rows("SELECT * FROM users WHERE id = ${id}")      // BENCH-VULN: sql_injection cwe=CWE-89
}

def safeParam(sql, id) {
    return sql.rows("SELECT * FROM users WHERE id = ?", [id])    // BENCH-SAFE: sql_injection
}
