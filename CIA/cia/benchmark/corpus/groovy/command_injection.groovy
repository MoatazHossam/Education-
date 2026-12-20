// Benchmark corpus — OS command injection (CWE-78), Groovy.

def vulnExecute(String host) {
    "ping ${host}".execute()                 // BENCH-VULN: command_injection cwe=CWE-78
}

def vulnSh(String ref) {
    sh "git checkout ${ref}"                 // BENCH-VULN: command_injection cwe=CWE-78
}

def safeArgs(String host) {
    ["ping", "-c", "1", host].execute()      // BENCH-SAFE: command_injection
}
