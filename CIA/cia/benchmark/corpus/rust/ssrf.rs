// Benchmark corpus — server-side request forgery (CWE-918), Rust.

async fn vuln_format(host: &str) -> reqwest::Result<String> {
    reqwest::get(format!("http://{}/status", host)).await?.text().await // BENCH-VULN: ssrf cwe=CWE-918
}

async fn vuln_concat(host: &str) -> reqwest::Result<String> {
    reqwest::get("http://".to_owned() + host + "/x").await?.text().await // BENCH-VULN: ssrf cwe=CWE-918
}

async fn safe_static() -> reqwest::Result<String> {
    reqwest::get("https://api.example.com/health").await?.text().await // BENCH-SAFE: ssrf
}
