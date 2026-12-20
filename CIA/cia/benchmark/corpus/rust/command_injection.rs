// Benchmark corpus — OS command injection (CWE-78), Rust.
use std::process::Command;

fn vuln_shell(user_input: &str) {
    Command::new("sh").arg("-c").arg(format!("ping {}", user_input)).output().unwrap(); // BENCH-VULN: command_injection cwe=CWE-78
}

fn safe_args(host: &str) {
    Command::new("ping").arg("-c").arg("1").arg(host).output().unwrap(); // BENCH-SAFE: command_injection
}
