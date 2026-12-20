# Benchmark corpus — SQL injection (CWE-89), PowerShell.

function Get-Vuln {
    param($Conn, [string]$Id)
    $cmd = $Conn.CreateCommand()
    $cmd.CommandText = "SELECT * FROM users WHERE id = $Id"       # BENCH-VULN: sql_injection cwe=CWE-89
    $cmd.ExecuteReader()
}

function Get-Safe {
    param([string]$Id)
    Invoke-Sqlcmd -Query "SELECT * FROM users WHERE id = @id" -Variable "id=$Id"  # BENCH-SAFE: sql_injection
}
