"""Java analyzer (pattern-based) with best-effort support for Kotlin, Scala and Groovy.

Structure comes from a comment/string-aware scanner and brace matching; Spring / JAX-RS / JPA /
messaging annotations are read from the declaration headers. Not a Java compiler front-end.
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

PACKAGE_RE = re.compile(r"(?m)^\s*package\s+([\w.]+)")
IMPORT_RE = re.compile(r"(?m)^\s*import\s+(static\s+)?([\w.]+(?:\.\*)?)(?:\s+as\s+\w+)?\s*;?")
ANNOT_RE = re.compile(r"@([\w.]+)\s*(\((?:[^()]|\([^()]*\))*\))?")
MAPPING = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE", "PatchMapping": "PATCH",
           "RequestMapping": None, "GET": "GET", "POST": "POST", "PUT": "PUT", "DELETE": "DELETE", "PATCH": "PATCH", "HEAD": "HEAD",
           "OPTIONS": "OPTIONS", "Get": "GET", "Post": "POST", "Put": "PUT", "Delete": "DELETE", "Patch": "PATCH"}
DB_IMPORTS = {"javax.persistence": "JPA", "jakarta.persistence": "JPA", "org.springframework.data": "Spring Data",
              "org.springframework.jdbc": "Spring JDBC", "java.sql": "JDBC", "javax.sql": "JDBC", "org.hibernate": "Hibernate",
              "org.mybatis": "MyBatis", "org.apache.ibatis": "MyBatis", "org.jooq": "jOOQ", "com.mongodb": "MongoDB",
              "org.springframework.data.mongodb": "MongoDB", "io.r2dbc": "R2DBC", "org.jdbi": "Jdbi", "org.elasticsearch": "Elasticsearch",
              "com.datastax": "Cassandra", "org.neo4j": "Neo4j", "org.jetbrains.exposed": "Exposed"}
CACHE_IMPORTS = {"org.springframework.cache": "Spring Cache", "redis.clients": "Redis (Jedis)", "io.lettuce": "Redis (Lettuce)",
                 "org.redisson": "Redis (Redisson)", "com.github.benmanes.caffeine": "Caffeine", "net.sf.ehcache": "Ehcache",
                 "org.ehcache": "Ehcache", "com.hazelcast": "Hazelcast", "org.springframework.data.redis": "Redis"}
QUEUE_IMPORTS = {"org.springframework.kafka": "Kafka", "org.apache.kafka": "Kafka", "org.springframework.amqp": "RabbitMQ",
                 "com.rabbitmq": "RabbitMQ", "javax.jms": "JMS", "jakarta.jms": "JMS", "com.azure.messaging.servicebus": "Azure Service Bus",
                 "software.amazon.awssdk.services.sqs": "AWS SQS", "com.amazonaws.services.sqs": "AWS SQS", "org.apache.activemq": "ActiveMQ",
                 "org.springframework.cloud.stream": "Spring Cloud Stream", "io.nats": "NATS"}
BG_IMPORTS = {"org.quartz": "Quartz", "org.springframework.scheduling": "Spring scheduling", "org.springframework.batch": "Spring Batch"}
AUTH_IMPORTS = {"org.springframework.security": "Spring Security", "io.jsonwebtoken": "JWT (jjwt)", "com.auth0.jwt": "JWT (auth0)",
                "org.keycloak": "Keycloak", "org.apache.shiro": "Apache Shiro", "javax.security": "Java security", "com.nimbusds": "Nimbus JOSE/JWT",
                "org.pac4j": "pac4j"}
INTEG_IMPORTS = {"org.springframework.web.client": "HTTP (RestTemplate)", "org.springframework.web.reactive.function.client": "HTTP (WebClient)",
                 "java.net.http": "HTTP (java.net.http)", "org.apache.http": "HTTP (Apache HttpClient)", "org.apache.hc": "HTTP (Apache HttpClient)",
                 "okhttp3": "HTTP (OkHttp)", "retrofit2": "HTTP (Retrofit)", "feign": "HTTP (Feign)", "org.springframework.cloud.openfeign": "HTTP (Feign)",
                 "javax.ws.rs.client": "HTTP (JAX-RS client)", "com.amazonaws": "AWS SDK", "software.amazon.awssdk": "AWS SDK",
                 "com.azure": "Azure SDK", "com.google.cloud": "Google Cloud SDK", "javax.mail": "SMTP (JavaMail)", "jakarta.mail": "SMTP (JavaMail)",
                 "io.grpc": "gRPC", "javax.xml.ws": "SOAP (JAX-WS)", "jakarta.xml.ws": "SOAP (JAX-WS)", "org.apache.cxf": "SOAP/REST (CXF)",
                 "com.jcraft.jsch": "SSH (JSch)", "org.apache.commons.net.ftp": "FTP", "com.stripe": "Stripe", "com.twilio": "Twilio"}
LOG_IMPORTS = {"org.slf4j": "SLF4J", "org.apache.logging.log4j": "Log4j 2", "org.apache.log4j": "Log4j 1.x", "java.util.logging": "java.util.logging",
               "ch.qos.logback": "Logback", "lombok.extern.slf4j": "Lombok @Slf4j", "mu.KotlinLogging": "kotlin-logging",
               "org.apache.commons.logging": "Commons Logging"}
TEST_IMPORTS = {"org.junit.jupiter": "JUnit 5", "org.junit": "JUnit 4", "junit.framework": "JUnit 3", "org.testng": "TestNG",
                "org.mockito": "Mockito", "org.assertj": "AssertJ", "io.kotest": "Kotest", "org.scalatest": "ScalaTest", "spock.lang": "Spock",
                "io.mockk": "MockK", "org.springframework.boot.test": "Spring Boot Test"}
VALUE_RE = re.compile(r"""@Value\(\s*["']\$\{([^}:"']+)""")
ENV_RE = re.compile(r"""\b(?:System\.getenv|System\.getProperty|env\.getProperty|environment\.getProperty|getProperty)\s*\(\s*"([^"\n]+)\"""")
SQL_LIT_RE = re.compile(r'''"\s*(SELECT\s+[\s\S]{1,200}?\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)''', re.I)
REST_CALL_RE = re.compile(r'''\b\w+\.(getForObject|getForEntity|postForObject|postForEntity|exchange|put|delete|patchForObject|uri|get|post)\s*\(\s*"([^"\n]{1,300})"''')
LOG_CALL_RE = re.compile(r"\b(?:log|logger|LOG|LOGGER)\.(info|debug|warn|error|trace|fatal)\s*\(")
EMPTY_CATCH_RE = re.compile(r"\bcatch\s*\([^)]*\)\s*\{\s*\}")
TABLE_RE = re.compile(r'''@Table\s*\(\s*(?:name\s*=\s*)?"([^"]+)"''')


def _annots(header: str) -> list[tuple[str, str]]:
    return [(m.group(1).split(".")[-1], m.group(2) or "") for m in ANNOT_RE.finditer(header)]


def _paths(args: str) -> list[str]:
    if not args:
        return [""]
    m = re.search(r'(?:value|path)\s*=\s*\{([^}]*)\}', args) or re.search(r'(?:value|path)\s*=\s*("[^"]*")', args)
    region = m.group(1) if m else args
    found = re.findall(r'"([^"]*)"', region)
    return found or [""]


def _methods_from(args: str) -> list[str]:
    ms = re.findall(r"RequestMethod\.(\w+)", args or "")
    return [m.upper() for m in ms] or ["ANY"]


def _join(prefix: str, sub: str) -> str:
    parts = [p.strip("/") for p in (prefix, sub) if p and p.strip("/")]
    return "/" + "/".join(parts)


def _match(mod: str, table: dict[str, str]) -> str | None:
    for k, v in table.items():
        if mod == k or mod.startswith(k + "."):
            return v
    return None


class JavaAnalyzer(LanguageAnalyzer):
    name = "jvm-pattern"
    version = "1.0"
    languages = {"Java", "Kotlin", "Scala", "Groovy"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        lang = task.language or "Java"
        if lang != "Java":
            res.notes.append(f"{lang}: Java-family structural patterns applied (best effort)")
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max_len)
        code_str, code_nostr = strip_source(src, "java")
        li = LineIndex(src)
        comps = ComponentCollector()
        pm = PACKAGE_RE.search(code_nostr)
        package = pm.group(1) if pm else None
        if package:
            res.symbols.append(SymbolRec(kind="namespace", name=package, line_start=li.line(pm.start(1)), qualified_name=package,
                                         metadata={"kind": "package"}))
        for m in IMPORT_RE.finditer(code_nostr):
            mod = m.group(2)
            line = li.line(m.start(2))
            res.imports.append(ImportRec(module=mod, line=line, kind="import" if not m.group(1) else "static_import"))
            for table, kind in ((DB_IMPORTS, "db_access"), (CACHE_IMPORTS, "cache"), (QUEUE_IMPORTS, "queue"), (BG_IMPORTS, "background_job"),
                                (AUTH_IMPORTS, "auth"), (INTEG_IMPORTS, "integration")):
                label = _match(mod, table)
                if label:
                    comps.add(ComponentRec(kind=kind, name=label, line=line, detail=f"import {mod}", confidence="medium",
                                           metadata={"evidence": "import", "module": mod}))
            lg = _match(mod, LOG_IMPORTS)
            if lg:
                comps.add(ComponentRec(kind="logging", name=lg, line=line, confidence="high", metadata={"framework": lg}))
            tf = _match(mod, TEST_IMPORTS)
            if tf:
                res.metrics.setdefault("test_frameworks", [])
                if tf not in res.metrics["test_frameworks"]:
                    res.metrics["test_frameworks"].append(tf)
        blocks = parse_blocks(code_nostr)
        annotate_blocks(code_nostr, blocks)
        cx = function_complexities(code_nostr, blocks, "c")
        nest = function_nesting(blocks)
        class_prefix: dict[int, str] = {}
        test_count = 0
        for i, b in enumerate(blocks):
            hdr_str = code_str[max(b.header_start, b.open - 3000) : b.open]
            if b.kind == "type" and b.name:
                kw = b.type_kw or "class"
                kind = {"interface": "interface", "enum": "enum", "record": "record", "object": "class", "trait": "interface"}.get(kw, "class")
                start = li.line(b.name_offset)
                qn = qualified_name(blocks, i)
                anns = _annots(hdr_str)
                hdr_n = code_nostr[b.header_start : b.open]
                ext = re.search(r"\bextends\s+([\w.<>, ]+?)(?:\s+implements|\s*$)", hdr_n)
                impl = re.search(r"\bimplements\s+([\w.<>, ]+)", hdr_n)
                res.symbols.append(SymbolRec(kind=kind, name=b.name, line_start=start, line_end=li.line(b.close),
                                             qualified_name=f"{package}.{qn}" if package else qn, length=li.line(b.close) - start + 1,
                                             metadata={"annotations": [a for a, _ in anns][:15], "extends": ext.group(1).strip() if ext else None,
                                                       "implements": [x.strip() for x in impl.group(1).split(",")][:10] if impl else []}))
                names = {a for a, _ in anns}
                if names & {"RestController", "Controller", "Path", "RequestMapping"}:
                    pref = ""
                    for a, args in anns:
                        if a in ("RequestMapping", "Path"):
                            pref = _paths(args)[0]
                    class_prefix[i] = pref
                    comps.add(ComponentRec(kind="endpoint", name=f"CONTROLLER {b.name}", line=start, confidence="high",
                                           detail=f"prefix '{pref}'" if pref else "controller", metadata={"method": "CONTROLLER", "path": pref,
                                                                                                         "framework": "JAX-RS" if "Path" in names else "Spring MVC"}))
                if "Entity" in names or "Document" in names or "Table" in names:
                    tm = TABLE_RE.search(hdr_str)
                    comps.add(ComponentRec(kind="db_table", name=tm.group(1) if tm else b.name, line=start, confidence="high",
                                           detail=f"@Entity {b.name}", metadata={"orm": "JPA" if "Document" not in names else "Spring Data MongoDB", "entity": b.name}))
                if "Repository" in names or (ext and "Repository" in ext.group(1)) or (impl and "Repository" in impl.group(1)):
                    comps.add(ComponentRec(kind="db_access", name=f"repository {b.name}", line=start, confidence="high", detail="Spring Data repository/DAO"))
                if names & {"EnableWebSecurity", "EnableMethodSecurity", "EnableGlobalMethodSecurity"}:
                    comps.add(ComponentRec(kind="auth", name="Spring Security configuration", line=start, confidence="high", detail=b.name))
                if "EnableScheduling" in names or "EnableAsync" in names:
                    comps.add(ComponentRec(kind="background_job", name="@EnableScheduling/@EnableAsync", line=start, confidence="high"))
                if "EnableCaching" in names:
                    comps.add(ComponentRec(kind="cache", name="@EnableCaching", line=start, confidence="high"))
                if "SpringBootApplication" in names:
                    comps.add(ComponentRec(kind="entry_point", name=f"@SpringBootApplication {b.name}", line=start, confidence="high"))
            elif b.kind == "function" and b.name:
                owner = enclosing(blocks, i, {"type", "function"})
                is_method = owner != -1 and blocks[owner].kind == "type"
                start = li.line(b.name_offset)
                end = li.line(b.close)
                qn = qualified_name(blocks, i)
                anns = _annots(hdr_str[-1500:])
                names = {a for a, _ in anns}
                res.symbols.append(SymbolRec(kind="method" if is_method else "function", name=b.name, line_start=start, line_end=end,
                                             qualified_name=f"{package}.{qn}" if package else qn, parent=blocks[owner].name if owner != -1 else None,
                                             complexity=cx.get(i), length=end - start + 1, nesting=nest.get(i, 0), params=count_params(b.params),
                                             metadata={"complexity_method": "keyword_estimate", "annotations": [a for a, _ in anns][:10]}))
                pref = class_prefix.get(owner, "")
                http_methods = [a for a, _ in anns if a in MAPPING]
                jaxrs_verb = next((a for a in names if a in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")), None)
                for a, args in anns:
                    if a in MAPPING and a not in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
                        if a == "RequestMapping":
                            meths = _methods_from(args)
                        else:
                            meths = [MAPPING[a]]
                        for p in _paths(args):
                            for meth in meths:
                                full = _join(pref, p)
                                comps.add(ComponentRec(kind="endpoint", name=f"{meth} {full}", line=start, confidence="high", detail=f"handler {b.name}",
                                                       metadata={"method": meth, "path": full, "framework": "Spring MVC", "handler": qn}))
                if jaxrs_verb:
                    sub = next((_paths(args)[0] for a, args in anns if a == "Path"), "")
                    full = _join(pref, sub)
                    comps.add(ComponentRec(kind="endpoint", name=f"{jaxrs_verb} {full}", line=start, confidence="high", detail=f"JAX-RS {b.name}",
                                           metadata={"method": jaxrs_verb, "path": full, "framework": "JAX-RS", "handler": qn}))
                _ = http_methods
                if names & {"Test", "ParameterizedTest", "RepeatedTest", "TestFactory"}:
                    test_count += 1
                    comps.add(ComponentRec(kind="test", name=qn, line=start, confidence="high", detail="@Test",
                                           metadata={"framework": (res.metrics.get("test_frameworks") or ["JUnit"])[0]}))
                if names & {"Scheduled"}:
                    comps.add(ComponentRec(kind="background_job", name=qn, line=start, confidence="high", detail="@Scheduled"))
                for a in names & {"KafkaListener", "RabbitListener", "JmsListener", "SqsListener", "StreamListener", "ServiceBusListener"}:
                    comps.add(ComponentRec(kind="queue", name=f"@{a}", line=start, confidence="high", detail=f"consumer {qn}",
                                           metadata={"direction": "consume", "handler": qn}))
                for a in names & {"PreAuthorize", "Secured", "RolesAllowed", "PermitAll", "DenyAll"}:
                    comps.add(ComponentRec(kind="auth", name=f"@{a}", line=start, confidence="high", detail=f"on {qn}"))
                if names & {"Cacheable", "CacheEvict", "CachePut"}:
                    comps.add(ComponentRec(kind="cache", name="Spring @Cacheable", line=start, confidence="high", detail=qn))
                if b.name == "main" and "static" in (b.prefix or ""):
                    comps.add(ComponentRec(kind="entry_point", name=f"{qn}()", line=start, confidence="high", detail="static main"))
        if task.filename == "Jenkinsfile" or task.filename.lower().endswith(".jenkinsfile"):
            stages = re.findall(r"""\bstage\s*\(\s*['"]([^'"\n]+)['"]""", code_str)
            comps.add(ComponentRec(kind="ci_pipeline", name=f"Jenkins pipeline ({task.filename})", line=1, confidence="high",
                                   detail="Jenkinsfile", metadata={"stages": stages[:50], "declarative": "pipeline" in code_nostr[:2000]}))
        if lang == "Kotlin":
            for m in re.finditer(r"(?m)^\s*fun\s+main\s*\(", code_nostr):
                comps.add(ComponentRec(kind="entry_point", name="main()", line=li.line(m.start()), confidence="high"))
            for m in re.finditer(r"(?m)^\s*(?:(?:private|public|internal|protected|override|suspend|inline)\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*\([^)]*\)[^={\n]*=\s*", code_nostr):
                res.symbols.append(SymbolRec(kind="function", name=m.group(1), line_start=li.line(m.start(1)), line_end=li.line(m.start(1)),
                                             qualified_name=m.group(1), complexity=1, length=1, metadata={"expression_body": True}))
        for m in VALUE_RE.finditer(code_str):
            comps.add(ComponentRec(kind="config_ref", name=m.group(1), line=li.line(m.start()), confidence="high", detail="@Value"))
        for m in ENV_RE.finditer(code_str):
            comps.add(ComponentRec(kind="config_ref", name=m.group(1), line=li.line(m.start()), confidence="high", detail=m.group(0).split("(")[0]))
        for m in SQL_LIT_RE.finditer(code_str):
            op = m.group(1).split()[0].upper()
            comps.add(ComponentRec(kind="db_access", name="raw SQL", line=li.line(m.start()), confidence="medium", detail=op, metadata={"operation": op}))
        for m in re.finditer(r"\b(JdbcTemplate|NamedParameterJdbcTemplate|DriverManager\.getConnection|EntityManager|createNativeQuery|createQuery|prepareStatement)\b", code_nostr):
            comps.add(ComponentRec(kind="db_access", name=m.group(1), line=li.line(m.start()), confidence="high"))
        for m in REST_CALL_RE.finditer(code_str):
            hosts = url_hosts(m.group(2))
            if hosts:
                comps.add(ComponentRec(kind="integration", name=hosts[0][0], line=li.line(m.start()), confidence="high", detail=m.group(1),
                                       metadata={"protocol": "HTTP", "client": m.group(1)}))
        for host, off in url_hosts(code_str)[:200]:
            comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="URL literal",
                                   metadata={"evidence": "url_literal", "protocol": "HTTP"}))
        log_calls = len(LOG_CALL_RE.findall(code_nostr))
        sysout = len(re.findall(r"\bSystem\.(?:out|err)\.print", code_nostr)) + len(re.findall(r"\bprintStackTrace\s*\(", code_nostr))
        res.metrics.update({"log_calls": log_calls, "stdout_prints": sysout, "test_count": test_count})
        try_count = len(re.findall(r"\btry\s*(?:\([^)]*\)\s*)?\{", code_nostr))
        catch_count = len(re.findall(r"\bcatch\s*\(", code_nostr))
        empty = list(EMPTY_CATCH_RE.finditer(code_nostr))
        for m in empty[:50]:
            res.quality.append(QualityRec(rule_id="JAVA-EMPTY-CATCH", category="error_handling", severity="medium",
                                          message="empty catch block swallows exceptions", line=li.line(m.start()), basis="heuristic"))
        broad = len(re.findall(r"\bcatch\s*\(\s*(?:final\s+)?(?:Exception|Throwable|RuntimeException)\s+\w+\s*\)", code_nostr))
        res.metrics.update({"try_count": try_count, "catch_count": catch_count, "swallowed_exceptions": len(empty), "broad_except": broad,
                            "throw_count": len(re.findall(r"\bthrow\s+new\b", code_nostr))})
        if try_count:
            comps.add(ComponentRec(kind="error_handling", name="exception handling", line=None, confidence="medium",
                                   metadata={"try_count": try_count, "catch_count": catch_count, "empty_catch": len(empty), "broad_catch": broad}))
        res.components = comps.items
        funcs = [s for s in res.symbols if s.kind in ("function", "method")]
        res.metrics["todo_count"] = count_todos(text)
        res.metrics["function_count"] = len(funcs)
        res.metrics["class_count"] = sum(1 for s in res.symbols if s.kind in ("class", "record"))
        res.metrics["complexity_method"] = "keyword_estimate"
        if funcs:
            cxs = [f.complexity or 1 for f in funcs]
            res.metrics["avg_complexity"] = round(sum(cxs) / len(cxs), 2)
            res.metrics["max_complexity"] = max(cxs)
        res.metrics["naming"] = naming_summary(f.name for f in funcs)
        return res
