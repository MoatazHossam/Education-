"""PHP analyzer (pattern-based; inline HTML outside ``<?php ... ?>`` is ignored for structure)."""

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

NS_RE = re.compile(r"(?m)^\s*namespace\s+([\w\\]+)\s*;")
USE_RE = re.compile(r"(?m)^\s*use\s+(function\s+|const\s+)?([\w\\]+)(?:\s+as\s+(\w+))?\s*;")
INCLUDE_RE = re.compile(r"""\b(require_once|require|include_once|include)\b\s*\(?\s*(?:__DIR__\s*\.\s*)?(['"])([^'"\n]+)\2""")
LARAVEL_ROUTE_RE = re.compile(r"""\bRoute::(get|post|put|patch|delete|options|any|match|resource|apiResource|view|redirect)\s*\(\s*(?:\[[^\]]*\]\s*,\s*)?(['"])([^'"\n]*)\2""")
SLIM_ROUTE_RE = re.compile(r"""\$(?:app|group|router|r)\s*->\s*(get|post|put|patch|delete|options|any|map)\s*\(\s*(?:\[[^\]]*\]\s*,\s*)?(['"])(/[^'"\n]*)\2""")
SYMFONY_ATTR_RE = re.compile(r"""#\[Route\(\s*(['"])([^'"]*)\1(?:[^\]]*?methods\s*:\s*\[([^\]]*)\])?""")
SYMFONY_ANNOT_RE = re.compile(r"""@Route\(\s*(['"])([^'"]*)\1(?:[^)]*?methods\s*=\s*\{([^}]*)\})?""")
ENV_RE = re.compile(r"""\b(?:getenv|env)\s*\(\s*(['"])([^'"\n]+)\1|\$_(?:ENV|SERVER)\s*\[\s*(['"])([^'"\n]+)\3\s*\]""")
CONFIG_RE = re.compile(r"""\bconfig\s*\(\s*(['"])([\w.\-]+)\1""")
SUPERGLOBAL_RE = re.compile(r"\$_(GET|POST|REQUEST|COOKIE|FILES|SERVER|SESSION|ENV)\b")
SQL_LIT_RE = re.compile(r"""(['"])\s*(SELECT\s+[\s\S]{1,200}?\s+FROM|INSERT\s+INTO|UPDATE\s+`?\w+`?\s+SET|DELETE\s+FROM)""", re.I)
EMPTY_CATCH_RE = re.compile(r"\bcatch\s*\([^)]*\)\s*\{\s*\}")
DB_USES = {"PDO": "PDO", "Illuminate\\Database": "Laravel DB/Eloquent", "Illuminate\\Support\\Facades\\DB": "Laravel DB",
           "Doctrine\\ORM": "Doctrine ORM", "Doctrine\\DBAL": "Doctrine DBAL", "MongoDB": "MongoDB", "Predis": "Redis (Predis)"}
INTEG_USES = {"GuzzleHttp": "HTTP (Guzzle)", "Symfony\\Contracts\\HttpClient": "HTTP (Symfony client)", "Symfony\\Component\\HttpClient": "HTTP (Symfony client)",
              "Aws": "AWS SDK", "Stripe": "Stripe", "Twilio": "Twilio", "PHPMailer": "SMTP (PHPMailer)", "Swift_": "SMTP (SwiftMailer)",
              "Illuminate\\Support\\Facades\\Http": "HTTP (Laravel client)", "Illuminate\\Support\\Facades\\Mail": "Mail (Laravel)", "SoapClient": "SOAP"}
AUTH_USES = {"Firebase\\JWT": "JWT (firebase/php-jwt)", "Tymon\\JWTAuth": "JWT (tymon)", "Illuminate\\Support\\Facades\\Auth": "Laravel Auth",
             "Laravel\\Sanctum": "Laravel Sanctum", "Laravel\\Passport": "Laravel Passport", "Symfony\\Component\\Security": "Symfony Security",
             "League\\OAuth2": "OAuth2 (league)"}
