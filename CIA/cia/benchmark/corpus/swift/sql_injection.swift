// Benchmark corpus — SQL injection (CWE-89), Swift / SQLite.
import SQLite3

func vulnExec(_ db: OpaquePointer?, _ name: String) {
    sqlite3_exec(db, "SELECT * FROM users WHERE name = '\(name)'", nil, nil, nil)  // BENCH-VULN: sql_injection cwe=CWE-89
}

func safeBind(_ stmt: OpaquePointer?, _ name: String) {
    sqlite3_bind_text(stmt, 1, name, -1, nil)   // BENCH-SAFE: sql_injection
}
