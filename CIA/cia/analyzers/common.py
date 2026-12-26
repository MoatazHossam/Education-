"""Shared helpers for the pattern-based analyzers.

Everything here works on text only - nothing is executed or imported. All regular expressions are
written to run in linear time (disjoint alternatives, EOF-terminated multi-line constructs) so a
malformed or hostile file cannot trigger catastrophic backtracking.

Key idea: ``strip_source`` returns two copies of a file with exactly the same length and line
structure as the original:
  * ``code_str``   - comments blanked, string literals kept (for routes, URLs, config names),
  * ``code_nostr`` - comments AND string contents blanked (for structure: braces, keywords).
Offsets are therefore interchangeable between the original, ``code_str`` and ``code_nostr``.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from typing import Iterable

# ---------------------------------------------------------------------------------------------
# Comment / string stripping
# ---------------------------------------------------------------------------------------------

_DQ = r'"(?:\\.|[^"\\\n])*"'
_SQ = r"'(?:\\.|[^'\\\n])*'"
_SQ_CHAR = r"'(?:\\.|[^'\\\n]){1,2}'"  # Rust/Swift-safe char literal ('a lifetimes are left alone)
_BLOCK = r"/\*.*?(?:\*/|\Z)"
_LINE = r"//[^\n]*"
_TEMPLATE = r"`(?:\\.|[^`\\])*(?:`|\Z)"
_JS_REGEX = r"(?:(?<=[(,=:\[!&|?{};])|(?<=\breturn))\s*/(?![*/\s])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*"

_FAMILIES: dict[str, re.Pattern[str]] = {
    "c": re.compile(rf"(?P<c>{_LINE}|{_BLOCK})|(?P<s>{_DQ}|{_SQ})", re.S),
    "rust": re.compile(rf"(?P<c>{_LINE}|{_BLOCK})|(?P<s>{_DQ}|{_SQ_CHAR})", re.S),
    "js": re.compile(rf"(?P<c>{_LINE}|{_BLOCK})|(?P<s>{_DQ}|{_SQ}|{_TEMPLATE}|{_JS_REGEX})", re.S),
    "cs": re.compile(
        rf'(?P<c>{_LINE}|{_BLOCK})|(?P<s>"""[\s\S]*?(?:"""|\Z)|\$?@"(?:[^"]|"")*(?:"|\Z)|@\$"(?:[^"]|"")*(?:"|\Z)|\$?{_DQ}|{_SQ})',
        re.S,
    ),
    "java": re.compile(rf'(?P<c>{_LINE}|{_BLOCK})|(?P<s>"""[\s\S]*?(?:"""|\Z)|{_DQ}|{_SQ})', re.S),
    "php": re.compile(rf"(?P<c>{_LINE}|{_BLOCK}|#(?!\[)[^\n]*)|(?P<s>{_DQ}|{_SQ})", re.S),
    "python": re.compile(
        r"(?P<c>#[^\n]*)|(?P<s>[rRbBuUfF]{0,2}(?:'''[\s\S]*?(?:'''|\Z)|\"\"\"[\s\S]*?(?:\"\"\"|\Z)|'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"))",
        re.S,
    ),
    "hash": re.compile(rf"(?P<c>(?<![^\s;])#[^\n]*)|(?P<s>{_DQ}|{_SQ})", re.S),
    "sql": re.compile(r"(?P<c>--[^\n]*|/\*.*?(?:\*/|\Z))|(?P<s>'(?:''|[^'])*(?:'|\Z))", re.S),
    "ps": re.compile(
        r"(?P<c><#.*?(?:#>|\Z)|(?<![^\s;])#[^\n]*)|(?P<s>@\"[\s\S]*?(?:\"@|\Z)|@'[\s\S]*?(?:'@|\Z)|\"(?:`.|[^\"`\n])*\"|'(?:''|[^'\n])*')",
        re.S,
    ),
    "batch": re.compile(r"(?im)(?P<c>^[ \t@]*(?:rem\b|::)[^\n]*)|(?P<s>\"[^\"\n]*\")"),
    "xml": re.compile(r"(?P<c><!--.*?(?:-->|\Z))|(?P<s>(?!))", re.S),
    "none": re.compile(r"(?P<c>(?!))|(?P<s>(?!))"),
}

LANGUAGE_FAMILY: dict[str, str] = {
    "JavaScript": "js",
    "TypeScript": "js",
    "Vue": "js",
    "Svelte": "js",
    "C#": "cs",
    "Java": "java",
    "Kotlin": "java",
    "Scala": "java",
    "Groovy": "java",
    "Gradle": "java",
    "PHP": "php",
    "C": "c",
    "C++": "c",
    "C/C++ Header": "c",
    "Objective-C": "c",
    "Go": "c",
    "Swift": "rust",
    "Rust": "rust",
    "Dart": "c",
    "Solidity": "c",
    "Protocol Buffers": "c",
    "GraphQL": "hash",
    "Python": "python",
    "Ruby": "hash",
    "Perl": "hash",
    "R": "hash",
    "Elixir": "hash",
    "Julia": "hash",
    "Shell": "hash",
    "YAML": "hash",
    "TOML": "hash",
    "Dockerfile": "hash",
    "Makefile": "hash",
    "CMake": "hash",
    "Terraform": "c",
    "HCL": "c",
    "Bicep": "c",
    "PowerShell": "ps",
    "Batch": "batch",
    "SQL": "sql",
    "HTML": "xml",
    "XML": "xml",
    "SVG": "xml",
    "CSS": "c",
    "SCSS": "c",
    "Less": "c",
}


def _blank(s: str) -> str:
    if "\n" not in s:
        return " " * len(s)
    return "\n".join(" " * len(part) for part in s.split("\n"))


def strip_source(text: str, family: str) -> tuple[str, str]:
    """Return (code_str, code_nostr) - same length/line structure as ``text``."""
    rx = _FAMILIES.get(family, _FAMILIES["none"])

    def keep_strings(m: re.Match[str]) -> str:
        return _blank(m.group(0)) if m.group("c") is not None else m.group(0)

    def no_strings(m: re.Match[str]) -> str:
        g = m.group(0)
        if m.group("c") is not None:
            return _blank(g)
        if len(g) <= 2:
            return g
        return g[0] + _blank(g[1:-1]) + g[-1]

    return rx.sub(keep_strings, text), rx.sub(no_strings, text)


def cap_long_lines(text: str, max_len: int) -> str:
    """Truncate overly long lines (minified code) before regex-based searches. Keeps line count."""
    if max_len <= 0 or len(text) < max_len:
        return text
    parts = text.split("\n")
    changed = False
    for i, p in enumerate(parts):
        if len(p) > max_len:
            parts[i] = p[:max_len]
            changed = True
    return "\n".join(parts) if changed else text


# ---------------------------------------------------------------------------------------------
# Offsets -> line numbers
# ---------------------------------------------------------------------------------------------


class LineIndex:
    def __init__(self, text: str) -> None:
        self.starts = [0]
        idx = text.find("\n")
        while idx != -1:
            self.starts.append(idx + 1)
            idx = text.find("\n", idx + 1)

    def line(self, offset: int) -> int:
        return bisect.bisect_right(self.starts, offset)


# ---------------------------------------------------------------------------------------------
# Brace blocks
# ---------------------------------------------------------------------------------------------

CONTROL_KEYWORDS = {
    # statement keywords that are followed by a parenthesised expression; never method names
    "if", "for", "foreach", "while", "switch", "catch", "using", "lock", "fixed", "synchronized", "return", "with",
    "elseif", "elif", "until", "unless", "sizeof", "typeof", "nameof", "when", "checked", "unchecked", "await", "yield",
    "throw", "new", "assert", "super", "this", "base", "import", "require", "guard", "repeat",
}
_ACCESSOR_HEADERS = {"else", "try", "finally", "do", "get", "set", "init", "add", "remove", "static", "unsafe",
                     "checked", "unchecked", "default", "async", "loop", "defer"}
_TYPE_RE = re.compile(
    r"\b(class|interface|struct|record|enum|trait|object|protocol|extension|union)\s+(?:class\s+|struct\s+)?([A-Za-z_$][\w$]*)"
)
_NAMESPACE_RE = re.compile(r"\b(namespace|package|module)\s+([\w.\\:]+)\s*$")
_CALL_NAME_RE = re.compile(r"([A-Za-z_$~][\w$]*)\s*(?:<[^<>(){};=]*(?:<[^<>(){};=]*>[^<>(){};=]*)*>)?\s*\(")
_ARROW_NAME_RE = re.compile(
    r"(?:\b(?:const|let|var|val)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]{0,200})?=\s*|(?:^|[\s,{;])([A-Za-z_$][\w$]*)\s*[:=]\s*)"
    r"(?:async\s+)?(?:function\s*\*?\s*\([^)]*\)|\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^=]{0,200})?=>\s*$"
)
_FUNC_EXPR_NAME_RE = re.compile(r"(?:\b(?:const|let|var)\s+|^|[\s,{;])([A-Za-z_$][\w$]*)\s*[:=]\s*(?:async\s+)?function\b")


@dataclass
class Block:
    open: int
    close: int
    header_start: int
    parent: int
    depth: int
    kind: str = "block"  # namespace|type|function|lambda|control|object|block
    name: str | None = None
    type_kw: str | None = None
    params: str | None = None
    name_offset: int | None = None
    prefix: str = ""
    tail: str = ""


_LITERAL_PREV = set("(,=:[?!&|")


def _prev_nonspace(code: str, i: int) -> tuple[str, int]:
    j = i - 1
    while j >= 0 and code[j] in " \t\r\n":
        j -= 1
    return (code[j], j) if j >= 0 else ("", -1)


def parse_blocks(code: str) -> list[Block]:
    """Find every ``{...}`` block with its header (text since the previous ``;``/``{``/``}``).

    Braces that open an expression literal (object literal, destructuring pattern) do not end the
    header of the statement they belong to, so ``function App({ a, b }) {`` keeps its signature.
    """
    blocks: list[Block] = []
    stack: list[tuple[int, int, int, bool]] = []
    paren = 0
    last_term = 0
    for m in re.finditer(r"[{}();]", code):
        ch = m.group()
        i = m.start()
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = paren - 1 if paren > 0 else 0
        elif ch == ";":
            if paren == 0:
                last_term = i + 1
        elif ch == "{":
            prev, pj = _prev_nonspace(code, i)
            literal = prev in _LITERAL_PREV or (prev == "n" and code[max(0, pj - 5) : pj + 1] == "return")
            parent = stack[-1][0] if stack else -1
            blocks.append(Block(open=i, close=-1, header_start=last_term, parent=parent, depth=len(stack)))
            stack.append((len(blocks) - 1, paren, last_term, literal))
            paren = 0
            last_term = i + 1
        else:  # }
            if stack:
                idx, saved, saved_term, literal = stack.pop()
                blocks[idx].close = i
                paren = saved
                last_term = saved_term if literal else i + 1
            else:
                last_term = i + 1
    for idx, *_ in stack:
        blocks[idx].close = len(code) - 1
    return blocks


def _match_paren(s: str, open_idx: int) -> int:
    depth = 0
    for j in range(open_idx, len(s)):
        c = s[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
    return -1


def _remove_balanced(s: str) -> str:
    out = []
    depth = 0
    for c in s:
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(c)
    return "".join(out)


def _bracket_depth_at(s: str, pos: int) -> int:
    return s.count("[", 0, pos) - s.count("]", 0, pos)


def classify_header(header: str, header_offset: int) -> dict:
    """Classify the text before a ``{``. Returns dict(kind, name, params, name_offset, type_kw, prefix)."""
    h = header.rstrip()
    stripped = h.strip()
    out: dict = {"kind": "block", "name": None, "params": None, "name_offset": None, "type_kw": None, "prefix": "", "tail": ""}
    if not stripped:
        return out
    first_word = stripped.split()[0] if stripped.split() else ""
    if stripped in _ACCESSOR_HEADERS or (first_word in ("else", "try", "finally", "do") and "(" not in stripped):
        out["kind"] = "control"
        return out
    m = _NAMESPACE_RE.search(h)
    if m and "(" not in h[m.start():]:
        out.update(kind="namespace", name=m.group(2).replace("\\", "."), name_offset=header_offset + m.start(2))
        return out
    tm = None
    for tm_ in _TYPE_RE.finditer(h):
        # ignore 'class' inside generic constraints like 'where T : class'
        if _bracket_depth_at(h, tm_.start()) <= 0:
            tm = tm_
    # `object` is a type-DECLARATION keyword only in Object Pascal; in C#/Java/JS/Python it is a type REFERENCE
    # (System.Object / base class), so `object Foo(...)` is a method returning object, not a type declaration.
    if tm is not None and tm.group(1) == "object" and h[tm.end():].lstrip().startswith("("):
        tm = None
    if tm is not None:
        before = h[: tm.start()]
        # 'new class' / 'return class' expressions are not declarations
        if not re.search(r"(\bnew|\breturn|=|\()\s*$", before) or tm.group(1) in ("interface", "enum", "trait", "struct"):
            kw = tm.group(1)
            out.update(kind="type", name=tm.group(2), type_kw=kw, name_offset=header_offset + tm.start(2), prefix=before)
            return out
    if stripped.endswith("=>"):
        am = _ARROW_NAME_RE.search(h)
        out["kind"] = "lambda"
        if am:
            name = am.group(1) or am.group(2)
            grp = 1 if am.group(1) else 2
            out.update(kind="function", name=name, name_offset=header_offset + am.start(grp), params=_arrow_params(h))
        return out
    # Function / method / control statement with a parameter list.
    best = None
    for cm in _CALL_NAME_RE.finditer(h):
        name = cm.group(1)
        po = cm.end() - 1
        pc = _match_paren(h, po)
        if pc == -1:
            continue
        tail = h[pc + 1 :]
        tail_flat = _remove_balanced(tail)
        if "=" in tail_flat.replace("=>", "") or ";" in tail_flat or "{" in tail_flat or len(tail_flat) > 400:
            continue
        if "(" in tail_flat or ")" in tail_flat:
            continue
        pre = h[: cm.start()]
        pre_r = pre.rstrip()
        if pre_r.endswith(("@", ".", "->", "?.", "::")) and not pre_r.endswith("::") or pre_r.endswith(("@", "#")):
            continue
        if _bracket_depth_at(h, cm.start()) > 0:
            continue  # inside a C# attribute [..]
        best = (cm, name, po, pc, tail, pre)
        break  # first acceptable "name(...)" is the signature (later ones are base()/this() calls etc.)
    if best is None:
        if re.search(r"(=|\(|,|:|\breturn|\[|\?|\|\||&&)\s*$", stripped) or stripped in ("=", "("):
            out["kind"] = "object"
        return out
    cm, name, po, pc, tail, pre = best
    if name in CONTROL_KEYWORDS:
        out.update(kind="control", name=name)
        return out
    if name == "function":
        fm = _FUNC_EXPR_NAME_RE.search(pre)
        if fm:
            out.update(kind="function", name=fm.group(1), params=h[po + 1 : pc], name_offset=header_offset + fm.start(1), prefix=pre)
        else:
            out["kind"] = "lambda"
        return out
    pre_stripped = pre.rstrip()
    if re.search(r"(\bnew|\breturn|\bthrow|\bawait|=)\s*$", pre_stripped):
        out["kind"] = "object"
        return out
    out.update(kind="function", name=name, params=h[po + 1 : pc], name_offset=header_offset + cm.start(1), prefix=pre, tail=tail)
    return out


def _arrow_params(h: str) -> str:
    m = re.search(r"\(([^()]*)\)\s*(?::[^=]*)?=>\s*$", h)
    if m:
        return m.group(1)
    m = re.search(r"([A-Za-z_$][\w$]*)\s*=>\s*$", h)
    return m.group(1) if m else ""


def annotate_blocks(code_nostr: str, blocks: list[Block]) -> None:
    for b in blocks:
        hs = max(b.header_start, b.open - 2000)
        info = classify_header(code_nostr[hs : b.open], hs)
        b.kind = info["kind"]
        b.name = info["name"]
        b.params = info["params"]
        b.name_offset = info["name_offset"]
        b.type_kw = info["type_kw"]
        b.prefix = info["prefix"]
        b.tail = info.get("tail", "")


def count_params(params: str | None) -> int:
    if params is None:
        return 0
    p = params.strip()
    if not p or p == "void":
        return 0
    depth = 0
    n = 1
    for c in p:
        if c in "<([{":
            depth += 1
        elif c in ">)]}":
            depth = max(0, depth - 1)
        elif c == "," and depth == 0:
            n += 1
    if p.rstrip().endswith(","):
        n -= 1
    return n


def enclosing(blocks: list[Block], idx: int, kinds: set[str]) -> int:
    p = blocks[idx].parent
    while p != -1:
        if blocks[p].kind in kinds:
            return p
        p = blocks[p].parent
    return -1


def qualified_name(blocks: list[Block], idx: int, sep: str = ".") -> str:
    parts = []
    p = idx
    while p != -1:
        b = blocks[p]
        if b.kind in ("namespace", "type", "function") and b.name:
            parts.append(b.name)
        p = b.parent
    return sep.join(reversed(parts))


# ---------------------------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------------------------

DECISION_RE = {
    "c": re.compile(r"\b(?:if|for|foreach|while|case|catch)\b|&&|\|\|"),
    "php": re.compile(r"\b(?:if|elseif|for|foreach|while|case|catch)\b|&&|\|\||\b(?:and|or)\b"),
    "ruby": re.compile(r"\b(?:if|elsif|unless|while|until|for|when|rescue)\b|&&|\|\||\b(?:and|or)\b"),
    "go": re.compile(r"\b(?:if|for|case|select)\b|&&|\|\|"),
    "sql": re.compile(r"(?i)\b(?:if|while|when|loop|case)\b"),
    "shell": re.compile(r"\b(?:if|elif|for|while|until|case)\b|&&|\|\|"),
}


def keyword_complexity(code_nostr_span: str, family: str = "c") -> int:
    rx = DECISION_RE.get(family, DECISION_RE["c"])
    return 1 + len(rx.findall(code_nostr_span))


def decisions(code_nostr_span: str, family: str = "c") -> int:
    rx = DECISION_RE.get(family, DECISION_RE["c"])
    return len(rx.findall(code_nostr_span))


def function_complexities(code_nostr: str, blocks: list[Block], family: str = "c") -> dict[int, int]:
    """Keyword-estimate cyclomatic complexity of each function block, excluding nested functions."""
    total = {}
    for i, b in enumerate(blocks):
        if b.kind == "function":
            total[i] = decisions(code_nostr[b.header_start : b.close + 1], family)
    own = dict(total)
    for i, b in enumerate(blocks):
        if b.kind == "function":
            f = enclosing(blocks, i, {"function"})
            if f != -1 and f in own:
                own[f] -= total[i]
    return {i: 1 + max(0, v) for i, v in own.items()}


def function_nesting(blocks: list[Block]) -> dict[int, int]:
    """Max depth of control-flow blocks nested inside each function (brace-delimited ones only)."""
    out: dict[int, int] = {}
    for i, b in enumerate(blocks):
        if b.kind != "control":
            continue
        depth = 0
        p = i
        while p != -1 and blocks[p].kind != "function":
            if blocks[p].kind == "control":
                depth += 1
            p = blocks[p].parent
        if p != -1:
            out[p] = max(out.get(p, 0), depth)
    return out


TODO_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")


def count_todos(text: str) -> int:
    return len(TODO_RE.findall(text))


_URL_RE = re.compile(r"""https?://([A-Za-z0-9][A-Za-z0-9.\-]{0,253})(?::(\d{2,5}))?""")
IGNORED_HOSTS = {
    "www.w3.org", "w3.org", "schemas.microsoft.com", "schemas.xmlsoap.org", "schemas.openxmlformats.org",
    "json-schema.org", "xmlns.com", "purl.org", "www.apache.org", "apache.org", "maven.apache.org", "example.com",
    "www.example.com", "example.org", "localhost", "127.0.0.1", "0.0.0.0", "schema.org", "opensource.org",
    "www.gnu.org", "github.com", "www.youtube.com", "creativecommons.org", "java.sun.com", "xml.org",
    "www.springframework.org", "go.microsoft.com", "aka.ms", "docs.microsoft.com", "learn.microsoft.com",
    "jsonplaceholder.typicode.com",
}


def url_hosts(text: str) -> list[tuple[str, int]]:
    """All http(s) hosts in text with their offsets (documentation/schema hosts excluded)."""
    out = []
    for m in _URL_RE.finditer(text):
        host = m.group(1).rstrip(".").lower()
        if host in IGNORED_HOSTS or "." not in host and host != "localhost":
            continue
        out.append((host, m.start()))
    return out


def naming_style(name: str) -> str:
    n = name.strip("_")
    if not n:
        return "other"
    if re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", n):
        return "snake_case"
    if re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*", n):
        return "UPPER_CASE"
    if re.fullmatch(r"[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+", n):
        return "camelCase"
    if re.fullmatch(r"[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)*", n):
        return "PascalCase"
    if re.fullmatch(r"[a-z][a-z0-9]*", n):
        return "lowercase"
    return "mixed"


def naming_summary(names: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for n in names:
        s = naming_style(n)
        if s == "lowercase":
            continue  # single-word names fit every convention
        counts[s] = counts.get(s, 0) + 1
    return counts


@dataclass
class ComponentCollector:
    """De-duplicates components by (kind, name, line) and caps the count per file."""

    limit: int = 2000
    items: list = field(default_factory=list)
    _seen: set = field(default_factory=set)

    def add(self, comp) -> None:
        key = (comp.kind, comp.name, comp.line)
        if key in self._seen or len(self.items) >= self.limit:
            return
        self._seen.add(key)
        self.items.append(comp)


def first_string_arg(s: str) -> str | None:
    m = re.match(r"""\s*(?:[rRbBuUfF]{0,2})(["'`])((?:\\.|(?!\1).)*)\1""", s)
    return m.group(2) if m else None


HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "all", "any"}
