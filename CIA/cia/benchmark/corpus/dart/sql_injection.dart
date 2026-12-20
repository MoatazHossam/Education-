// Benchmark corpus — SQL injection (CWE-89), Dart / sqflite.

Future<List> vulnRawQuery(db, String id) async {
  return db.rawQuery('SELECT * FROM users WHERE id = $id');       // BENCH-VULN: sql_injection cwe=CWE-89
}

Future<List> safeParam(db, String id) async {
  return db.rawQuery('SELECT * FROM users WHERE id = ?', [id]);   // BENCH-SAFE: sql_injection
}
