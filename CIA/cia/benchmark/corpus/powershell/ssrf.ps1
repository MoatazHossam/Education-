# Benchmark corpus — server-side request forgery (CWE-918), PowerShell.

function Get-Vuln {
    param([string]$Host)
    Invoke-WebRequest "http://$Host/status"                    # BENCH-VULN: ssrf cwe=CWE-918
}

function Get-Safe {
    Invoke-WebRequest "https://api.example.com/health"         # BENCH-SAFE: ssrf
}