QUEUE_USES = {"Illuminate\\Contracts\\Queue": "Laravel queue", "Illuminate\\Bus\\Queueable": "Laravel queue", "PhpAmqpLib": "RabbitMQ",
              "Symfony\\Component\\Messenger": "Symfony Messenger", "Enqueue": "Enqueue"}
CACHE_USES = {"Illuminate\\Support\\Facades\\Cache": "Laravel Cache", "Symfony\\Component\\Cache": "Symfony Cache", "Predis": "Redis (Predis)"}
LOG_USES = {"Monolog": "Monolog", "Psr\\Log": "PSR-3 logger", "Illuminate\\Support\\Facades\\Log": "Laravel Log"}
TEST_USES = {"PHPUnit": "PHPUnit", "Tests\\TestCase": "Laravel tests", "Codeception": "Codeception", "Pest": "Pest"}


def _php_only(text: str) -> str:
    """Blank inline HTML outside <?php ... ?> / <?= ... ?> blocks (keeps line numbers)."""
    if "<?" not in text:
        return text
    out = []
    pos = 0
    for m in re.finditer(r"<\?(?:php\b|=)?(.*?)(?:\?>|\Z)", text, re.S):
        out.append(re.sub(r"[^\n]", " ", text[pos : m.start(1)]))
        out.append(m.group(1))
        pos = m.end(1)
    out.append(re.sub(r"[^\n]", " ", text[pos:]))
    return "".join(out)


def _match(ns: str, table: dict[str, str]) -> str | None:
    for k, v in table.items():
        if ns == k or ns.startswith(k + "\\") or ns.startswith(k):
            return v
    return None


