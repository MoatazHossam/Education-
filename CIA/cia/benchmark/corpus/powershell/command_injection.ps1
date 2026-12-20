# Benchmark corpus — OS command injection (CWE-78), PowerShell.

function Invoke-Vuln {
    param([string]$UserInput)
    Invoke-Expression "Get-Content $UserInput"   # BENCH-VULN: command_injection cwe=CWE-78
}

function Invoke-VulnIex {
    param([string]$Cmd)
    iex $Cmd                                      # BENCH-VULN: command_injection cwe=CWE-78
}

function Invoke-Safe {
    Get-Content "C:\logs\app.log"                 # BENCH-SAFE: command_injection
}
