"""SQL and configuration analyzer tests."""

from __future__ import annotations

import json

from cia.analyzers.base import FileTask
from cia.analyzers.configuration import ConfigurationAnalyzer
from cia.analyzers.sql import SqlAnalyzer, guess_dialect
from cia.core.config import CIASettings

S = CIASettings()
FAKE_SECRET = "Pa" + "ss" + "w0rd-" + "synthetic-42"


def task(rel: str, lang: str, src: str) -> FileTask:
    return FileTask(1, "/unused", rel, rel.rsplit("/", 1)[-1], lang, "config", len(src), "0" * 64, "utf-8", None)


def cfg(rel: str, lang: str, src: str):
    return ConfigurationAnalyzer().analyze(src, task(rel, lang, src), S)


SQL = """-- schema
CREATE TABLE [dbo].[Customers] (
    [Id] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    [Name] NVARCHAR(200) NOT NULL -- a, b
);
GO
CREATE TABLE dbo.Orders (
    Id INT NOT NULL,
    CustomerId INT NOT NULL REFERENCES dbo.Customers(Id),
    Total DECIMAL(10,2),
    CONSTRAINT PK_Orders PRIMARY KEY (Id)
);
GO
CREATE TABLE OrderLines (Id int, OrderId int, CONSTRAINT FK_L FOREIGN KEY (OrderId) REFERENCES Orders(Id));
ALTER TABLE OrderLines ADD CONSTRAINT FK_X FOREIGN KEY (Id) REFERENCES Customers (Id);
CREATE INDEX IX_Orders_Customer ON dbo.Orders (CustomerId);
GO
CREATE PROCEDURE dbo.usp_GetOrders @cust INT AS
BEGIN
  IF @cust > 0 BEGIN SELECT * FROM Orders WHERE CustomerId = @cust; END
  DECLARE @sql NVARCHAR(MAX) = 'SELECT 1; DROP TABLE x';
  EXEC sp_executesql @sql;
END
GO
CREATE VIEW v_orders AS SELECT o.Id FROM Orders o JOIN Customers c ON c.Id = o.CustomerId;
"""


def test_sql_tables_columns_keys_relations():
    r = SqlAnalyzer().analyze(SQL, task("db/schema.sql", "SQL", SQL), S)
    tables = {s.name: s for s in r.symbols if s.kind == "table"}
    assert set(tables) == {"Customers", "Orders", "OrderLines"}
    assert tables["Customers"].metadata["columns"] == ["Id", "Name"] and tables["Customers"].metadata["primary_key"] == ["Id"]
    assert tables["Orders"].metadata["primary_key"] == ["Id"] and tables["Orders"].line_start == 7
    rels = {(c.metadata["from_table"], c.metadata["to_table"], tuple(c.metadata["columns"])) for c in r.components if c.kind == "db_relation"}
    assert rels == {("Orders", "Customers", ("CustomerId",)), ("OrderLines", "Orders", ("OrderId",)), ("OrderLines", "Customers", ("Id",))}
    kinds = {(s.kind, s.name) for s in r.symbols}
    assert ("procedure", "usp_GetOrders") in kinds and ("view", "v_orders") in kinds and ("index", "IX_Orders_Customer") in kinds
    proc = next(s for s in r.symbols if s.kind == "procedure")
    assert proc.metadata["dynamic_sql"] is True and proc.complexity == 2
    assert r.metrics["sql_dialect_guess"] == "tsql"
    assert r.metrics["dml_keyword_counts"]["SELECT"] == 2  # the string literal is not counted
    assert any(q.rule_id == "SQL-NO-PRIMARY-KEY" for q in r.quality)


def test_sql_dialects():
    assert guess_dialect("CREATE TABLE a (id SERIAL); CREATE FUNCTION f() RETURNS int AS $$ BEGIN END $$ LANGUAGE plpgsql;") == "postgresql"
    assert guess_dialect("CREATE TABLE `a` (`id` int AUTO_INCREMENT) ENGINE=InnoDB;") == "mysql"
    assert guess_dialect("CREATE TABLE a (n NUMBER(10), s VARCHAR2(20));") == "oracle"


def test_appsettings_records_names_never_values():
    src = json.dumps({"ConnectionStrings": {"Default": f"Server=db;User Id=app;Password={FAKE_SECRET}"},
                      "Jwt": {"Key": FAKE_SECRET, "Issuer": "x"}, "Logging": {"LogLevel": {"Default": "Information"}}})
    r = cfg("src/Api/appsettings.json", "JSON", src)
    names = {c.name for c in r.components if c.kind == "config_ref"}
    assert "ConnectionStrings:Default" in names and "Jwt:Key" in names
    assert FAKE_SECRET not in json.dumps([c.__dict__ for c in r.components])
    assert FAKE_SECRET not in json.dumps(r.metrics)


