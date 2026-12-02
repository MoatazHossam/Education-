"""C# analyzer (pattern-based: comment/string-aware scanner + brace matching; no Roslyn).

Extracts namespaces, types, methods, using directives, ASP.NET Core attribute routes and minimal
APIs, EF Core / Dapper / ADO.NET data access, configuration keys (names only), HttpClient usage,
authorization attributes, background services, logging and test frameworks.
"""

from __future__ import annotations

import re
from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, ImportRec, LanguageAnalyzer, LanguageResult, QualityRec, SymbolRec
from cia.analyzers.common import (
    ComponentCollector,
    LineIndex,
    annotate_blocks,
    cap_long_lines,
    count_params,
    count_todos,
    enclosing,
    function_complexities,
    function_nesting,
    naming_summary,
    parse_blocks,
    qualified_name,
    strip_source,
    url_hosts,
)

USING_RE = re.compile(r"(?m)^\s*(global\s+)?using\s+(static\s+)?(?:(\w+)\s*=\s*)?([A-Za-z_][\w.]*)\s*;")
FILE_NS_RE = re.compile(r"(?m)^\s*namespace\s+([\w.]+)\s*;")
ATTR_RE = re.compile(r"\[\s*([\w.]+?)(?:Attribute)?\s*(?:\((?P<args>[^\]]*)\))?\s*(?:,\s*[\w.]+\s*(?:\([^\]]*\))?\s*)*\]")
HTTP_ATTR = {"HttpGet": "GET", "HttpPost": "POST", "HttpPut": "PUT", "HttpDelete": "DELETE", "HttpPatch": "PATCH", "HttpHead": "HEAD",
             "HttpOptions": "OPTIONS", "AcceptVerbs": "ANY", "Route": None}
MINIMAL_API_RE = re.compile(r"""\.\s*Map(Get|Post|Put|Delete|Patch|Methods|Group|Fallback|Hub|Controllers|ControllerRoute|GrpcService|Razor\w*)\s*(?:<[\w.]+>)?\s*\(\s*(?:@?"([^"\n]*)")?""")
CONFIG_RE = re.compile(r"""\b(?:[Cc]onfiguration|_config|config|_configuration|cfg|Config)\s*(?:\[\s*"([^"\n]+)"\s*\]|\.(?:GetSection|GetValue\s*<[^>]+>|GetConnectionString|GetValue)\s*\(\s*"([^"\n]+)")""")
ENV_RE = re.compile(r'Environment\.GetEnvironmentVariable\s*\(\s*"([^"\n]+)"')
APPSETTINGS_RE = re.compile(r"""ConfigurationManager\.(?:AppSettings|ConnectionStrings)\s*\[\s*"([^"\n]+)"\s*\]""")
DBSET_RE = re.compile(r"\bDbSet\s*<\s*(\w+)\s*>\s+(\w+)")
DBCONTEXT_RE = re.compile(r"class\s+(\w+)\s*(?:<[^>]*>)?\s*:\s*[^{]*\b(?:DbContext|IdentityDbContext)\b")
TABLE_ATTR_RE = re.compile(r"""\[\s*Table\s*\(\s*"([^"]+)"[^\]]*\]\s*(?:public|internal|sealed|partial|\s)*class\s+(\w+)""")
SQL_LIT_RE = re.compile(r"""@?"\s*(SELECT\s+[\s\S]{1,200}?\s+FROM|INSERT\s+INTO|UPDATE\s+\[?\w+\]?\s+SET|DELETE\s+FROM|EXEC(?:UTE)?\s+\w+)""", re.I)
HTTP_CALL_RE = re.compile(r"""\b(?:\w+)\.(Get|Post|Put|Delete|Patch|Send)(?:Async|StringAsync|FromJsonAsync|AsJsonAsync|StreamAsync|ByteArrayAsync)\s*(?:<[\w.<>]+>)?\s*\(\s*(?:\$?@?"([^"\n]{1,300})")?""")
LOG_RE = re.compile(r"""\b(?:_?logger|_?log|Log|_logger)\s*\.\s*(Log(?:Information|Warning|Error|Debug|Critical|Trace)|Information|Warning|Error|Debug|Fatal|Verbose|Info|Warn)\s*\(""")
EMPTY_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")
EXPR_MEMBER_RE = re.compile(
    r"(?m)(?:(?<=[;{}])|^)[ \t]*(?:(?:public|private|protected|internal|static|virtual|override|async|sealed|new|abstract|partial|extern|unsafe)\s+)*"
    r"[\w<>\[\],.?]+(?:\s*<[^<>;{}()]*>)?\s+(?P<name>[A-Za-z_]\w*)\s*(?:<[^<>;{}()]*>)?\s*"
    r"\((?P<params>[^()]*(?:\([^()]*\)[^()]*)*)\)\s*(?:where\s+[^;{=]+)?(?P<arrow>=>|;)"
)
CONTROL_WORDS = {"if", "for", "foreach", "while", "switch", "catch", "using", "lock", "return", "nameof", "typeof", "sizeof", "new", "throw", "await", "base", "this"}
DB_USINGS = {"Microsoft.EntityFrameworkCore": "EF Core", "System.Data.Entity": "Entity Framework 6", "Dapper": "Dapper",
             "System.Data.SqlClient": "ADO.NET SQL Server", "Microsoft.Data.SqlClient": "ADO.NET SQL Server", "Npgsql": "PostgreSQL (Npgsql)",
             "MySql.Data": "MySQL", "MySqlConnector": "MySQL", "Oracle.ManagedDataAccess": "Oracle", "MongoDB.Driver": "MongoDB",
             "System.Data.SQLite": "SQLite", "Microsoft.Data.Sqlite": "SQLite", "NHibernate": "NHibernate", "LinqToDB": "linq2db",
             "Microsoft.Azure.Cosmos": "Cosmos DB", "Elasticsearch.Net": "Elasticsearch", "Nest": "Elasticsearch"}
