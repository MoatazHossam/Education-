// Benchmark corpus — command injection in JavaScript (CWE-78).
const { exec, execFile } = require("child_process");

function vulnExec(repo) {
  return exec(`git clone ${repo}`); // BENCH-VULN: command_injection cwe=CWE-78
}

function safeExecFile(repo) {
  return execFile("git", ["clone", repo]); // BENCH-SAFE: command_injection
}