def test_compose_dockerfile_dotenv_names_only():
    compose = f"services:\n  web:\n    image: nginx\n    ports: ['80:80']\n    depends_on: [db]\n    environment:\n      DB_PASSWORD: {FAKE_SECRET}\n  db:\n    image: postgres:16\n"
    r = cfg("docker-compose.yml", "YAML", compose)
    svc = {c.name: c for c in r.components if c.kind == "docker_service"}
    assert svc["web"].metadata["depends_on"] == ["db"] and svc["web"].line == 2 and svc["db"].line == 8
    imgs = {c.name: c.metadata["latest_or_untagged"] for c in r.components if c.kind == "container_image"}
    assert imgs == {"nginx": True, "postgres:16": False}
    assert FAKE_SECRET not in json.dumps([c.__dict__ for c in r.components])
    df = f"FROM node:20-alpine AS build\nENV API_KEY={FAKE_SECRET}\nEXPOSE 3000\nUSER node\nCMD [\"node\", \"server.js\"]\n"
    r = cfg("Dockerfile", "Dockerfile", df)
    assert any(c.kind == "container_image" and c.name == "node:20-alpine" for c in r.components)
    assert any(c.kind == "config_ref" and c.name == "API_KEY" for c in r.components)
    assert r.metrics["has_user"] is True and FAKE_SECRET not in json.dumps([c.__dict__ for c in r.components])
    r = cfg(".env", "Dotenv", f"DB_PASSWORD={FAKE_SECRET}\nexport API_URL=https://x\n")
    assert {c.name for c in r.components} == {"DB_PASSWORD", "API_URL"}
    assert FAKE_SECRET not in json.dumps([c.__dict__ for c in r.components])


def test_invalid_files_are_partial():
    assert cfg("a.json", "JSON", '{"a": 1,,}').partial
    assert cfg("a.yml", "YAML", "a: [1, 2\nb: :\n").partial
    assert cfg("a.xml", "XML", "<a><b></a>").partial
    assert cfg("a.toml", "TOML", "x = = 1").partial
    r = cfg("tsconfig.json", "JSON", '{ // comment\n "compilerOptions": {"strict": true,},\n}')
    assert not r.partial and r.metrics["json_with_comments"] is True


def test_xml_entities_refused():
    bomb = '<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><l>&b;</l>'
    r = cfg("evil.xml", "XML", bomb)
    assert r.partial and any("defusedxml" in n for n in r.notes)


def test_yaml_alias_bomb_is_bounded():
    bomb = "a: &a [x,x,x,x,x,x,x,x,x]\n" + "".join(
        f"{c}: &{c} [{','.join(['*' + p] * 9)}]\n" for p, c in zip("abcdefg", "bcdefgh"))
    r = cfg("bomb.yml", "YAML", bomb)
    assert r.partial and any("budget" in n for n in r.notes)


def test_ci_k8s_openapi_terraform_webconfig_csproj():
    gha = "name: CI\non: [push]\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
    r = cfg(".github/workflows/ci.yml", "YAML", gha)
    ci = next(c for c in r.components if c.kind == "ci_pipeline")
    assert ci.name == "CI" and ci.metadata["jobs"] == ["build"] and ci.metadata["actions_used"] == ["actions/checkout@v4"]
    k8s = "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\nspec:\n  template:\n    spec:\n      containers:\n        - name: api\n          image: shop/api:1.2\n"
    r = cfg("k8s/deploy.yaml", "YAML", k8s)
    assert any(c.kind == "iac_resource" and c.name == "Deployment/api" for c in r.components)
    assert any(c.kind == "container_image" and c.name == "shop/api:1.2" for c in r.components)
    oa = "openapi: 3.0.0\nservers:\n  - url: https://api.shop.example.net/v1\npaths:\n  /orders:\n    get: {}\n    post: {}\n"
    r = cfg("openapi.yaml", "YAML", oa)
    assert {c.name for c in r.components if c.kind == "endpoint"} == {"GET /orders", "POST /orders"}
    tf = 'resource "aws_s3_bucket" "logs" {\n  bucket = "x"\n}\nmodule "vpc" {\n}\n'
    r = cfg("infra/main.tf", "Terraform", tf)
    assert {c.name for c in r.components if c.kind == "iac_resource"} == {"aws_s3_bucket.logs", "module.vpc"}
    wc = f'<configuration><connectionStrings><add name="Main" connectionString="pwd={FAKE_SECRET}"/></connectionStrings><system.web><authentication mode="Forms"/></system.web></configuration>'
    r = cfg("web.config", "XML", wc)
    assert any(c.kind == "config_ref" and c.name == "connectionStrings:Main" for c in r.components)
    assert any(c.kind == "auth" for c in r.components) and FAKE_SECRET not in json.dumps([c.__dict__ for c in r.components])
    csproj = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net8.0</TargetFramework><OutputType>Exe</OutputType></PropertyGroup><ItemGroup><PackageReference Include="Serilog" Version="3.0.0"/><ProjectReference Include="..\\Lib\\Lib.csproj"/></ItemGroup></Project>'
    r = cfg("Api/Api.csproj", "MSBuild", csproj)
    assert r.metrics["target_frameworks"] == ["net8.0"] and r.metrics["package_reference_count"] == 1
    assert r.metrics["project_references"] == ["..\\Lib\\Lib.csproj"]