CACHE_USINGS = {"StackExchange.Redis": "Redis", "Microsoft.Extensions.Caching.Memory": "IMemoryCache",
                "Microsoft.Extensions.Caching.Distributed": "IDistributedCache", "Microsoft.Extensions.Caching.StackExchangeRedis": "Redis"}
QUEUE_USINGS = {"RabbitMQ.Client": "RabbitMQ", "MassTransit": "MassTransit", "Azure.Messaging.ServiceBus": "Azure Service Bus",
                "Microsoft.Azure.ServiceBus": "Azure Service Bus", "Confluent.Kafka": "Kafka", "NServiceBus": "NServiceBus",
                "Amazon.SQS": "AWS SQS", "MediatR": "MediatR (in-process)", "Rebus": "Rebus", "Azure.Messaging.EventHubs": "Azure Event Hubs"}
BG_USINGS = {"Hangfire": "Hangfire", "Quartz": "Quartz.NET", "Coravel": "Coravel"}
AUTH_USINGS = {"Microsoft.AspNetCore.Authentication.JwtBearer": "JWT bearer", "Microsoft.AspNetCore.Authorization": "ASP.NET authorization",
               "Microsoft.AspNetCore.Identity": "ASP.NET Identity", "Microsoft.Identity.Web": "Microsoft Identity (Azure AD)",
               "System.IdentityModel.Tokens.Jwt": "JWT", "IdentityServer4": "IdentityServer", "Duende.IdentityServer": "IdentityServer",
               "Microsoft.AspNetCore.Authentication.Cookies": "Cookie auth", "Microsoft.Owin.Security": "OWIN security",
               "System.Web.Security": "ASP.NET Forms auth", "Microsoft.AspNetCore.Authentication.OpenIdConnect": "OpenID Connect"}
INTEG_USINGS = {"System.Net.Http": "HTTP (HttpClient)", "RestSharp": "HTTP (RestSharp)", "Refit": "HTTP (Refit)", "Flurl": "HTTP (Flurl)",
                "Amazon": "AWS SDK", "Azure.Storage": "Azure Storage", "Azure": "Azure SDK", "Google.Apis": "Google APIs", "Stripe": "Stripe",
                "Twilio": "Twilio", "SendGrid": "SendGrid", "System.Net.Mail": "SMTP", "MailKit": "SMTP (MailKit)", "Grpc.Net.Client": "gRPC",
                "System.ServiceModel": "WCF/SOAP", "Renci.SshNet": "SSH/SFTP", "FluentFTP": "FTP", "Microsoft.AspNetCore.SignalR": "SignalR"}
