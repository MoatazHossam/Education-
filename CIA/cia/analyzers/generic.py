"""Generic analyzer: never raises.

* Programming languages without a dedicated analyzer (Go, Rust, Ruby, Swift, Dart, Perl, Lua, R, Elixir,
  Scala scripts, ...): per-language regular expressions for functions, types and imports (method "pattern",
  marked partial because only declarations are recognised).
* Documentation, text, CSV, logs, PEM and other text formats: line/word metrics only (that is the whole
  analysis for these files, so they are not marked partial).
"""

from __future__ import annotations

import re
from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, ImportRec, LanguageAnalyzer, LanguageResult, SymbolRec
from cia.analyzers.common import LANGUAGE_FAMILY, LineIndex, cap_long_lines, count_todos, decisions, strip_source, url_hosts

# language -> (function regex, type regex, import regex); group 1 = name
PATTERNS: dict[str, tuple[str | None, str | None, str | None]] = {
    "Go": (r"(?m)^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\(", r"(?m)^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b",
           r'(?m)^\s*(?:import\s+)?(?:[\w.]+\s+)?"([\w./\-]+)"\s*$'),
    "Rust": (r"(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?fn\s+([A-Za-z_]\w*)", r"(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|union)\s+([A-Za-z_]\w*)",
             r"(?m)^\s*(?:pub\s+)?use\s+([\w:]+)"),
    "Ruby": (r"(?m)^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)", r"(?m)^\s*(?:class|module)\s+([A-Z][\w:]*)", r"""(?m)^\s*require(?:_relative)?\s+['"]([^'"]+)['"]"""),
    "Swift": (r"(?m)^\s*(?:@\w+\s+)*(?:(?:public|private|internal|open|fileprivate|static|class|override|mutating|final)\s+)*func\s+([A-Za-z_]\w*)",
              r"(?m)^\s*(?:(?:public|private|internal|open|final)\s+)*(?:class|struct|enum|protocol|extension|actor)\s+([A-Za-z_]\w*)", r"(?m)^\s*import\s+(\w+)"),
    "Dart": (r"(?m)^\s*(?:static\s+)?(?:Future<[^>]*>|[\w<>?]+)\s+([a-z_]\w*)\s*\([^)]*\)\s*(?:async\s*)?\{", r"(?m)^\s*(?:abstract\s+)?(?:class|mixin|enum|extension)\s+([A-Za-z_]\w*)",
             r"""(?m)^\s*import\s+['"]([^'"]+)['"]"""),
    "Kotlin": (r"(?m)^\s*(?:(?:private|public|internal|protected|override|suspend|inline|open)\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)",
               r"(?m)^\s*(?:(?:data|sealed|abstract|open|enum|inner|private|internal)\s+)*(?:class|interface|object)\s+([A-Za-z_]\w*)", r"(?m)^\s*import\s+([\w.]+)"),
    "Scala": (r"(?m)^\s*(?:(?:private|protected|override|final|implicit)\s+)*def\s+([A-Za-z_]\w*)", r"(?m)^\s*(?:(?:case|abstract|sealed|final)\s+)*(?:class|object|trait)\s+([A-Za-z_]\w*)",
              r"(?m)^\s*import\s+([\w.{}, ]+)"),
    "Perl": (r"(?m)^\s*sub\s+([A-Za-z_]\w*)", r"(?m)^\s*package\s+([\w:]+)", r"(?m)^\s*(?:use|require)\s+([\w:]+)"),
    "Lua": (r"(?m)^\s*(?:local\s+)?function\s+([\w.:]+)", None, r"""require\s*\(?\s*['"]([^'"]+)['"]"""),
    "R": (r"(?m)^\s*([A-Za-z_.][\w.]*)\s*(?:<-|=)\s*function\s*\(", r"(?m)setClass\s*\(\s*['\"](\w+)", r"(?m)^\s*(?:library|require)\s*\(\s*['\"]?([\w.]+)"),
    "Elixir": (r"(?m)^\s*defp?\s+([a-z_]\w*[?!]?)", r"(?m)^\s*defmodule\s+([\w.]+)", r"(?m)^\s*(?:alias|import|use|require)\s+([\w.]+)"),
    "Erlang": (r"(?m)^([a-z]\w*)\s*\([^)]*\)\s*(?:when\s+[^-]*)?->", r"(?m)^-module\(\s*(\w+)\s*\)", r"(?m)^-import\(\s*(\w+)"),
    "Haskell": (r"(?m)^([a-z_]\w*)\s*::", r"(?m)^\s*(?:data|newtype|class|type)\s+([A-Z]\w*)", r"(?m)^\s*import\s+(?:qualified\s+)?([\w.]+)"),
    "Clojure": (r"\(defn-?\s+([\w\-?!*<>]+)", r"\(def(?:record|type|protocol)\s+([\w\-]+)", r"\(:require\s+\[([\w.\-]+)"),
    "Julia": (r"(?m)^\s*function\s+([\w!.]+)", r"(?m)^\s*(?:mutable\s+)?struct\s+(\w+)", r"(?m)^\s*(?:using|import)\s+([\w.]+)"),
    "Solidity": (r"\bfunction\s+([A-Za-z_]\w*)\s*\(", r"\b(?:contract|interface|library|struct)\s+([A-Za-z_]\w*)", r"""(?m)^\s*import\s+['"]([^'"]+)['"]"""),
    "Pascal": (r"(?im)^\s*(?:procedure|function|constructor|destructor)\s+([\w.]+)", r"(?im)^\s*(\w+)\s*=\s*(?:class|record|interface)\b", r"(?im)^\s*uses\s+([\w.,\s]+);"),
    "COBOL": (r"(?im)^.{0,7}\s*([\w\-]+)\s+SECTION\.", r"(?im)PROGRAM-ID\.\s*([\w\-]+)", r"(?im)\bCOPY\s+([\w\-]+)"),
    "Fortran": (r"(?im)^\s*(?:recursive\s+|pure\s+|elemental\s+)*(?:subroutine|function)\s+(\w+)", r"(?im)^\s*module\s+(\w+)", r"(?im)^\s*use\s+(\w+)"),
    "ABAP": (r"(?im)^\s*(?:FORM|METHOD|FUNCTION)\s+([\w/]+)", r"(?im)^\s*CLASS\s+([\w/]+)\s+DEFINITION", r"(?im)^\s*INCLUDE\s+([\w/]+)"),
    "Visual Basic": (r"(?im)^\s*(?:public\s+|private\s+|friend\s+)?(?:static\s+)?(?:sub|function|property\s+(?:get|let|set))\s+(\w+)", r"(?im)^\s*(?:public\s+)?(?:class|module|type)\s+(\w+)", None),
    "Visual Basic .NET": (r"(?im)^\s*(?:(?:public|private|friend|protected|shared|overrides|overridable|async)\s+)*(?:sub|function)\s+(\w+)",
                          r"(?im)^\s*(?:(?:public|private|friend|partial|mustinherit|notinheritable)\s+)*(?:class|module|interface|structure|enum)\s+(\w+)",
                          r"(?im)^\s*imports\s+([\w.]+)"),
    "F#": (r"(?m)^\s*let\s+(?:rec\s+|inline\s+|private\s+)*([a-z_]\w*)\s+[\w(]", r"(?m)^\s*type\s+([A-Z]\w*)", r"(?m)^\s*open\s+([\w.]+)"),
    "Groovy": (r"(?m)^\s*(?:(?:public|private|protected|static|def)\s+)+([A-Za-z_]\w*)\s*\(", r"(?m)^\s*(?:class|interface|trait|enum)\s+(\w+)", r"(?m)^\s*import\s+([\w.*]+)"),
    "GraphQL": (None, r"(?m)^\s*(?:type|input|interface|enum|union|scalar)\s+(\w+)", None),
    "Protocol Buffers": (r"(?m)^\s*rpc\s+(\w+)", r"(?m)^\s*(?:message|service|enum)\s+(\w+)", r"""(?m)^\s*import\s+(?:public\s+)?["']([^"']+)["']"""),
    "Assembly": (r"(?m)^([A-Za-z_.$][\w.$]*):", None, r"(?im)^\s*%?include\s+['\"]?([\w./]+)"),
}
TEXT_LANGUAGES = {"Markdown", "reStructuredText", "AsciiDoc", "Text", "CSV", "Log", "PEM", "SVG", None, ""}


