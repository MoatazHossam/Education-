// Benchmark corpus — server-side request forgery (CWE-918), Groovy.

def vulnFetch(String host) {
    return new URL("http://${host}/status").text        // BENCH-VULN: ssrf cwe=CWE-918
}

def safeStatic() {
    return new URL("https://api.example.com/health").text  // BENCH-SAFE: ssrf
}
