// Benchmark corpus — SQL injection in JavaScript (CWE-89).

function vulnTemplate(db, name) {
  return db.query(`SELECT * FROM users WHERE name = '${name}'`); // BENCH-VULN: sql_injection cwe=CWE-89
}

function safeParameterized(db, name) {
  return db.query('SELECT * FROM users WHERE name = ?', [name]); // BENCH-SAFE: sql_injection
}
