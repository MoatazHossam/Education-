// Benchmark corpus — SQL injection (CWE-89), Kotlin string templates.

fun vulnQuery(stmt: java.sql.Statement, id: String) {
    stmt.executeQuery("SELECT * FROM users WHERE id = $id")   // BENCH-VULN: sql_injection cwe=CWE-89
}

fun safeParam(conn: java.sql.Connection, id: String) {
    val ps = conn.prepareStatement("SELECT * FROM users WHERE id = ?")  // BENCH-SAFE: sql_injection
    ps.setString(1, id)
}