class GenericAnalyzer(LanguageAnalyzer):
    name = "generic"
    version = "1.0"
    languages: set[str] = set()
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        try:
            return self._analyze(text, task, settings)
        except Exception as exc:  # contract: the generic analyzer never raises
            return LanguageResult(method="pattern", partial=True, notes=[f"generic analyzer error: {type(exc).__name__}: {str(exc)[:200]}"],
                                  metrics={"todo_count": 0})

    def _analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        lang = task.language
        res = LanguageResult(method="pattern")
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max_len)
        lines = src.splitlines()
        res.metrics["todo_count"] = count_todos(src)
        res.metrics["max_line_length"] = max((len(ln) for ln in text.splitlines()), default=0)
        if lang in TEXT_LANGUAGES or lang not in PATTERNS:
            res.metrics["words"] = len(re.findall(r"\w+", src))
            if lang in ("Markdown", "reStructuredText", "AsciiDoc"):
                res.metrics["headings"] = sum(1 for ln in lines if re.match(r"\s*(#{1,6}\s|=+\s*$|-{3,}\s*$)", ln))
                res.metrics["code_blocks"] = src.count("```") // 2
                res.metrics["links"] = len(re.findall(r"\]\((https?://[^)]+)\)", src))
            elif lang == "CSV":
                first = lines[0] if lines else ""
                delim = max((",", ";", "\t", "|"), key=first.count) if first else ","
                res.metrics.update({"rows": len(lines), "columns_guess": first.count(delim) + 1 if first else 0, "delimiter": delim})
            elif lang == "Log":
                res.metrics["error_lines"] = sum(1 for ln in lines if re.search(r"\b(ERROR|FATAL|Exception|Traceback)\b", ln))
            elif lang == "PEM":
                res.metrics["pem_blocks"] = len(re.findall(r"-----BEGIN [A-Z0-9 ]+-----", src))
            if lang not in TEXT_LANGUAGES and lang not in PATTERNS:
                res.notes.append(f"no structural patterns for {lang}; metrics only")
                res.partial = True
            return res
        family = LANGUAGE_FAMILY.get(lang, "c")
        code_str, code_nostr = strip_source(src, family)
        li = LineIndex(src)
        fn_re, type_re, imp_re = PATTERNS[lang]
        flags = 0
        if fn_re:
            for m in re.finditer(fn_re, code_nostr, flags):
                res.symbols.append(SymbolRec(kind="function", name=m.group(1), line_start=li.line(m.start(1)), qualified_name=m.group(1),
                                             metadata={"extraction": "pattern"}))
        if type_re:
            for m in re.finditer(type_re, code_nostr, flags):
                res.symbols.append(SymbolRec(kind="class", name=m.group(1), line_start=li.line(m.start(1)), qualified_name=m.group(1),
                                             metadata={"extraction": "pattern"}))
        if imp_re:
            for m in re.finditer(imp_re, code_str, flags):
                mod = m.group(1).strip()
                if mod:
                    res.imports.append(ImportRec(module=mod[:300], line=li.line(m.start(1)), kind="import", is_relative=mod.startswith(".")))
        if lang == "Go":
            for m in re.finditer(r"(?m)^func\s+main\s*\(", code_nostr):
                res.components.append(ComponentRec(kind="entry_point", name="main()", line=li.line(m.start()), confidence="high"))
            for m in re.finditer(r"""\b(?:http\.)?(?:HandleFunc|Handle)\s*\(\s*"([^"]+)"|\.(GET|POST|PUT|DELETE|PATCH)\s*\(\s*"([^"]+)\"""", code_str):
                path = m.group(1) or m.group(3)
                meth = m.group(2) or "ANY"
                res.components.append(ComponentRec(kind="endpoint", name=f"{meth} {path}", line=li.line(m.start()), confidence="medium",
                                                   metadata={"method": meth, "path": path, "framework": "Go net/http/gin/echo"}))
        if lang == "Rust":
            for m in re.finditer(r"(?m)^\s*(?:pub\s+)?(?:async\s+)?fn\s+main\s*\(", code_nostr):
                res.components.append(ComponentRec(kind="entry_point", name="main()", line=li.line(m.start()), confidence="high"))
        if lang == "Ruby":
            for m in re.finditer(r"""(?m)^\s*(get|post|put|patch|delete)\s+['"](/[^'"]*)['"]""", code_str):
                res.components.append(ComponentRec(kind="endpoint", name=f"{m.group(1).upper()} {m.group(2)}", line=li.line(m.start()), confidence="medium",
                                                   metadata={"method": m.group(1).upper(), "path": m.group(2), "framework": "Rails/Sinatra"}))
            for m in re.finditer(r"(?m)^\s*class\s+(\w+)\s*<\s*(?:ApplicationRecord|ActiveRecord::Base)", code_nostr):
                res.components.append(ComponentRec(kind="db_table", name=m.group(1), line=li.line(m.start()), confidence="medium",
                                                   metadata={"orm": "ActiveRecord", "model": m.group(1)}))
        for host, off in url_hosts(code_str)[:100]:
            res.components.append(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="URL literal",
                                               metadata={"evidence": "url_literal"}))
        fam = {"Ruby": "ruby", "Elixir": "ruby", "Go": "go", "Perl": "ruby"}.get(lang, "c")
        res.metrics["decision_points"] = decisions(code_nostr, fam)
        res.metrics["function_count"] = sum(1 for s in res.symbols if s.kind == "function")
        res.metrics["complexity_method"] = "not measured per function (declarations only)"
        res.partial = True
        res.notes.append(f"{lang}: declarations recognised by patterns only (no dedicated analyzer)")
        return res
