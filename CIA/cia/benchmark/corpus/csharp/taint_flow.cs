// Benchmark corpus — C# data-flow (taint) cases that exercise the taint engine specifically:
// string interpolation, EF Core raw vs parameterising APIs, path traversal, and coercion sanitizers.
using System;
using System.Data.SqlClient;
using System.IO;
using Microsoft.EntityFrameworkCore;

public class TaintFlow {
    public void VulnInterpolatedSql(HttpRequest Request, SqlConnection conn) {
        var id = Request.QueryString["id"];
        var cmd = new SqlCommand($"SELECT * FROM users WHERE id = {id}", conn);  // BENCH-VULN: sql_injection cwe=CWE-89
    }

    public void VulnEfRaw(HttpRequest Request, DbContext db) {
        var name = Request.Form["name"];
        db.Users.FromSqlRaw("SELECT * FROM Users WHERE Name = '" + name + "'");  // BENCH-VULN: sql_injection cwe=CWE-89
    }

    public void SafeEfInterpolated(HttpRequest Request, DbContext db) {
        var name = Request.Form["name"];
        db.Users.FromSqlInterpolated($"SELECT * FROM Users WHERE Name = {name}");  // BENCH-SAFE: sql_injection
    }

    public string VulnPathTraversal(HttpRequest Request) {
        var name = Request.QueryString["file"];
        return File.ReadAllText("/var/data/" + name);  // BENCH-VULN: path_traversal cwe=CWE-22
    }

    public string SafeStaticPath() {
        return File.ReadAllText("/etc/app/config.json");  // BENCH-SAFE: path_traversal
    }
}
