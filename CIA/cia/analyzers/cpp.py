"""C / C++ / header / Objective-C analyzer (pattern-based; the preprocessor is not run)."""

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

INCLUDE_RE = re.compile(r"""(?m)^\s*#\s*(include|import)\s*([<"])([^>"\n]+)[>"]""")
DEFINE_RE = re.compile(r"(?m)^\s*#\s*define\s+(\w+)")
OBJC_RE = re.compile(r"(?m)^\s*@(interface|implementation|protocol)\s+(\w+)")
OBJC_METHOD_RE = re.compile(r"(?m)^\s*[-+]\s*\([^)]*\)\s*(\w+)")
UNSAFE_FUNCS = ("gets", "strcpy", "strcat", "sprintf", "vsprintf", "scanf", "strtok")
LIB_HINTS = {"curl/curl.h": ("integration", "HTTP (libcurl)"), "sqlite3.h": ("db_access", "SQLite"), "mysql.h": ("db_access", "MySQL C API"),
             "libpq-fe.h": ("db_access", "PostgreSQL libpq"), "sql.h": ("db_access", "ODBC"), "sqlext.h": ("db_access", "ODBC"),
             "boost/asio.hpp": ("integration", "Boost.Asio networking"), "grpcpp/grpcpp.h": ("integration", "gRPC"),
             "openssl/ssl.h": ("auth", "OpenSSL TLS"), "hiredis/hiredis.h": ("cache", "Redis (hiredis)"), "zmq.h": ("queue", "ZeroMQ"),
             "librdkafka/rdkafka.h": ("queue", "Kafka"), "winsock2.h": ("integration", "Winsock networking"), "sys/socket.h": ("integration", "BSD sockets"),
             "gtest/gtest.h": ("test", "GoogleTest"), "catch2/catch.hpp": ("test", "Catch2"), "boost/test/unit_test.hpp": ("test", "Boost.Test"),
             "spdlog/spdlog.h": ("logging", "spdlog"), "glog/logging.h": ("logging", "glog")}


