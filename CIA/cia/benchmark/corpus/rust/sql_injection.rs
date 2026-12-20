// Benchmark corpus — SQL injection (CWE-89), Rust.

async fn vuln_format(pool: &sqlx::PgPool, name: &str) {
    let q = format!("SELECT * FROM users WHERE name = '{}'", name); // BENCH-VULN: sql_injection cwe=CWE-89
    sqlx::query(&q).fetch_all(pool).await.unwrap();
}

async fn safe_bind(pool: &sqlx::PgPool, name: &str) {
    sqlx::query("SELECT * FROM users WHERE name = $1").bind(name).fetch_all(pool).await.unwrap(); // BENCH-SAFE: sql_injection
}