LOG_USINGS = {"Serilog": "Serilog", "NLog": "NLog", "log4net": "log4net", "Microsoft.Extensions.Logging": "Microsoft.Extensions.Logging",
              "Microsoft.ApplicationInsights": "Application Insights"}
TEST_USINGS = {"Xunit": "xUnit", "NUnit.Framework": "NUnit", "Microsoft.VisualStudio.TestTools.UnitTesting": "MSTest", "Moq": "Moq",
               "FluentAssertions": "FluentAssertions", "NSubstitute": "NSubstitute"}
TEST_ATTRS = {"Fact", "Theory", "Test", "TestCase", "TestMethod", "DataTestMethod", "TestCaseSource"}
AUTH_ATTRS = {"Authorize", "AllowAnonymous", "ValidateAntiForgeryToken", "IgnoreAntiforgeryToken", "RequireHttps"}


def _match(ns: str, table: dict[str, str]) -> str | None:
    for k, v in table.items():
        if ns == k or ns.startswith(k + "."):
            return v
    return None


def _attr_groups(s: str) -> list[tuple[int, str]]:
    """Top-level [...] groups (attribute sections) with nested brackets and strings handled."""
    out = []
    i, n = 0, len(s)
    while i < n:
        if s[i] == "[":
            depth, j, in_str = 0, i, False
            while j < n:
                c = s[j]
                if in_str:
                    if c == "\\":
                        j += 1
                    elif c == '"':
                        in_str = False
                elif c == '"':
                    in_str = True
                elif c == "[":
                    depth += 1
                elif c == "]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            out.append((i, s[i + 1 : j]))
            i = j + 1
        else:
            i += 1
    return out


def _split_top(s: str) -> list[str]:
    parts, depth, cur, in_str = [], 0, [], False
    for c in s:
        if in_str:
            cur.append(c)
            if c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(c)
    parts.append("".join(cur))
    return parts


def _attrs_in(header_str: str) -> list[tuple[str, str]]:
    out = []
    for _pos, inner in _attr_groups(header_str):
        inner = re.sub(r"^\s*\w+\s*:\s*", "", inner)  # [return: ...], [assembly: ...]
        for part in _split_top(inner):
            m = re.match(r"\s*([\w.]+?)(?:Attribute)?\s*(?:\((.*)\))?\s*$", part, re.S)
            if m:
                out.append((m.group(1).split(".")[-1], m.group(2) or ""))
    return out


def _first_str(args: str) -> str | None:
    m = re.search(r'@?"([^"]*)"', args)
    return m.group(1) if m else None