class CppAnalyzer(LanguageAnalyzer):
    name = "c-family-pattern"
    version = "1.0"
    languages = {"C", "C++", "C/C++ Header", "Objective-C"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max_len)
        code_str, code_nostr = strip_source(src, "c")
        # Preprocessor lines can contain unbalanced braces (#if branches); blank them for structure.
        code_struct = re.sub(r"(?m)^[ \t]*#[^\n]*", lambda m: " " * len(m.group(0)), code_nostr)
        li = LineIndex(src)
        comps = ComponentCollector()
        for m in INCLUDE_RE.finditer(code_str):
            mod = m.group(3)
            line = li.line(m.start(3))
            res.imports.append(ImportRec(module=mod, line=line, kind=m.group(1), is_relative=m.group(2) == '"'))
            hint = LIB_HINTS.get(mod)
            if hint:
                kind, label = hint
                if kind == "test":
                    res.metrics.setdefault("test_frameworks", []).append(label)
                else:
                    comps.add(ComponentRec(kind=kind, name=label, line=line, detail=f"#include {mod}", confidence="medium",
                                           metadata={"framework": label} if kind == "logging" else {"evidence": "include"}))
        res.metrics["macros_defined"] = len(DEFINE_RE.findall(code_nostr))
        blocks = parse_blocks(code_struct)
        annotate_blocks(code_struct, blocks)
        cx = function_complexities(code_struct, blocks, "c")
        nest = function_nesting(blocks)
        for i, b in enumerate(blocks):
            if b.kind == "namespace" and b.name:
                res.symbols.append(SymbolRec(kind="namespace", name=b.name, line_start=li.line(b.name_offset), line_end=li.line(b.close),
                                             qualified_name=qualified_name(blocks, i, "::")))
            elif b.kind == "type" and b.name:
                kw = b.type_kw or "class"
                kind = {"struct": "struct", "enum": "enum", "union": "struct"}.get(kw, "class")
                start = li.line(b.name_offset)
                res.symbols.append(SymbolRec(kind=kind, name=b.name, line_start=start, line_end=li.line(b.close),
                                             qualified_name=qualified_name(blocks, i, "::"), length=li.line(b.close) - start + 1))
            elif b.kind == "function" and b.name:
                owner = enclosing(blocks, i, {"type", "function"})
                if owner != -1 and blocks[owner].kind == "function":
                    continue  # lambdas / local blocks misread as functions
                is_method = owner != -1 and blocks[owner].kind == "type"
                pre = code_struct[max(0, b.name_offset - 200) : b.name_offset]
                cls = re.search(r"(\w+)\s*::\s*$", pre)
                start = li.line(b.name_offset)
                end = li.line(b.close)
                qn = qualified_name(blocks, i, "::")
                if cls and not is_method:
                    qn = f"{cls.group(1)}::{b.name}"
                res.symbols.append(SymbolRec(kind="method" if (is_method or cls) else "function", name=b.name, line_start=start, line_end=end,
                                             qualified_name=qn, parent=(blocks[owner].name if is_method else (cls.group(1) if cls else None)),
                                             complexity=cx.get(i), length=end - start + 1, nesting=nest.get(i, 0), params=count_params(b.params),
                                             metadata={"complexity_method": "keyword_estimate"}))
                if b.name in ("main", "wmain", "WinMain", "wWinMain", "DllMain"):
                    comps.add(ComponentRec(kind="entry_point", name=f"{b.name}()", line=start, confidence="high"))
                if b.name in ("TEST", "TEST_F", "TEST_P", "TEST_CASE", "BOOST_AUTO_TEST_CASE"):
                    comps.add(ComponentRec(kind="test", name=f"{b.name}({(b.params or '')[:60]})", line=start, confidence="high"))
        for m in OBJC_RE.finditer(code_nostr):
            res.symbols.append(SymbolRec(kind="class" if m.group(1) != "protocol" else "interface", name=m.group(2), line_start=li.line(m.start(2)),
                                         qualified_name=m.group(2), metadata={"objc": m.group(1)}))
        if task.language == "Objective-C":
            for m in OBJC_METHOD_RE.finditer(code_nostr):
                res.symbols.append(SymbolRec(kind="method", name=m.group(1), line_start=li.line(m.start(1)), qualified_name=m.group(1),
                                             metadata={"objc": True}))
        unsafe: dict[str, int] = {}
        for m in re.finditer(r"\b(" + "|".join(UNSAFE_FUNCS) + r")\s*\(", code_nostr):
            unsafe[m.group(1)] = unsafe.get(m.group(1), 0) + 1
        res.metrics["unsafe_c_functions"] = unsafe
        for host, off in url_hosts(code_str)[:100]:
            comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="URL literal",
                                   metadata={"evidence": "url_literal"}))
        try_count = len(re.findall(r"\btry\s*\{", code_nostr))
        empty = list(re.finditer(r"\bcatch\s*\([^)]*\)\s*\{\s*\}", code_nostr))
        for m in empty[:50]:
            res.quality.append(QualityRec(rule_id="CPP-EMPTY-CATCH", category="error_handling", severity="medium",
                                          message="empty catch block swallows exceptions", line=li.line(m.start()), basis="heuristic"))
        res.metrics.update({"try_count": try_count, "swallowed_exceptions": len(empty)})
        res.components = comps.items
        funcs = [s for s in res.symbols if s.kind in ("function", "method") and s.complexity is not None]
        res.metrics["todo_count"] = count_todos(text)
        res.metrics["function_count"] = len(funcs)
        res.metrics["class_count"] = sum(1 for s in res.symbols if s.kind in ("class", "struct"))
        res.metrics["complexity_method"] = "keyword_estimate"
        if funcs:
            cxs = [f.complexity or 1 for f in funcs]
            res.metrics["avg_complexity"] = round(sum(cxs) / len(cxs), 2)
            res.metrics["max_complexity"] = max(cxs)
        res.metrics["naming"] = naming_summary(f.name for f in funcs)
        return res
