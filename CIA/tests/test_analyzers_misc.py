"""C/C++, markup, shell, generic analyzers, shared helpers and the analyzer registry."""

from __future__ import annotations

import random
import time

import pytest

from cia.analyzers.base import FileTask
from cia.analyzers.common import (
    LineIndex,
    annotate_blocks,
    count_params,
    naming_style,
    parse_blocks,
    strip_source,
    url_hosts,
)
from cia.analyzers.cpp import CppAnalyzer
from cia.analyzers.generic import GenericAnalyzer
from cia.analyzers.markup import MarkupAnalyzer
from cia.analyzers.registry import ANALYZER_MODULES, get_analyzer
from cia.analyzers.shell import ShellAnalyzer
from cia.core.config import CIASettings

S = CIASettings()


def task(rel: str, lang: str | None, src: str) -> FileTask:
    return FileTask(1, "/unused", rel, rel.rsplit("/", 1)[-1], lang, "source", len(src), "0" * 64, "utf-8", None)


def test_strip_source_preserves_offsets_and_lines():
    src = 'int a = 1; // comment {\n/* block\n { */ char *s = "x { y"; char c = \'}\';\n'
    keep, nostr = strip_source(src, "c")
    assert len(keep) == len(src) == len(nostr) and keep.count("\n") == src.count("\n")
    assert "{" not in nostr.replace("{", "", 0) or nostr.count("{") == 0
    assert '"x { y"' in keep and "comment" not in keep


def test_block_parser_classifies_headers():
    src = "class A {\n  void m(int x, String y) {\n    if (x > 0) { }\n  }\n}\n"
    _, nostr = strip_source(src, "java")
    blocks = parse_blocks(nostr)
    annotate_blocks(nostr, blocks)
    kinds = [(b.kind, b.name) for b in blocks]
    assert kinds == [("type", "A"), ("function", "m"), ("control", "if")]
    assert count_params(blocks[1].params) == 2
    assert LineIndex(src).line(blocks[1].name_offset) == 2


def test_block_parser_treats_object_return_type_as_a_function():
    # `object` is a type REFERENCE in C#/Java/JS, not a type-declaration keyword: a method returning
    # `object` must parse as a function (so its body is scanned), not as a type.
    src = "public class C {\n  public object Load(byte[] data) {\n    return null;\n  }\n}\n"
    _, nostr = strip_source(src, "cs")
    blocks = parse_blocks(nostr)
    annotate_blocks(nostr, blocks)
    assert [(b.kind, b.name) for b in blocks] == [("type", "C"), ("function", "Load")]


def test_url_hosts_and_naming():
    hosts = [h for h, _ in url_hosts("see https://www.w3.org/x and https://pay.partner.example.net:8443/api")]
    assert hosts == ["pay.partner.example.net"]
    assert naming_style("load_orders") == "snake_case" and naming_style("loadOrders") == "camelCase"
    assert naming_style("LoadOrders") == "PascalCase" and naming_style("MAX_SIZE") == "UPPER_CASE"


def test_cpp():
    src = '#include <stdio.h>\n#include "curl/curl.h"\nnamespace app {\nclass Svc {\n public:\n  int run(int a) { if (a) { return 1; } return 0; }\n};\n}\nint Svc::helper(int x) { return x; }\nint main(int argc, char** argv) {\n  char b[8]; strcpy(b, argv[1]);\n  return 0;\n}\n'
    r = CppAnalyzer().analyze(src, task("src/main.cpp", "C++", src), S)
    names = {(s.kind, s.qualified_name) for s in r.symbols}
    assert ("class", "app::Svc") in names and ("method", "app::Svc::run") in names and ("method", "Svc::helper") in names
    assert any(c.kind == "entry_point" and c.name == "main()" for c in r.components)
    assert r.metrics["unsafe_c_functions"] == {"strcpy": 1}
    assert {i.module for i in r.imports} == {"stdio.h", "curl/curl.h"}


def test_markup_html_and_css():
    html = '<html><head><title>Shop</title><script src="https://cdn.example-cdn.net/lib.js"></script></head>\n<body><form action="/login" method="post"><input name="u"></form><button onclick="go()">x</button></body></html>'
    r = MarkupAnalyzer().analyze(html, task("web/index.html", "HTML", html), S)
    assert any(c.kind == "ui_view" and c.name.startswith("form POST /login") for c in r.components)
    assert any(c.kind == "integration" and c.name == "cdn.example-cdn.net" and c.metadata["subresource_integrity"] is False for c in r.components)
    assert r.metrics["forms"] == 1 and r.metrics["inline_event_handlers"] == 1
    css = "@import 'base.css';\n/* c { */ .a, .b { color: red !important }\n@media (max-width: 1px) { .c { x: y } }\n"
    r = MarkupAnalyzer().analyze(css, task("web/site.css", "CSS", css), S)
    assert r.metrics["important_count"] == 1 and r.metrics["media_queries"] == 1 and r.imports[0].module == "base.css"