class PhpAnalyzer(LanguageAnalyzer):
    name = "php-pattern"
    version = "1.0"
    languages = {"PHP"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(_php_only(text), max_len)
        code_str, code_nostr = strip_source(src, "php")
        li = LineIndex(src)
        comps = ComponentCollector()
        nsm = NS_RE.search(code_nostr)
        namespace = nsm.group(1) if nsm else None
        if namespace:
            res.symbols.append(SymbolRec(kind="namespace", name=namespace, line_start=li.line(nsm.start(1)), qualified_name=namespace))
        uses = []
        for m in USE_RE.finditer(code_nostr):
            mod = m.group(2)
            line = li.line(m.start(2))
            uses.append(mod)
            res.imports.append(ImportRec(module=mod, line=line, kind="use", names=[m.group(3)] if m.group(3) else []))
            for table, kind in ((DB_USES, "db_access"), (INTEG_USES, "integration"), (AUTH_USES, "auth"), (QUEUE_USES, "queue"), (CACHE_USES, "cache")):
                label = _match(mod, table)
                if label:
                    comps.add(ComponentRec(kind=kind, name=label, line=line, detail=f"use {mod}", confidence="medium", metadata={"evidence": "use"}))
            lg = _match(mod, LOG_USES)
            if lg:
                comps.add(ComponentRec(kind="logging", name=lg, line=line, confidence="high", metadata={"framework": lg}))
            tf = _match(mod, TEST_USES)
            if tf:
                res.metrics.setdefault("test_frameworks", [])
                if tf not in res.metrics["test_frameworks"]:
                    res.metrics["test_frameworks"].append(tf)
        for m in INCLUDE_RE.finditer(code_str):
            res.imports.append(ImportRec(module=m.group(3), line=li.line(m.start()), kind=m.group(1), is_relative=not m.group(3).startswith("/")))
        blocks = parse_blocks(code_nostr)
        annotate_blocks(code_nostr, blocks)
        cx = function_complexities(code_nostr, blocks, "php")
        nest = function_nesting(blocks)
        test_count = 0
        for i, b in enumerate(blocks):
            if b.kind == "type" and b.name:
                kw = b.type_kw or "class"
                kind = {"interface": "interface", "trait": "trait", "enum": "enum"}.get(kw, "class")
                start = li.line(b.name_offset)
                qn = qualified_name(blocks, i)
                hdr = code_nostr[b.header_start : b.open]
                ext = re.search(r"\bextends\s+([\w\\]+)", hdr)
                res.symbols.append(SymbolRec(kind=kind, name=b.name, line_start=start, line_end=li.line(b.close),
                                             qualified_name=f"{namespace}\\{qn}" if namespace else qn, length=li.line(b.close) - start + 1,
                                             metadata={"extends": ext.group(1) if ext else None}))
                if ext and ext.group(1).split("\\")[-1] in ("Model", "Eloquent"):
                    comps.add(ComponentRec(kind="db_table", name=b.name, line=start, confidence="medium", detail="Eloquent model",
                                           metadata={"orm": "Eloquent", "model": b.name}))
                if ext and ext.group(1).split("\\")[-1] in ("TestCase", "WebTestCase", "KernelTestCase"):
                    comps.add(ComponentRec(kind="test", name=b.name, line=start, confidence="high", detail="PHPUnit test case"))
                if re.search(r"\bimplements\s+[^{]*ShouldQueue", hdr):
                    comps.add(ComponentRec(kind="background_job", name=b.name, line=start, confidence="high", detail="Laravel queued job"))
                if b.name.endswith("Controller"):
                    comps.add(ComponentRec(kind="endpoint", name=f"CONTROLLER {b.name}", line=start, confidence="medium", detail="controller class",
                                           metadata={"method": "CONTROLLER", "framework": "PHP MVC"}))
            elif b.kind == "function" and b.name:
                owner = enclosing(blocks, i, {"type", "function"})
                is_method = owner != -1 and blocks[owner].kind == "type"
                start = li.line(b.name_offset)
                end = li.line(b.close)
                qn = qualified_name(blocks, i, sep="::" if is_method else ".")
                res.symbols.append(SymbolRec(kind="method" if is_method else "function", name=b.name, line_start=start, line_end=end,
                                             qualified_name=qn, parent=blocks[owner].name if owner != -1 else None, complexity=cx.get(i),
                                             length=end - start + 1, nesting=nest.get(i, 0), params=count_params(b.params),
                                             metadata={"complexity_method": "keyword_estimate"}))
                if b.name.startswith("test") and is_method:
                    test_count += 1
                hdr_str = code_str[max(b.header_start, b.open - 1500) : b.open]
                for rx in (SYMFONY_ATTR_RE, SYMFONY_ANNOT_RE):
                    for m in rx.finditer(hdr_str):
                        meths = re.findall(r"['\"](\w+)['\"]", m.group(3) or "") or ["ANY"]
                        for meth in meths:
                            comps.add(ComponentRec(kind="endpoint", name=f"{meth.upper()} {m.group(2)}", line=start, confidence="high",
                                                   detail=f"Symfony route -> {b.name}", metadata={"method": meth.upper(), "path": m.group(2),
                                                                                                 "framework": "Symfony", "handler": qn}))
        for m in LARAVEL_ROUTE_RE.finditer(code_str):
            verb = m.group(1)
            meth = {"any": "ANY", "match": "MULTI", "resource": "RESOURCE", "apiResource": "RESOURCE", "view": "GET", "redirect": "REDIRECT"}.get(verb, verb.upper())
            path = "/" + m.group(3).lstrip("/")
            comps.add(ComponentRec(kind="endpoint", name=f"{meth} {path}", line=li.line(m.start()), confidence="high", detail=f"Route::{verb}",
                                   metadata={"method": meth, "path": path, "framework": "Laravel"}))
        for m in SLIM_ROUTE_RE.finditer(code_str):
            comps.add(ComponentRec(kind="endpoint", name=f"{m.group(1).upper()} {m.group(3)}", line=li.line(m.start()), confidence="medium",
                                   detail="Slim-style route", metadata={"method": m.group(1).upper(), "path": m.group(3), "framework": "Slim"}))
        for m in ENV_RE.finditer(code_str):
            name = m.group(2) or m.group(4)
            comps.add(ComponentRec(kind="config_ref", name=name, line=li.line(m.start()), confidence="high", detail=m.group(0).split("(")[0].split("[")[0]))
        for m in CONFIG_RE.finditer(code_str):
            comps.add(ComponentRec(kind="config_ref", name=m.group(2), line=li.line(m.start()), confidence="medium", detail="config()"))
        for m in SQL_LIT_RE.finditer(code_str):
            op = m.group(2).split()[0].upper()
            comps.add(ComponentRec(kind="db_access", name="raw SQL", line=li.line(m.start()), confidence="medium", detail=op, metadata={"operation": op}))
        for m in re.finditer(r"\bnew\s+(PDO|mysqli)\b|\bmysqli?_connect\s*\(|\bmysql_query\s*\(|\bDB::(table|select|insert|update|delete|statement|raw)\b", code_nostr):
            name = m.group(1) or ("Laravel DB" if "DB::" in m.group(0) else m.group(0).split("(")[0].strip())
            comps.add(ComponentRec(kind="db_access", name=name, line=li.line(m.start()), confidence="high", detail=m.group(0)[:60]))
            if "mysql_query" in m.group(0):
                res.quality.append(QualityRec(rule_id="PHP-DEPRECATED-MYSQL", category="maintainability", severity="high",
                                              message="mysql_* functions were removed in PHP 7", line=li.line(m.start()), basis="measured"))
        for m in re.finditer(r"\bcurl_init\s*\(\s*(['\"])([^'\"\n]+)\1|\bfile_get_contents\s*\(\s*(['\"])(https?://[^'\"\n]+)\3", code_str):
            url = m.group(2) or m.group(4)
            hosts = url_hosts(url or "")
            comps.add(ComponentRec(kind="integration", name=hosts[0][0] if hosts else "HTTP (curl)", line=li.line(m.start()), confidence="high" if hosts else "medium",
                                   detail=m.group(0).split("(")[0], metadata={"protocol": "HTTP"}))
        for host, off in url_hosts(code_str)[:200]:
            comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="URL literal",
                                   metadata={"evidence": "url_literal", "protocol": "HTTP"}))
        sg: dict[str, int] = {}
        for m in SUPERGLOBAL_RE.finditer(code_nostr):
            sg[m.group(1)] = sg.get(m.group(1), 0) + 1
        res.metrics["superglobals"] = sg
        res.metrics["test_count"] = test_count
        try_count = len(re.findall(r"\btry\s*\{", code_nostr))
        catch_count = len(re.findall(r"\bcatch\s*\(", code_nostr))
        empty = list(EMPTY_CATCH_RE.finditer(code_nostr))
        for m in empty[:50]:
            res.quality.append(QualityRec(rule_id="PHP-EMPTY-CATCH", category="error_handling", severity="medium",
                                          message="empty catch block swallows exceptions", line=li.line(m.start()), basis="heuristic"))
        suppress = len(re.findall(r"(?<![\w$])@\s*[\$a-zA-Z_]", code_nostr))
        res.metrics.update({"try_count": try_count, "catch_count": catch_count, "swallowed_exceptions": len(empty), "error_suppression_ops": suppress,
                            "log_calls": len(re.findall(r"\b(?:Log::|->)(?:info|error|warning|debug|critical|notice)\s*\(", code_nostr)),
                            "echo_count": len(re.findall(r"\b(?:echo|print)\b", code_nostr))})
        if try_count:
            comps.add(ComponentRec(kind="error_handling", name="exception handling", line=None, confidence="medium",
                                   metadata={"try_count": try_count, "catch_count": catch_count, "empty_catch": len(empty)}))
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
