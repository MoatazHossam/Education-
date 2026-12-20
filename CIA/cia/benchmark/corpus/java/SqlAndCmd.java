// Benchmark corpus — SQL injection + command injection in Java (CWE-89, CWE-78).
public class SqlAndCmd {
    void vulnSql(java.sql.Statement stmt, String id) throws Exception {
        stmt.executeQuery("SELECT * FROM users WHERE id = " + id); // BENCH-VULN: sql_injection cwe=CWE-89
    }
    void safeSql(java.sql.Connection c, String id) throws Exception {
        c.prepareStatement("SELECT * FROM users WHERE id = ?"); // BENCH-SAFE: sql_injection
    }
    void vulnExec(String dir) throws Exception {
        Runtime.getRuntime().exec("ls " + dir); // BENCH-VULN: command_injection cwe=CWE-78
    }
}
