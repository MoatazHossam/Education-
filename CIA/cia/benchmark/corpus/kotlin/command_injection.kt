// Benchmark corpus — OS command injection (CWE-78), Kotlin string templates.

fun vulnExec(host: String) {
    Runtime.getRuntime().exec("ping $host")   // BENCH-VULN: command_injection cwe=CWE-78
}

fun safeArgs(host: String) {
    ProcessBuilder(listOf("ping", "-c", "1", host)).start()  // BENCH-SAFE: command_injection
}
