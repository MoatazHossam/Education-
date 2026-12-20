// Benchmark corpus — SQL injection (CWE-89), Scala string interpolation.
import java.sql.{Connection, Statement}

object Dao {
  def vulnQuery(stmt: Statement, id: String): Unit = {
    stmt.executeQuery(s"SELECT * FROM users WHERE id = $id")  // BENCH-VULN: sql_injection cwe=CWE-89
  }

  def safeParam(conn: Connection, id: String): Unit = {
    val ps = conn.prepareStatement("SELECT * FROM users WHERE id = ?")  // BENCH-SAFE: sql_injection
    ps.setString(1, id)
  }
}
