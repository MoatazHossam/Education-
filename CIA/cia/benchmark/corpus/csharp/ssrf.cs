// Benchmark corpus — server-side request forgery (CWE-918).
using System.Net;

public class Ssrf {
    public string VulnConcat(string host) {
        var r = WebRequest.Create("http://" + host + "/status"); // BENCH-VULN: ssrf cwe=CWE-918
        return r.ToString();
    }

    public string VulnReqInput(HttpRequest Request) {
        using var c = new WebClient();
        return c.DownloadString(Request.Query["url"]); // BENCH-VULN: ssrf cwe=CWE-918
    }

    public string SafeStatic() {
        using var c = new WebClient();
        return c.DownloadString("https://api.example.com/health"); // BENCH-SAFE: ssrf
    }
}
