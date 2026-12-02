"""JavaScript / TypeScript / JSX / TSX / Vue / Svelte analyzer (pattern-based).

No JavaScript engine or parser is executed: a comment/string/regex/template-literal aware scanner
plus brace matching recovers the structure. Complexity is a keyword estimate (decision keywords,
``&&``, ``||``) and is labelled as such.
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

DB_PACKAGES = {
    "mongoose": "MongoDB (mongoose)", "mongodb": "MongoDB", "sequelize": "Sequelize ORM", "@prisma/client": "Prisma ORM",
    "prisma": "Prisma ORM", "typeorm": "TypeORM", "knex": "Knex", "pg": "PostgreSQL (pg)", "pg-promise": "PostgreSQL (pg-promise)",
    "mysql": "MySQL", "mysql2": "MySQL", "sqlite3": "SQLite", "better-sqlite3": "SQLite", "mssql": "SQL Server", "tedious": "SQL Server",
    "oracledb": "Oracle", "@mikro-orm/core": "MikroORM", "drizzle-orm": "Drizzle ORM", "objection": "Objection.js",
    "@supabase/supabase-js": "Supabase", "firebase-admin": "Firebase", "dynamoose": "DynamoDB", "@aws-sdk/client-dynamodb": "DynamoDB",
    "kysely": "Kysely", "neo4j-driver": "Neo4j", "cassandra-driver": "Cassandra", "@elastic/elasticsearch": "Elasticsearch",
}
CACHE_PACKAGES = {"redis": "Redis", "ioredis": "Redis", "memcached": "Memcached", "node-cache": "in-process cache", "lru-cache": "in-process cache",
                  "@nestjs/cache-manager": "Nest cache", "cache-manager": "cache-manager"}
QUEUE_PACKAGES = {"amqplib": "RabbitMQ", "amqp-connection-manager": "RabbitMQ", "kafkajs": "Kafka", "@azure/service-bus": "Azure Service Bus",
                  "@aws-sdk/client-sqs": "AWS SQS", "aws-sdk/clients/sqs": "AWS SQS", "nats": "NATS", "mqtt": "MQTT",
                  "@google-cloud/pubsub": "Google Pub/Sub", "zeromq": "ZeroMQ"}
BACKGROUND_PACKAGES = {"bull": "Bull", "bullmq": "BullMQ", "agenda": "Agenda", "node-cron": "node-cron", "cron": "cron",
                       "node-schedule": "node-schedule", "bee-queue": "Bee-Queue", "@nestjs/schedule": "Nest schedule"}
AUTH_PACKAGES = {"jsonwebtoken": "JWT (jsonwebtoken)", "jose": "JWT (jose)", "passport": "Passport", "passport-jwt": "Passport JWT",
                 "express-session": "express-session", "next-auth": "NextAuth", "@auth0/auth0-react": "Auth0", "@azure/msal-browser": "MSAL",
                 "@azure/msal-node": "MSAL", "bcrypt": "bcrypt", "bcryptjs": "bcrypt", "@nestjs/passport": "Nest Passport",
                 "@nestjs/jwt": "Nest JWT", "firebase/auth": "Firebase Auth", "keycloak-js": "Keycloak", "oidc-client": "OIDC client",
                 "express-jwt": "express-jwt", "helmet": "helmet (HTTP headers)", "csurf": "CSRF protection"}
INTEGRATION_PACKAGES = {"axios": "HTTP (axios)", "node-fetch": "HTTP (node-fetch)", "got": "HTTP (got)", "superagent": "HTTP (superagent)",
                        "request": "HTTP (request)", "ky": "HTTP (ky)", "undici": "HTTP (undici)", "aws-sdk": "AWS SDK", "@aws-sdk": "AWS SDK",
                        "@azure": "Azure SDK", "@google-cloud": "Google Cloud SDK", "googleapis": "Google APIs", "stripe": "Stripe",
                        "twilio": "Twilio", "nodemailer": "SMTP (nodemailer)", "@sendgrid/mail": "SendGrid", "socket.io": "Socket.IO",
                        "socket.io-client": "Socket.IO", "ws": "WebSocket", "@grpc/grpc-js": "gRPC", "soap": "SOAP", "ssh2": "SSH",
                        "basic-ftp": "FTP", "openai": "OpenAI API", "@anthropic-ai/sdk": "Anthropic API", "@slack/web-api": "Slack",
                        "graphql-request": "GraphQL client", "@apollo/client": "GraphQL (Apollo)", "firebase": "Firebase"}
LOGGING_PACKAGES = {"winston": "winston", "pino": "pino", "bunyan": "bunyan", "log4js": "log4js", "morgan": "morgan", "debug": "debug",
                    "loglevel": "loglevel", "@nestjs/common": None}
TEST_PACKAGES = {"jest": "jest", "@jest/globals": "jest", "mocha": "mocha", "chai": "chai", "vitest": "vitest", "jasmine": "jasmine",
                 "@playwright/test": "playwright", "cypress": "cypress", "@testing-library/react": "testing-library", "supertest": "supertest",
                 "ava": "ava", "tape": "tape", "sinon": "sinon"}
WEB_FRAMEWORKS = {"express": "Express", "koa": "Koa", "@koa/router": "Koa", "koa-router": "Koa", "fastify": "Fastify",
                  "@nestjs/common": "NestJS", "@nestjs/core": "NestJS", "@hapi/hapi": "hapi", "hapi": "hapi", "restify": "restify",
                  "next": "Next.js", "nuxt": "Nuxt", "react": "React", "vue": "Vue", "@angular/core": "Angular", "svelte": "Svelte",
                  "electron": "Electron", "react-native": "React Native", "@remix-run/node": "Remix", "hono": "Hono"}

HTTP_CLIENT_RECEIVERS = {"axios", "$http", "http", "https", "got", "ky", "superagent", "request", "fetch", "client", "httpClient",
                         "this.http", "this.httpClient", "instance", "api.client", "$", "jQuery", "agent", "supertest", "chai", "Vue.http",
                         "this.$http", "this.axios", "apiClient", "fetcher"}
ROUTE_RE = re.compile(
    r"""(?P<recv>[A-Za-z_$][\w$.]*)\s*\.\s*(?P<verb>get|post|put|delete|patch|all|options|head|use)\s*\(\s*(?P<q>['"`])(?P<path>/[^'"`\n]{0,300})(?P=q)"""
)
NEST_CTRL_RE = re.compile(r"""@Controller\(\s*(?:(['"`])([^'"`]*)\1)?""")
NEST_ROUTE_RE = re.compile(r"""@(Get|Post|Put|Delete|Patch|All|Options|Head)\(\s*(?:(['"`])([^'"`]*)\2)?\s*\)""")
ROUTE_OBJ_RE = re.compile(r"""method\s*:\s*['"`](GET|POST|PUT|DELETE|PATCH|OPTIONS|HEAD|\*)['"`][^{}]{0,200}?(?:url|path)\s*:\s*['"`](/[^'"`]*)['"`]""", re.I)
ROUTE_OBJ_RE2 = re.compile(r"""(?:url|path)\s*:\s*['"`](/[^'"`]*)['"`][^{}]{0,200}?method\s*:\s*['"`](GET|POST|PUT|DELETE|PATCH|OPTIONS|HEAD|\*)['"`]""", re.I)
IMPORT_FROM_RE = re.compile(r"""(?m)^\s*(?:import|export)\s+(?:type\s+)?(?:(?P<what>[\w$*{}\s,]+?)\s+from\s+)?(?P<q>['"])(?P<mod>[^'"\n]+)(?P=q)""")
REQUIRE_RE = re.compile(r"""\brequire\s*\(\s*(['"`])([^'"`\n]+)\1\s*\)""")
DYN_IMPORT_RE = re.compile(r"""\bimport\s*\(\s*(['"`])([^'"`\n]+)\1\s*\)""")
ENV_RE = re.compile(r"""\b(?:process\.env|import\.meta\.env)(?:\.([A-Za-z_][\w]*)|\[\s*['"`]([^'"`]+)['"`]\s*\])""")
FETCH_RE = re.compile(r"""\b(?P<fn>fetch|axios(?:\.(?:get|post|put|delete|patch|request|head))?|got(?:\.(?:get|post|put|delete|patch))?|ky(?:\.(?:get|post|put|delete|patch))?|superagent\.(?:get|post|put|delete))\s*\(\s*(?P<q>['"`])(?P<url>[^'"`\n]{1,500})(?P=q)""")
TEST_CALL_RE = re.compile(r"""(?m)^\s*(?P<fn>describe|it|test|context|suite)(?:\.(?:only|skip|each\([^)]*\)))?\s*\(\s*(?P<q>['"`])(?P<name>[^'"`\n]{0,200})(?P=q)""")
LISTEN_RE = re.compile(r"""\.\s*listen\s*\(""")
CONSOLE_RE = re.compile(r"""\bconsole\.(log|info|warn|error|debug|trace)\s*\(""")
LOGGER_CALL_RE = re.compile(r"""\b(?:logger|log|this\.logger|this\.log)\.(info|warn|warning|error|debug|trace|fatal|log)\s*\(""")
EMPTY_CATCH_RE = re.compile(r"""\bcatch\s*(?:\(\s*[\w$]*\s*\))?\s*\{\s*\}""")
EMPTY_PROMISE_CATCH_RE = re.compile(r"""\.catch\(\s*(?:\(\s*[\w$]*\s*\)|[\w$]+)\s*=>\s*(?:\{\s*\}|null|undefined)\s*\)""")
SQL_LIT_RE = re.compile(r"""(['"`])\s*(SELECT\s+[\s\S]{1,200}?\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)""", re.I)
TYPEORM_ENTITY_RE = re.compile(r"""@Entity\(\s*(?:(['"`])([^'"`]+)\1)?[^)]*\)\s*(?:export\s+)?(?:default\s+)?class\s+(\w+)""")
MONGOOSE_MODEL_RE = re.compile(r"""\bmodel\s*(?:<[^>]*>)?\(\s*(['"`])(\w+)\1""")


def _vue_script_only(text: str) -> str:
    """Blank everything outside <script> blocks of a .vue/.svelte file, keeping line numbers."""
    out = []
    pos = 0
    for m in re.finditer(r"(?is)<script\b[^>]*>(.*?)</script\s*>", text):
        out.append(re.sub(r"[^\n]", " ", text[pos : m.start(1)]))
        out.append(m.group(1))
        pos = m.end(1)
    out.append(re.sub(r"[^\n]", " ", text[pos:]))
    return "".join(out)


def _match(module: str, table: dict) -> str | None:
    for key, label in table.items():
        if module == key or module.startswith(key + "/"):
            return label
    return None


class JavaScriptAnalyzer(LanguageAnalyzer):
    name = "js-pattern"
    version = "1.0"
    languages = {"JavaScript", "TypeScript", "Vue", "Svelte"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        lang = task.language or "JavaScript"
        src = _vue_script_only(text) if lang in ("Vue", "Svelte") or task.filename.lower().endswith((".vue", ".svelte")) else text
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        long_lines = sum(1 for ln in src.split("\n") if len(ln) > max_len)
        if long_lines:
            res.notes.append(f"{long_lines} line(s) longer than {max_len} chars truncated for pattern matching (minified code?)")
            res.partial = True
        src = cap_long_lines(src, max_len)
        code_str, code_nostr = strip_source(src, "js")
        li = LineIndex(src)
        comps = ComponentCollector()
        modules: dict[str, int] = {}

        def in_code(pos: int) -> bool:
            """True when ``pos`` is real code (not inside a string literal or comment)."""
            return 0 <= pos < len(code_nostr) and code_nostr[pos] == src[pos] and not src[pos].isspace()
        # ---- imports
        for m in IMPORT_FROM_RE.finditer(code_str):
            mod = m.group("mod")
            what = (m.group("what") or "").strip()
            names = [n.strip() for n in re.split(r"[{},\s]+", what) if n.strip() and n.strip() not in ("as", "*", "type")][:30]
            line = li.line(m.start("mod"))
            res.imports.append(ImportRec(module=mod, line=line, names=names, kind="import", is_relative=mod.startswith(".")))
            modules.setdefault(mod, line)
        for rx, kind in ((REQUIRE_RE, "require"), (DYN_IMPORT_RE, "dynamic")):
            for m in rx.finditer(code_str):
                mod = m.group(2)
                line = li.line(m.start(2))
                res.imports.append(ImportRec(module=mod, line=line, kind=kind, is_relative=mod.startswith(".")))
                modules.setdefault(mod, line)
        frameworks = []
        for mod, line in modules.items():
            for table, kind in ((DB_PACKAGES, "db_access"), (CACHE_PACKAGES, "cache"), (QUEUE_PACKAGES, "queue"),
                                (BACKGROUND_PACKAGES, "background_job"), (AUTH_PACKAGES, "auth"), (INTEGRATION_PACKAGES, "integration")):
                label = _match(mod, table)
                if label:
                    comps.add(ComponentRec(kind=kind, name=label, line=line, detail=f"import '{mod}'", confidence="medium",
                                           metadata={"evidence": "import", "module": mod}))
            fw = _match(mod, WEB_FRAMEWORKS)
            if fw and fw not in frameworks:
                frameworks.append(fw)
            lg = _match(mod, LOGGING_PACKAGES)
            if lg:
                comps.add(ComponentRec(kind="logging", name=lg, line=line, confidence="high", metadata={"framework": lg}))
            tf = _match(mod, TEST_PACKAGES)
            if tf:
                res.metrics.setdefault("test_frameworks", [])
                if tf not in res.metrics["test_frameworks"]:
                    res.metrics["test_frameworks"].append(tf)
        if frameworks:
            res.metrics["frameworks"] = frameworks
        server_fw = next((f for f in frameworks if f in ("Express", "Koa", "Fastify", "NestJS", "hapi", "restify", "Hono")), None)
        # ---- structure
        blocks = parse_blocks(code_nostr)
        annotate_blocks(code_nostr, blocks)
        cx = function_complexities(code_nostr, blocks, "c")
        nest = function_nesting(blocks)
        for i, b in enumerate(blocks):
            if b.kind == "type" and b.name:
                kw = b.type_kw or "class"
                kind = {"interface": "interface", "enum": "enum"}.get(kw, "class")
                ext = re.search(r"\bextends\s+([\w$.]+)", code_nostr[b.header_start : b.open])
                res.symbols.append(SymbolRec(kind=kind, name=b.name, line_start=li.line(b.name_offset), line_end=li.line(b.close),
                                             qualified_name=qualified_name(blocks, i), length=li.line(b.close) - li.line(b.name_offset) + 1,
                                             metadata={"extends": ext.group(1) if ext else None, "complexity_method": "keyword_estimate"}))
            elif b.kind == "function" and b.name:
                owner = enclosing(blocks, i, {"type", "function", "object"})
                is_method = owner != -1 and blocks[owner].kind in ("type", "object")
                start = li.line(b.name_offset)
                end = li.line(b.close)
                res.symbols.append(SymbolRec(kind="method" if is_method else "function", name=b.name, line_start=start, line_end=end,
                                             qualified_name=qualified_name(blocks, i),
                                             parent=blocks[owner].name if owner != -1 else None, complexity=cx.get(i),
                                             length=end - start + 1, nesting=nest.get(i, 0), params=count_params(b.params),
                                             metadata={"complexity_method": "keyword_estimate",
                                                       "async": "async" in (b.prefix or "")[-40:]}))
        # TS interfaces/types/enums without a body we could match ('type X = ...;')
        for m in re.finditer(r"(?m)^\s*(?:export\s+)?(?:declare\s+)?type\s+([A-Z]\w*)\s*(?:<[^>]*>)?\s*=", code_nostr):
            res.symbols.append(SymbolRec(kind="type", name=m.group(1), line_start=li.line(m.start(1)), qualified_name=m.group(1)))
        # Expression-bodied arrow functions: const f = (a) => a + 1;
        known = {(s.name, s.line_start) for s in res.symbols}
        for m in re.finditer(r"(?m)^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]{0,120})?=\s*(?:async\s+)?(?:\([^()\n]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=\n]{0,80})?=>\s*(?!\{)", code_nostr):
            ln = li.line(m.start(1))
            if (m.group(1), ln) not in known:
                res.symbols.append(SymbolRec(kind="function", name=m.group(1), line_start=ln, line_end=ln, qualified_name=m.group(1),
                                             complexity=1, length=1, nesting=0, metadata={"complexity_method": "keyword_estimate", "arrow_expression": True}))
        # ---- routes
        for m in ROUTE_RE.finditer(code_str):
            if not in_code(m.start()):
                continue
            recv, verb, path = m.group("recv"), m.group("verb"), m.group("path")
            if recv in HTTP_CLIENT_RECEIVERS or recv.endswith((".http", "Http", "Client", "client", "axios", "api.get")):
                continue
            if verb == "use":
                comps.add(ComponentRec(kind="endpoint", name=f"MOUNT {path}", line=li.line(m.start()), confidence="medium",
                                       detail=f"{recv}.use() router mount", metadata={"method": "MOUNT", "path": path, "framework": server_fw or "Express-style"}))
                continue
            meth = "ANY" if verb == "all" else verb.upper()
            comps.add(ComponentRec(kind="endpoint", name=f"{meth} {path}", line=li.line(m.start()), confidence="high" if server_fw else "medium",
                                   detail=f"{recv}.{verb}()", metadata={"method": meth, "path": path, "framework": server_fw or "Express-style", "router": recv}))
        for rx, mi, pi in ((ROUTE_OBJ_RE, 1, 2), (ROUTE_OBJ_RE2, 2, 1)):
            for m in rx.finditer(code_str):
                meth = m.group(mi).upper()
                comps.add(ComponentRec(kind="endpoint", name=f"{meth} {m.group(pi)}", line=li.line(m.start()), confidence="medium",
                                       detail="route object", metadata={"method": meth, "path": m.group(pi), "framework": server_fw or "hapi/Fastify"}))
        prefix = ""
        cm = NEST_CTRL_RE.search(code_str)
        if cm:
            prefix = cm.group(2) or ""
            comps.add(ComponentRec(kind="endpoint", name=f"CONTROLLER /{prefix.strip('/')}", line=li.line(cm.start()), confidence="medium",
                                   detail="NestJS @Controller", metadata={"method": "CONTROLLER", "path": "/" + prefix.strip("/"), "framework": "NestJS"}))
            for m in NEST_ROUTE_RE.finditer(code_str):
                sub = m.group(3) or ""
                full = "/" + "/".join(p for p in (prefix.strip("/"), sub.strip("/")) if p)
                comps.add(ComponentRec(kind="endpoint", name=f"{m.group(1).upper()} {full}", line=li.line(m.start()), confidence="high",
                                       detail="NestJS decorator", metadata={"method": m.group(1).upper(), "path": full, "framework": "NestJS"}))
        rp = task.rel_path.replace("\\", "/")
        nm = re.search(r"(?:^|/)pages/api/(.+)\.(?:js|ts|jsx|tsx)$", rp)
        if nm:
            route = "/api/" + re.sub(r"(?:^|/)index$", "", nm.group(1))
            comps.add(ComponentRec(kind="endpoint", name=f"ANY {route}", line=1, confidence="high", detail="Next.js API route (file-based)",
                                   metadata={"method": "ANY", "path": route, "framework": "Next.js"}))
        am = re.search(r"(?:^|/)app/(.*?)/?route\.(?:js|ts)$", rp)
        if am:
            route = "/" + am.group(1).strip("/")
            for m in re.finditer(r"export\s+(?:async\s+)?function\s+(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b", code_nostr):
                comps.add(ComponentRec(kind="endpoint", name=f"{m.group(1)} {route}", line=li.line(m.start()), confidence="high",
                                       detail="Next.js route handler", metadata={"method": m.group(1), "path": route, "framework": "Next.js"}))
        # ---- integrations
        for m in FETCH_RE.finditer(code_str):
            if not in_code(m.start()):
                continue
            url = m.group("url")
            hosts = url_hosts(url)
            name = hosts[0][0] if hosts else ("relative API call" if url.startswith("/") else None)
            if name:
                comps.add(ComponentRec(kind="integration", name=name, line=li.line(m.start()), confidence="high" if hosts else "medium",
                                       detail=f"{m.group('fn')}('{url[:80]}')" if not hosts else f"{m.group('fn')}()",
                                       metadata={"client": m.group("fn"), "protocol": "HTTP", "relative": not hosts}))
        for host, off in url_hosts(code_str)[:200]:
            comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="URL literal",
                                   metadata={"evidence": "url_literal", "protocol": "HTTP"}))
        # ---- db
        for m in SQL_LIT_RE.finditer(code_str):
            comps.add(ComponentRec(kind="db_access", name="raw SQL", line=li.line(m.start()), confidence="medium",
                                   detail=m.group(2).split()[0].upper(), metadata={"operation": m.group(2).split()[0].upper()}))
        for m in TYPEORM_ENTITY_RE.finditer(code_str):
            comps.add(ComponentRec(kind="db_table", name=m.group(2) or m.group(3), line=li.line(m.start()), confidence="high",
                                   detail=f"TypeORM entity {m.group(3)}", metadata={"orm": "TypeORM", "model": m.group(3)}))
        if any(k in modules for k in ("mongoose",)):
            for m in MONGOOSE_MODEL_RE.finditer(code_str):
                comps.add(ComponentRec(kind="db_table", name=m.group(2), line=li.line(m.start()), confidence="high",
                                       detail="mongoose model", metadata={"orm": "mongoose", "model": m.group(2)}))
        # ---- config refs (names only)
        for m in ENV_RE.finditer(code_str):
            if not in_code(m.start()):
                continue
            name = m.group(1) or m.group(2)
            comps.add(ComponentRec(kind="config_ref", name=name, line=li.line(m.start()), confidence="high", detail="process.env",
                                   metadata={"accessor": "process.env" if "process" in m.group(0) else "import.meta.env"}))
        # ---- tests
        test_count = 0
        for m in TEST_CALL_RE.finditer(code_str):
            if not in_code(m.start("fn")):
                continue
            if m.group("fn") in ("it", "test"):
                test_count += 1
            if task.is_test or m.group("fn") in ("describe", "suite"):
                comps.add(ComponentRec(kind="test", name=m.group("name") or m.group("fn"), line=li.line(m.start()), confidence="high",
                                       detail=m.group("fn"), metadata={"framework": (res.metrics.get("test_frameworks") or ["jest/mocha"])[0]}))
        res.metrics["test_count"] = test_count
        # ---- entry points
        for m in LISTEN_RE.finditer(code_nostr):
            comps.add(ComponentRec(kind="entry_point", name="server.listen()", line=li.line(m.start()), confidence="high",
                                   detail="HTTP server start", metadata={"framework": server_fw}))
        if src.startswith("#!") and "node" in src.split("\n", 1)[0]:
            comps.add(ComponentRec(kind="entry_point", name="node script (shebang)", line=1, confidence="high"))
        if re.search(r"\b(?:ReactDOM\.render|createRoot\s*\(|createApp\s*\(|bootstrapModule\s*\(|new\s+Vue\s*\()", code_nostr):
            m = re.search(r"\b(?:ReactDOM\.render|createRoot\s*\(|createApp\s*\(|bootstrapModule\s*\(|new\s+Vue\s*\()", code_nostr)
            comps.add(ComponentRec(kind="entry_point", name="front-end bootstrap", line=li.line(m.start()), confidence="medium"))
        # ---- logging / error handling
        console_calls = len(CONSOLE_RE.findall(code_nostr))
        logger_calls = len(LOGGER_CALL_RE.findall(code_nostr))
        res.metrics["console_calls"] = console_calls
        res.metrics["log_calls"] = logger_calls
        if console_calls and not any(c.kind == "logging" for c in comps.items):
            comps.add(ComponentRec(kind="logging", name="console", line=None, confidence="high", metadata={"framework": "console", "calls": console_calls}))
        try_count = len(re.findall(r"\btry\s*\{", code_nostr))
        catch_count = len(re.findall(r"\bcatch\b", code_nostr)) + len(re.findall(r"\.catch\s*\(", code_nostr))
        empty = list(EMPTY_CATCH_RE.finditer(code_nostr)) + list(EMPTY_PROMISE_CATCH_RE.finditer(code_nostr))
        for m in empty[:50]:
            res.quality.append(QualityRec(rule_id="JS-EMPTY-CATCH", category="error_handling", severity="medium",
                                          message="empty catch handler silently swallows errors", line=li.line(m.start()), basis="heuristic"))
        res.metrics.update({"try_count": try_count, "catch_count": catch_count, "swallowed_exceptions": len(empty),
                            "throw_count": len(re.findall(r"\bthrow\b", code_nostr))})
        if try_count or catch_count:
            comps.add(ComponentRec(kind="error_handling", name="exception handling", line=None, confidence="medium",
                                   metadata={"try_count": try_count, "catch_count": catch_count, "empty_catch": len(empty)}))
        if re.search(r"\beval\s*\(", code_nostr):
            res.metrics["eval_calls"] = len(re.findall(r"\beval\s*\(", code_nostr))
        # ---- metrics
        res.components = comps.items
        funcs = [s for s in res.symbols if s.kind in ("function", "method")]
        res.metrics["todo_count"] = count_todos(text)
        res.metrics["function_count"] = len(funcs)
        res.metrics["class_count"] = sum(1 for s in res.symbols if s.kind == "class")
        res.metrics["complexity_method"] = "keyword_estimate"
        if funcs:
            cxs = [f.complexity or 1 for f in funcs]
            res.metrics["avg_complexity"] = round(sum(cxs) / len(cxs), 2)
            res.metrics["max_complexity"] = max(cxs)
        res.metrics["naming"] = naming_summary(f.name for f in funcs)
        return res
