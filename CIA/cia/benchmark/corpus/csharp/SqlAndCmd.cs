// Benchmark corpus — SQL injection + command injection in C# (CWE-89, CWE-78).
public class SqlAndCmd {
    void VulnSql(string name, System.Data.SqlClient.SqlConnection conn) {
        var cmd = new System.Data.SqlClient.SqlCommand("SELECT * FROM users WHERE name = '" + name + "'", conn); // BENCH-VULN: sql_injection cwe=CWE-89
    }
    void SafeSql(string name, System.Data.SqlClient.SqlConnection conn) {
        var cmd = new System.Data.SqlClient.SqlCommand("SELECT * FROM users WHERE name = @name", conn); // BENCH-SAFE: sql_injection
    }
    void VulnExec(string arg) {
        System.Diagnostics.Process.Start("cmd.exe", "/c " + arg); // BENCH-VULN: command_injection cwe=CWE-78
    }
}
