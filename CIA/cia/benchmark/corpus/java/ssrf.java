// Benchmark corpus — server-side request forgery (CWE-918).
import java.net.URL;

public class Ssrf {
    String vulnReqInput(javax.servlet.http.HttpServletRequest request) throws Exception {
        URL u = new URL(request.getParameter("url")); // BENCH-VULN: ssrf cwe=CWE-918
        return u.openConnection().toString();
    }

    String vulnConcat(String host) throws Exception {
        URL u = new URL("http://" + host + "/status"); // BENCH-VULN: ssrf cwe=CWE-918
        return u.toString();
    }

    String safeStatic() throws Exception {
        URL u = new URL("https://api.example.com/health"); // BENCH-SAFE: ssrf
        return u.toString();
    }
}
