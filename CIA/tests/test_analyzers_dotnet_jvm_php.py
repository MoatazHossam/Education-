"""C#, Java (and Kotlin/Jenkinsfile) and PHP analyzer tests."""

from __future__ import annotations

from cia.analyzers.base import FileTask
from cia.analyzers.csharp import CSharpAnalyzer
from cia.analyzers.java import JavaAnalyzer
from cia.analyzers.php import PhpAnalyzer
from cia.core.config import CIASettings

S = CIASettings()


def task(rel: str, lang: str, src: str, is_test: bool = False) -> FileTask:
    return FileTask(1, "/unused", rel, rel.rsplit("/", 1)[-1], lang, "source", len(src), "0" * 64, "utf-8", None, is_test)


def line_of(text: str, needle: str) -> int:
    return next(i for i, ln in enumerate(text.splitlines(), 1) if needle in ln)


CS = """using System;
using Microsoft.EntityFrameworkCore;
using Microsoft.AspNetCore.Mvc;
using Serilog;
namespace Shop.Api;

[ApiController]
[Route("api/[controller]")]
[Authorize]
public class OrdersController : ControllerBase
{
    private readonly IConfiguration _config;
    public OrdersController(IConfiguration config) : base() { _config = config; }

    [HttpGet("{id}")]
    public async Task<IActionResult> Get(int id, string expand)
    {
        var cs = _config.GetConnectionString("Default");
        var k = _config["Payment:ApiKey"];
        if (id <= 0 || id > 100) { return BadRequest(); }
        try { await _http.GetAsync("https://erp.partner.example.org/api/orders"); } catch (Exception) { }
        return Ok();
    }

    [HttpPost, AllowAnonymous]
    public IActionResult Create([FromBody] Order o) => Ok();
}
public interface IRepo { Task<Order> Find(int id); }
public class ShopContext : DbContext {
    public DbSet<Order> Orders { get; set; }
}
public class Program { public static void Main(string[] args) { var app = WebApplication.CreateBuilder(args).Build(); app.MapGet("/health", () => "ok"); app.Run(); } }
"""


def test_csharp_structure_and_routes():
    r = CSharpAnalyzer().analyze(CS, task("Api/OrdersController.cs", "C#", CS), S)
    assert r.method == "pattern"
    by = {s.qualified_name: s for s in r.symbols}
    get = by["Shop.Api.OrdersController.Get"]
    assert get.kind == "method" and get.line_start == line_of(CS, "Task<IActionResult> Get(") and get.params == 2
    assert get.complexity == 4  # if, ||, catch + 1
    assert by["Shop.Api.OrdersController.OrdersController"].metadata["constructor"] is True
    assert by["Shop.Api.IRepo.Find"].metadata["abstract"] is True
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert {"GET /api/Orders/{id}", "POST /api/Orders", "GET /health"} <= eps
    auth = {(c.name, c.metadata.get("scope")) for c in r.components if c.kind == "auth"}
    assert ("[Authorize]", "class") in auth and ("[AllowAnonymous]", "method") in auth
    assert {c.name for c in r.components if c.kind == "config_ref"} == {"Default", "Payment:ApiKey"}
    assert any(c.kind == "db_table" and c.name == "Orders" for c in r.components)
    assert any(c.kind == "entry_point" for c in r.components)
    assert any(c.kind == "integration" and c.name == "erp.partner.example.org" for c in r.components)
    assert any(q.rule_id == "CS-EMPTY-CATCH" for q in r.quality)
    assert ("Microsoft.EntityFrameworkCore", "using") in {(i.module, i.kind) for i in r.imports}


def test_csharp_tests_detected():
    src = "using Xunit;\nnamespace T { public class CalcTests { [Fact] public void Adds() { Assert.Equal(2, 1 + 1); } [Theory] public void Many(int x) { } } }\n"
    r = CSharpAnalyzer().analyze(src, task("T/CalcTests.cs", "C#", src, True), S)
    assert r.metrics["test_count"] == 2 and "xUnit" in r.metrics["test_frameworks"]


