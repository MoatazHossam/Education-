// Benchmark corpus — cross-function data-flow (taint) in Java.
// Built so the line-level pattern rules do not fire: the dangerous value is assembled where the request is
// read and passed to a helper that uses it bare, so only the same-file cross-function taint analysis connects
// the servlet source to the sink. Safe look-alikes are spaced >=3 lines from vuln lines.
import java.sql.Connection;
import java.sql.PreparedStatement;
import javax.servlet.http.HttpServletRequest;

public class TaintCrossFunction {

  void runQuery(Connection c, String sql) throws Exception {
    c.prepareStatement(sql).executeQuery(); // bare variable: pattern rule stays silent; taint resolves the flow
  }

  public void list(HttpServletRequest request, Connection c) throws Exception {
    String sql = "SELECT * FROM items ORDER BY " + request.getParameter("sort");
    runQuery(c, sql); // BENCH-VULN: sql_injection cwe=CWE-89
  }

  void runParameterized(Connection c, String id) throws Exception {
    PreparedStatement st = c.prepareStatement("SELECT * FROM items WHERE id = ?");
    st.setString(1, id);
    st.executeQuery();
  }

  public void getSafe(HttpServletRequest request, Connection c) throws Exception {
    runParameterized(c, request.getParameter("id")); // BENCH-SAFE: sql_injection
  }

  void runShell(String cmd) throws Exception {
    Runtime.getRuntime().exec(cmd);
  }

  public void ping(HttpServletRequest request) throws Exception {
    String cmd = "ping -c1 " + request.getParameter("host");
    runShell(cmd); // BENCH-VULN: command_injection cwe=CWE-78
  }

  public void sleepSafe(HttpServletRequest request) throws Exception {
    int secs = Integer.parseInt(request.getParameter("secs"));
    runShell("sleep " + secs); // BENCH-SAFE: command_injection
  }
}