def test_shell_powershell_batch():
    sh = "#!/bin/bash\nset -e\ndeploy() {\n  curl -s https://deploy.example-ops.net/hook\n  kubectl apply -f k8s/\n}\n# curl commented out\n"
    r = ShellAnalyzer().analyze(sh, task("scripts/deploy.sh", "Shell", sh), S)
    assert [s.name for s in r.symbols] == ["deploy"]
    assert r.metrics["commands_of_interest"] == {"curl": 1, "kubectl": 1} and r.metrics["set_e"] is True
    assert any(c.kind == "integration" and c.name == "deploy.example-ops.net" for c in r.components)
    ps = "$ErrorActionPreference = 'Stop'\nfunction Get-Data {\n  Invoke-RestMethod -Uri 'https://api.example-ops.net/x'\n}\n<# Invoke-WebRequest hidden #>\n"
    r = ShellAnalyzer().analyze(ps, task("scripts/get.ps1", "PowerShell", ps), S)
    assert [s.name for s in r.symbols] == ["Get-Data"] and r.metrics["error_action_stop"] is True
    assert r.metrics["commands_of_interest"] == {"invoke-restmethod": 1}
    bat = "@echo off\nREM curl hidden\ncall setup.cmd\n:build\nsqlcmd -S . -Q \"select 1\"\ngoto :eof\n"
    r = ShellAnalyzer().analyze(bat, task("run_build.bat", "Batch", bat), S)
    assert [s.name for s in r.symbols] == ["build"] and r.metrics["commands_of_interest"] == {"sqlcmd": 1}


def test_generic_languages_and_text():
    go = 'package main\nimport (\n  "fmt"\n  "net/http"\n)\ntype Svc struct{}\nfunc (s *Svc) Run() {}\nfunc main() {\n  http.HandleFunc("/health", h)\n}\n'
    r = GenericAnalyzer().analyze(go, task("cmd/main.go", "Go", go), S)
    assert {s.name for s in r.symbols} == {"Svc", "Run", "main"} and r.partial
    assert {i.module for i in r.imports} == {"fmt", "net/http"}
    assert any(c.kind == "endpoint" and c.name == "ANY /health" for c in r.components)
    md = "# Title\n\nSome text with a [link](https://x.example.org).\n\n## Section\n"
    r = GenericAnalyzer().analyze(md, task("README.md", "Markdown", md), S)
    assert not r.partial and r.metrics["headings"] == 2 and r.metrics["links"] == 1


def test_generic_never_raises_on_garbage():
    rnd = random.Random(7)
    garbage = "".join(chr(rnd.randrange(0, 0x2FFF)) for _ in range(20000))
    for lang in (None, "Go", "Rust", "Ruby", "Text", "CSV", "Log", "PEM", "COBOL", "Unknown"):
        r = GenericAnalyzer().analyze(garbage, task("x.bin", lang, garbage), S)
        assert r is not None


@pytest.mark.parametrize("language", sorted(set(ANALYZER_MODULES) - {"X++", "D365 Metadata"}))
def test_every_registered_analyzer_survives_garbage(language):
    an, fallback = get_analyzer(language)
    assert not fallback, f"dedicated analyzer for {language} missing"
    rnd = random.Random(language)
    garbage = "".join(rnd.choice("{}()[];:'\"`/\\*#<>=-+.,\n abcXYZ019$@") for _ in range(5000))
    try:
        an.analyze(garbage, task("weird.txt", language, garbage), S)
    except Exception as exc:  # pragma: no cover - surfaced as a test failure
        pytest.fail(f"{an.name} raised {type(exc).__name__}: {exc}")


@pytest.mark.parametrize(
    "language,unit",
    [
        ("Python", "def f{n}(a, b):\n    if a and b:\n        return a\n    return b\n\n"),
        ("JavaScript", "function f{n}(a) {{ if (a) {{ return 1 }} return 0 }}\n"),
        ("C#", "class C{n} {{ public int M(int a) {{ if (a > 0 && a < 9) {{ return 1; }} return 0; }} }}\n"),
        ("Java", "class C{n} {{ public int m(int a) {{ if (a > 0) {{ return 1; }} return 0; }} }}\n"),
        ("PHP", "<?php function f{n}($a) {{ if ($a) {{ return 1; }} return 0; }} ?>\n"),
        ("C++", "int f{n}(int a) {{ if (a) {{ return 1; }} return 0; }}\n"),
        ("SQL", "CREATE TABLE t{n} (id INT PRIMARY KEY, ref INT REFERENCES t0(id));\n"),
        ("Shell", "f{n}() {{\n  curl -s http://x\n}}\n"),
    ],
)
def test_performance_large_files(language, unit):
    src = "".join(unit.format(n=i) for i in range(5000 // max(1, unit.count("\n"))))
    an, _ = get_analyzer(language)
    t0 = time.perf_counter()
    an.analyze(src, task(f"big.{language}", language, src), S)
    assert time.perf_counter() - t0 < 5.0