class CSharpAnalyzer(LanguageAnalyzer):
    name = "csharp-pattern"
    version = "1.0"
    languages = {"C#"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max_len)
        code_str, code_nostr = strip_source(src, "cs")
        li = LineIndex(src)
        comps = ComponentCollector()
        usings: list[str] = []
        for m in USING_RE.finditer(code_nostr):
            ns = re.sub(r"\s+", "", code_str[m.start(4) : m.end(4)])
            usings.append(ns)
            res.imports.append(ImportRec(module=ns, line=li.line(m.start(4)), kind="using", names=[m.group(3)] if m.group(3) else []))
        for ns in usings:
            line = next((i.line for i in res.imports if i.module == ns), None)
            for table, kind in ((DB_USINGS, "db_access"), (CACHE_USINGS, "cache"), (QUEUE_USINGS, "queue"), (BG_USINGS, "background_job"),
                                (AUTH_USINGS, "auth"), (INTEG_USINGS, "integration")):
                label = _match(ns, table)
                if label:
                    comps.add(ComponentRec(kind=kind, name=label, line=line, detail=f"using {ns}", confidence="medium",
                                           metadata={"evidence": "using", "namespace": ns}))
            lg = _match(ns, LOG_USINGS)
            if lg:
                comps.add(ComponentRec(kind="logging", name=lg, line=line, confidence="high", metadata={"framework": lg}))
            tf = _match(ns, TEST_USINGS)
            if tf:
                res.metrics.setdefault("test_frameworks", [])
                if tf not in res.metrics["test_frameworks"]:
                    res.metrics["test_frameworks"].append(tf)
        file_ns = FILE_NS_RE.search(code_nostr)
        ns_prefix = file_ns.group(1) if file_ns else None
        if file_ns:
            res.symbols.append(SymbolRec(kind="namespace", name=file_ns.group(1), line_start=li.line(file_ns.start(1)),
                                         qualified_name=file_ns.group(1), metadata={"file_scoped": True}))
        blocks = parse_blocks(code_nostr)
        annotate_blocks(code_nostr, blocks)
        cx = function_complexities(code_nostr, blocks, "c")
        nest = function_nesting(blocks)
        controller_prefix: dict[int, str] = {}
        test_count = 0
        for i, b in enumerate(blocks):
            header_str = code_str[max(b.header_start, b.open - 3000) : b.open]
            if b.kind == "namespace" and b.name:
                res.symbols.append(SymbolRec(kind="namespace", name=b.name, line_start=li.line(b.name_offset), line_end=li.line(b.close),
                                             qualified_name=b.name))
            elif b.kind == "type" and b.name:
                kw = b.type_kw or "class"
                kind = {"interface": "interface", "enum": "enum", "struct": "struct", "record": "record"}.get(kw, "class")
                qn = qualified_name(blocks, i)
                if ns_prefix:
                    qn = f"{ns_prefix}.{qn}"
                hdr = code_nostr[b.header_start : b.open]
                base = re.search(r":\s*([^{]+)$", hdr.split(b.name, 1)[-1]) if b.name in hdr else None
                bases = [x.strip() for x in base.group(1).split(",")] if base else []
                attrs = _attrs_in(header_str)
                meta: dict[str, Any] = {"bases": bases[:10], "attributes": [a for a, _ in attrs][:15]}
                start = li.line(b.name_offset)
                res.symbols.append(SymbolRec(kind=kind, name=b.name, line_start=start, line_end=li.line(b.close), qualified_name=qn,
                                             length=li.line(b.close) - start + 1, metadata=meta))
                is_ctrl = b.name.endswith("Controller") or any(a in ("ApiController", "Controller") for a, _ in attrs) or any(
                    x.split("<")[0].strip() in ("Controller", "ControllerBase", "ApiController") for x in bases)
                if is_ctrl:
                    pref = ""
                    for a, args in attrs:
                        if a == "Route" and _first_str(args) is not None:
                            pref = _first_str(args) or ""
                    controller_prefix[i] = pref.replace("[controller]", b.name[:-10] if b.name.endswith("Controller") else b.name)
                    comps.add(ComponentRec(kind="endpoint", name=f"CONTROLLER {b.name}", line=start, confidence="high",
                                           detail=f"route prefix '{controller_prefix[i]}'" if controller_prefix[i] else "MVC/Web API controller",
                                           metadata={"method": "CONTROLLER", "path": controller_prefix[i], "framework": "ASP.NET", "controller": b.name}))
                for a, _args in attrs:
                    if a in AUTH_ATTRS:
                        comps.add(ComponentRec(kind="auth", name=f"[{a}]", line=start, confidence="high", detail=f"on {b.name}",
                                               metadata={"attribute": a, "target": b.name, "scope": "class"}))
                if any(x.split("<")[0].strip() in ("BackgroundService", "IHostedService", "IJob", "IInvocable") for x in bases):
                    comps.add(ComponentRec(kind="background_job", name=b.name, line=start, confidence="high", detail=f"implements {', '.join(bases)[:100]}"))
                if any(x.split("<")[0].strip() in ("Hub",) for x in bases):
                    comps.add(ComponentRec(kind="integration", name=f"SignalR hub {b.name}", line=start, confidence="high", metadata={"protocol": "WebSocket"}))
            elif b.kind == "function" and b.name:
                owner = enclosing(blocks, i, {"type", "function"})
                is_method = owner != -1 and blocks[owner].kind == "type"
                start = li.line(b.name_offset)
                end = li.line(b.close)
                qn = qualified_name(blocks, i)
                if ns_prefix:
                    qn = f"{ns_prefix}.{qn}"
                attrs = _attrs_in(header_str[-1500:])
                kind = "method" if is_method else "function"
                if is_method and b.name == blocks[owner].name:
                    kind = "method"
                res.symbols.append(SymbolRec(kind=kind, name=b.name, line_start=start, line_end=end, qualified_name=qn,
                                             parent=blocks[owner].name if owner != -1 else None, complexity=cx.get(i), length=end - start + 1,
                                             nesting=nest.get(i, 0), params=count_params(b.params),
                                             metadata={"complexity_method": "keyword_estimate", "attributes": [a for a, _ in attrs][:10],
                                                       "async": " async " in f" {b.prefix} ", "constructor": is_method and b.name == blocks[owner].name}))
                ctrl_idx = owner if owner in controller_prefix else -1
                for a, args in attrs:
                    if a in HTTP_ATTR and (ctrl_idx != -1 or a != "Route"):
                        meth = HTTP_ATTR[a] or "ANY"
                        sub = _first_str(args) or ""
                        pref = controller_prefix.get(ctrl_idx, "")
                        if sub.startswith("/") or sub.startswith("~/"):
                            full = sub.lstrip("~")
                        else:
                            full = "/" + "/".join(p.strip("/") for p in (pref, sub) if p and p.strip("/"))
                        full = full.replace("[action]", b.name)
                        comps.add(ComponentRec(kind="endpoint", name=f"{meth} {full}", line=li.line(b.header_start + max(0, header_str.find(a))) if a in header_str else start,
                                               confidence="high", detail=f"action {b.name}",
                                               metadata={"method": meth, "path": full, "framework": "ASP.NET", "handler": qn}))
                    if a in AUTH_ATTRS:
                        comps.add(ComponentRec(kind="auth", name=f"[{a}]", line=start, confidence="high", detail=f"on {b.name}",
                                               metadata={"attribute": a, "target": qn, "scope": "method"}))
                    if a in TEST_ATTRS:
                        test_count += 1
                        comps.add(ComponentRec(kind="test", name=qn, line=start, confidence="high", detail=f"[{a}]",
                                               metadata={"framework": (res.metrics.get("test_frameworks") or ["xUnit/NUnit/MSTest"])[0]}))
                    if a in ("AutomaticRetry", "DisableConcurrentExecution"):
                        comps.add(ComponentRec(kind="background_job", name=qn, line=start, confidence="medium", detail=f"[{a}] (Hangfire)"))
                if b.name == "Main" and " static " in f" {b.prefix} ":
                    comps.add(ComponentRec(kind="entry_point", name=f"{qn}()", line=start, confidence="high", detail="static Main"))
        # Expression-bodied members (=> ...) and interface/abstract members (no body).
        known = {(sym.name, sym.line_start) for sym in res.symbols}
        type_blocks = [(j, bb) for j, bb in enumerate(blocks) if bb.kind == "type"]
        for m in EXPR_MEMBER_RE.finditer(code_nostr):
            name = m.group("name")
            if name in CONTROL_WORDS:
                continue
            line = li.line(m.start("name"))
            if (name, line) in known:
                continue
            owner = None
            for j, bb in type_blocks:
                if bb.open < m.start() < bb.close and (owner is None or bb.open > blocks[owner].open):
                    owner = j
            if owner is None:
                continue
            arrow = m.group("arrow") == "=>"
            if not arrow and blocks[owner].type_kw not in ("interface",) and "abstract" not in m.group(0) and "extern" not in m.group(0) and "partial" not in m.group(0):
                continue
            seg_start = max(code_nostr.rfind(";", 0, m.start()), code_nostr.rfind("}", 0, m.start()), code_nostr.rfind("{", 0, m.start())) + 1
            attrs = _attrs_in(code_str[seg_start : m.start("name")])
            qn = qualified_name(blocks, owner) + "." + name
            if ns_prefix:
                qn = f"{ns_prefix}.{qn}"
            res.symbols.append(SymbolRec(kind="method", name=name, line_start=line, line_end=line, qualified_name=qn, parent=blocks[owner].name,
                                         complexity=1 + len(re.findall(r"&&|\|\||\?\?", m.group(0))) if arrow else None, length=1, nesting=0,
                                         params=count_params(m.group("params")),
                                         metadata={"complexity_method": "keyword_estimate", "expression_bodied": arrow, "abstract": not arrow,
                                                   "attributes": [a for a, _ in attrs][:10]}))
            pref = controller_prefix.get(owner, "")
            for a, args in attrs:
                if a in HTTP_ATTR and (owner in controller_prefix or a != "Route"):
                    meth = HTTP_ATTR[a] or "ANY"
                    sub = _first_str(args) or ""
                    full = sub.lstrip("~") if sub.startswith(("/", "~/")) else "/" + "/".join(p.strip("/") for p in (pref, sub) if p and p.strip("/"))
                    comps.add(ComponentRec(kind="endpoint", name=f"{meth} {full}", line=line, confidence="high", detail=f"action {name}",
                                           metadata={"method": meth, "path": full, "framework": "ASP.NET", "handler": qn}))
                if a in AUTH_ATTRS:
                    comps.add(ComponentRec(kind="auth", name=f"[{a}]", line=line, confidence="high", detail=f"on {name}",
                                           metadata={"attribute": a, "target": qn, "scope": "method"}))
                if a in TEST_ATTRS:
                    comps.add(ComponentRec(kind="test", name=qn, line=line, confidence="high", detail=f"[{a}]"))
        # Top-level statements (C# 9+): Program.cs without a Main method that builds/runs a host.
        if task.filename.lower() == "program.cs" and not any(c.kind == "entry_point" for c in comps.items):
            m = re.search(r"\b(?:WebApplication\.CreateBuilder|Host\.CreateDefaultBuilder|CreateHostBuilder|\.Run\s*\(\s*\)|app\.Run)", code_nostr)
            if m:
                comps.add(ComponentRec(kind="entry_point", name="Program.cs top-level statements", line=li.line(m.start()), confidence="high"))
        for m in MINIMAL_API_RE.finditer(code_str):
            verb, path = m.group(1), m.group(2)
            if verb in ("Get", "Post", "Put", "Delete", "Patch", "Methods", "Fallback"):
                meth = verb.upper() if verb not in ("Methods", "Fallback") else "ANY"
                comps.add(ComponentRec(kind="endpoint", name=f"{meth} {path or '(fallback)'}", line=li.line(m.start()), confidence="high",
                                       detail=f"minimal API Map{verb}", metadata={"method": meth, "path": path, "framework": "ASP.NET minimal API"}))
            elif verb == "Hub" and path:
                comps.add(ComponentRec(kind="integration", name=f"SignalR hub {path}", line=li.line(m.start()), confidence="high", metadata={"protocol": "WebSocket"}))
            elif verb in ("Controllers", "ControllerRoute"):
                comps.add(ComponentRec(kind="entry_point", name=f"Map{verb}()", line=li.line(m.start()), confidence="medium", detail="MVC routing"))
        # Data access
        for m in DBCONTEXT_RE.finditer(code_nostr):
            comps.add(ComponentRec(kind="db_access", name="EF Core DbContext", line=li.line(m.start()), confidence="high", detail=m.group(1),
                                   metadata={"orm": "Entity Framework", "context": m.group(1)}))
        for m in DBSET_RE.finditer(code_nostr):
            comps.add(ComponentRec(kind="db_table", name=m.group(2), line=li.line(m.start()), confidence="medium",
                                   detail=f"DbSet<{m.group(1)}>", metadata={"orm": "Entity Framework", "entity": m.group(1)}))
        for m in TABLE_ATTR_RE.finditer(code_str):
            comps.add(ComponentRec(kind="db_table", name=m.group(1), line=li.line(m.start()), confidence="high",
                                   detail=f"[Table] on {m.group(2)}", metadata={"orm": "Entity Framework", "entity": m.group(2)}))
        for m in SQL_LIT_RE.finditer(code_str):
            op = m.group(1).split()[0].upper()
            comps.add(ComponentRec(kind="db_access", name="raw SQL", line=li.line(m.start()), confidence="medium", detail=op,
                                   metadata={"operation": op}))
        for m in re.finditer(r"\bnew\s+(SqlConnection|SqlCommand|NpgsqlConnection|MySqlConnection|OracleConnection|SqliteConnection|MongoClient|OleDbConnection|OdbcConnection)\b", code_nostr):
            comps.add(ComponentRec(kind="db_access", name=m.group(1), line=li.line(m.start()), confidence="high", detail="ADO.NET/driver object"))
        for m in re.finditer(r"\.\s*(Query|QueryAsync|QueryFirst\w*|Execute|ExecuteAsync|QuerySingle\w*)\s*<", code_nostr):
            if "Dapper" in usings:
                comps.add(ComponentRec(kind="db_access", name="Dapper", line=li.line(m.start()), confidence="high", detail=m.group(1)))
        # Configuration (names only)
        for rx in (CONFIG_RE, ENV_RE, APPSETTINGS_RE):
            for m in rx.finditer(code_str):
                name = next((g for g in m.groups() if g), None)
                if name:
                    comps.add(ComponentRec(kind="config_ref", name=name, line=li.line(m.start()), confidence="high", detail="configuration key",
                                           metadata={"accessor": m.group(0).split("(")[0].split("[")[0].strip()[:60]}))
        # Integrations
        for m in HTTP_CALL_RE.finditer(code_str):
            url = m.group(2)
            hosts = url_hosts(url) if url else []
            if hosts or url:
                comps.add(ComponentRec(kind="integration", name=hosts[0][0] if hosts else "relative HTTP call", line=li.line(m.start()),
                                       confidence="high" if hosts else "medium", detail=f"HttpClient.{m.group(1)}",
                                       metadata={"client": "HttpClient", "protocol": "HTTP"}))
        for host, off in url_hosts(code_str)[:200]:
            comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="URL literal",
                                   metadata={"evidence": "url_literal", "protocol": "HTTP"}))
        for m in re.finditer(r"\b(?:AddAuthentication|AddJwtBearer|AddAuthorization|UseAuthentication|UseAuthorization|AddMicrosoftIdentityWebApi|AddIdentity\w*)\s*\(", code_nostr):
            comps.add(ComponentRec(kind="auth", name=m.group(0).rstrip("( "), line=li.line(m.start()), confidence="high", detail="authentication/authorization setup"))
        for m in re.finditer(r"\b(?:AddHangfire|AddQuartz|AddHostedService|RecurringJob\.AddOrUpdate|BackgroundJob\.Enqueue)\b", code_nostr):
            comps.add(ComponentRec(kind="background_job", name=m.group(0), line=li.line(m.start()), confidence="high"))
        for m in re.finditer(r"\b(?:AddStackExchangeRedisCache|AddMemoryCache|AddDistributedMemoryCache|AddResponseCaching|AddOutputCache)\b", code_nostr):
            comps.add(ComponentRec(kind="cache", name=m.group(0), line=li.line(m.start()), confidence="high"))
        # Logging / errors
        log_calls = len(LOG_RE.findall(code_nostr))
        console = len(re.findall(r"\bConsole\.Write(?:Line)?\s*\(", code_nostr))
        res.metrics.update({"log_calls": log_calls, "console_writes": console, "test_count": test_count})
        if log_calls and not any(c.kind == "logging" for c in comps.items):
            comps.add(ComponentRec(kind="logging", name="ILogger/Log", line=None, confidence="medium", metadata={"calls": log_calls}))
        try_count = len(re.findall(r"\btry\s*\{", code_nostr))
        catch_count = len(re.findall(r"\bcatch\b", code_nostr))
        empty = list(EMPTY_CATCH_RE.finditer(code_nostr))
        for m in empty[:50]:
            res.quality.append(QualityRec(rule_id="CS-EMPTY-CATCH", category="error_handling", severity="medium",
                                          message="empty catch block swallows exceptions", line=li.line(m.start()), basis="heuristic"))
        generic_catch = len(re.findall(r"\bcatch\s*(?:\(\s*(?:System\.)?Exception\b[^)]*\))?\s*\{", code_nostr))
        res.metrics.update({"try_count": try_count, "catch_count": catch_count, "swallowed_exceptions": len(empty), "broad_except": generic_catch,
                            "throw_count": len(re.findall(r"\bthrow\b", code_nostr))})
        if try_count:
            comps.add(ComponentRec(kind="error_handling", name="exception handling", line=None, confidence="medium",
                                   metadata={"try_count": try_count, "catch_count": catch_count, "empty_catch": len(empty), "generic_catch": generic_catch}))
        res.components = comps.items
        funcs = [s for s in res.symbols if s.kind in ("function", "method")]
        res.metrics["todo_count"] = count_todos(text)
        res.metrics["function_count"] = len(funcs)
        res.metrics["class_count"] = sum(1 for s in res.symbols if s.kind in ("class", "record", "struct"))
        res.metrics["complexity_method"] = "keyword_estimate"
        if funcs:
            cxs = [f.complexity or 1 for f in funcs]
            res.metrics["avg_complexity"] = round(sum(cxs) / len(cxs), 2)
            res.metrics["max_complexity"] = max(cxs)
        res.metrics["naming"] = naming_summary(f.name for f in funcs)
        return res