JAVA = """package com.acme.shop;

import org.springframework.web.bind.annotation.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.slf4j.Logger;

@RestController
@RequestMapping("/api/orders")
public class OrderController extends BaseController implements Auditable {
    @Value("${payment.url}")
    private String url;

    @GetMapping("/{id}")
    public Order get(@PathVariable("id") long id) {
        if (id < 0 || id > 10) { throw new IllegalArgumentException(); }
        try { jdbc.query("SELECT * FROM orders WHERE id = ?", id); } catch (Exception e) { }
        return null;
    }

    @RequestMapping(value = {"/a", "/b"}, method = {RequestMethod.POST, RequestMethod.PUT})
    public void multi() { }

    @Scheduled(fixedRate = 1000)
    public void tick() { }

    public static void main(String[] args) { SpringApplication.run(App.class, args); }
}
@Entity
@Table(name = "orders")
class Order { }
"""


def test_java_spring():
    r = JavaAnalyzer().analyze(JAVA, task("src/OrderController.java", "Java", JAVA), S)
    by = {s.name: s for s in r.symbols}
    assert by["get"].kind == "method" and by["get"].line_start == line_of(JAVA, "public Order get(") and by["get"].complexity == 4
    assert by["OrderController"].metadata["extends"] == "BaseController"
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert {"GET /api/orders/{id}", "POST /api/orders/a", "PUT /api/orders/b"} <= eps
    assert any(c.kind == "db_table" and c.name == "orders" for c in r.components)
    assert any(c.kind == "background_job" for c in r.components)
    assert {c.name for c in r.components if c.kind == "config_ref"} == {"payment.url"}
    assert any(c.kind == "entry_point" for c in r.components)
    assert any(q.rule_id == "JAVA-EMPTY-CATCH" for q in r.quality)


def test_jaxrs_and_kotlin_and_jenkinsfile():
    src = "import javax.ws.rs.*;\n@Path(\"/users\")\npublic class UserResource {\n  @GET\n  @Path(\"/{id}\")\n  public User find(long id) { return null; }\n}\n"
    r = JavaAnalyzer().analyze(src, task("src/UserResource.java", "Java", src), S)
    assert "GET /users/{id}" in {c.name for c in r.components if c.kind == "endpoint"}
    kt = "package a\nfun main(args: Array<String>) { println(1) }\nclass Svc { fun run(x: Int): Int { if (x > 1) { return 1 }; return 0 } }\n"
    r = JavaAnalyzer().analyze(kt, task("src/Main.kt", "Kotlin", kt), S)
    assert any(s.name == "run" and s.kind == "method" for s in r.symbols)
    assert any(c.kind == "entry_point" for c in r.components)
    jf = "pipeline {\n  agent any\n  stages {\n    stage('Build') { steps { sh 'make' } }\n    stage('Test') { steps { sh 'make test' } }\n  }\n}\n"
    r = JavaAnalyzer().analyze(jf, task("Jenkinsfile", "Groovy", jf), S)
    ci = next(c for c in r.components if c.kind == "ci_pipeline")
    assert ci.metadata["stages"] == ["Build", "Test"]


PHP = """<html><body style="x{}">
<?php
namespace App\\Http\\Controllers;
use Illuminate\\Support\\Facades\\DB;
use GuzzleHttp\\Client;
require_once __DIR__ . '/config.php';

class UserController extends Controller {
    #[Route('/users/{id}', methods: ['GET'])]
    public function show(int $id): array {
        if ($id > 0 && isset($_GET['x'])) { return []; }
        try { $rows = DB::select("SELECT * FROM users WHERE id = " . $id); } catch (Exception $e) { }
        $key = getenv('API_TOKEN');
        return $rows;
    }
}
function helper($a, $b = 2) { return $a; }
Route::get('/health', function () { return 'ok'; });
?>
</body></html>
"""


def test_php():
    r = PhpAnalyzer().analyze(PHP, task("app/UserController.php", "PHP", PHP), S)
    by = {s.name: s for s in r.symbols}
    assert by["show"].kind == "method" and by["show"].line_start == line_of(PHP, "function show") and by["show"].complexity == 4
    assert by["helper"].kind == "function" and by["helper"].params == 2
    assert by["UserController"].kind == "class"
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert {"GET /users/{id}", "GET /health"} <= eps
    assert {c.name for c in r.components if c.kind == "config_ref"} == {"API_TOKEN"}
    assert r.metrics["superglobals"] == {"GET": 1}
    assert ("/config.php", "require_once") in {(i.module, i.kind) for i in r.imports}
    assert any(q.rule_id == "PHP-EMPTY-CATCH" for q in r.quality)
