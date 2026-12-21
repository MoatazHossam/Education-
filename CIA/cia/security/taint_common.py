"""Language-agnostic leaf helpers shared by the regex/brace-based taint engines (JS/TS and Java).

These are pure string utilities — no language policy lives here. Each taint module (``taint_js``,
``taint_java``) supplies its own sources, sinks, sanitizer list and parameter parsing, but reuses these for
splitting arguments, finding balanced parens, blanking string literals (while keeping interpolation) and
blanking sanitiser calls.
"""

from __future__ import annotations

import re

_IDENT = r"[A-Za-z_$][\w$]*"


def code_only(expr: str) -> str:
    """Blank plain string-literal text but keep ``${...}`` template interpolation code.

    So matching a tainted variable or a source ignores characters that merely sit inside a string
    (e.g. the word ``id`` in ``'... WHERE id = ?'``) while still seeing ``${id}`` interpolation.
    """
    out: list[str] = []
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if ch in "'\"":
            j = i + 1
            while j < n and not (expr[j] == ch and expr[j - 1] != "\\"):
                j += 1
            out.append(" " * (j - i + 1))
            i = j + 1
        elif ch == "`":
            out.append(" ")
            i += 1
            while i < n and expr[i] != "`":
                if expr[i] == "$" and i + 1 < n and expr[i + 1] == "{":
                    out.append("  ")
                    i += 2
                    depth = 1
                    while i < n and depth:
                        if expr[i] == "{":
                            depth += 1
                        elif expr[i] == "}":
                            depth -= 1
                        out.append(expr[i] if depth else " ")
                        i += 1
                else:
                    out.append(" ")
                    i += 1
            out.append(" ")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def split_args(arglist: str) -> list[str]:
    """Split a call's argument text on top-level commas (respecting (), [], {}, and string literals)."""
    out: list[str] = []
    depth = 0
    quote = ""
    cur: list[str] = []
    prev = ""
    for ch in arglist:
        if quote:
            cur.append(ch)
            if ch == quote and prev != "\\":
                quote = ""
            prev = ch
            continue
        if ch in "'\"`":
            quote = ch
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        prev = ch
    if cur:
        out.append("".join(cur))
    return [a.strip() for a in out]


def args_after(code: str, paren_open: int) -> str:
    """Given the index of a '(' return the balanced inner argument text (string-aware)."""
    depth = 0
    quote = ""
    start = paren_open + 1
    prev = ""
    for i in range(paren_open, len(code)):
        ch = code[i]
        if quote:
            if ch == quote and prev != "\\":
                quote = ""
        elif ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return code[start:i]
        prev = ch
    return code[start:]


def match_paren(code: str, open_idx: int) -> int:
    """Index just past the ``)`` that matches the ``(`` at ``open_idx`` (string-aware)."""
    depth = 0
    quote = ""
    prev = ""
    for i in range(open_idx, len(code)):
        ch = code[i]
        if quote:
            if ch == quote and prev != "\\":
                quote = ""
        elif ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        prev = ch
    return len(code)


def blank_sanitizers(expr: str, sanitizers: tuple[str, ...], allow_receiver: bool = False) -> str:
    """Blank ``sanitizer(...)`` spans so their (safe) result is not treated as tainted.

    ``sanitizers`` are call names whose output cannot carry an injection payload. By default the name must be
    a whole dotted path (``Integer.parseInt`` — it is not matched as a suffix of a longer one). With
    ``allow_receiver=True`` the name may be a *method* called on any receiver (``ESAPI.encoder().encodeForHTML``
    is blanked by listing just ``encodeForHTML``), used for category-specific sanitizers whose receiver varies.
    Only the ``method(args)`` span is blanked; the receiver before the dot is left (it carries no payload).
    """
    lookbehind = r"(?<![\w$])" if allow_receiver else r"(?<![\w$.])"
    for san in sanitizers:
        pat = re.compile(lookbehind + re.escape(san) + r"\s*\(")
        while True:
            m = pat.search(expr)
            if not m:
                break
            end = match_paren(expr, m.end() - 1)
            expr = expr[: m.start()] + " " * (end - m.start()) + expr[end:]
    return expr


# Allow-list strip: ``x.replaceAll("[^...]", "")`` (Java) / ``x.replace(/[^...]/g, "")`` (JS) removes every
# character *outside* an allow-list, so the result can only contain allow-listed characters and cannot carry an
# injection metacharacter the list excludes. This is a real *transforming* validator (unlike a bare ``.matches()``
# guard, which only tests and is flow-sensitive — not modelled here). Conservative by design: the class must be
# NEGATED (``[^...]`` or ``\W``) and the replacement empty; a deny-list (``[...]``) or non-empty replacement is
# not treated as sanitising. The receiver is a dotted identifier (``id`` / ``req.id`` / ``this.name``); an inline
# ``getParameter(..).replaceAll(..)`` is not matched (reassignment is the dominant real-world shape).
_STRIP_C = re.compile(
    r"(?<![\w$.])[\w$]+(?:\s*\.\s*[\w$]+)*\s*\.\s*replaceAll\s*\(\s*"
    r'"(?:\\\\W|\[\^[^"]*\])[+*]?"\s*,\s*""\s*\)')
_STRIP_JS = re.compile(
    r"(?<![\w$.])[\w$]+(?:\s*\.\s*[\w$]+)*\s*\.\s*replace(?:All)?\s*\(\s*"
    r"/(?:\\W|\[\^[^/\n]*\])[+*]?/[a-z]*\s*,\s*(?:''|\"\"|``)\s*\)")


def blank_allowlist_strips(expr: str, family: str) -> str:
    """Blank ``x.replaceAll("[^...]","")`` / ``x.replace(/[^...]/g,"")`` spans (allow-list strips) so the
    constrained result is not treated as tainted. Must run on the RAW expression (before string literals are
    blanked), since it inspects the regex/string argument. ``family`` is ``"js"`` or anything else (Java/C)."""
    pat = _STRIP_JS if family == "js" else _STRIP_C
    while True:
        m = pat.search(expr)
        if not m:
            return expr
        expr = expr[: m.start()] + " " * (m.end() - m.start()) + expr[m.end():]


def _last_nonspace(buf: list[str]) -> str:
    for ch in reversed(buf):
        if not ch.isspace():
            return ch
    return ""


def split_logical_stmts(body: str) -> list[tuple[int, str]]:
    """Split a function body into logical statements that may span physical lines.

    Splits on top-level ``;`` and on **block** ``{`` / ``}`` (ignoring parens, brackets, strings, and
    *initializer* braces such as ``= {...}`` / lambda bodies), returning ``(line_offset, flattened_statement)``
    pairs with each statement's internal newlines/indentation collapsed to single spaces. This lets the
    single-line sink/assignment regexes see a multi-line call (``conn.prepareStatement(\\n sql, ...)``) as one
    statement, while array/object initializers (``String[] a = {"x", cmd}``) stay intact. ``line_offset`` is
    0-based from ``body``'s start.
    """
    out: list[tuple[int, str]] = []
    pdepth = 0          # () and [] nesting
    init_depth = 0      # initializer / lambda-body braces (non-splitting)
    brace_stack: list[bool] = []  # True = initializer brace, False = block brace
    quote = ""
    prev = ""
    buf: list[str] = []
    line = 0
    start: int | None = None

    def flush():
        nonlocal start
        text = " ".join("".join(buf).split())
        if text:
            out.append((start if start is not None else line, text))
        buf.clear()
        start = None

    for ch in body:
        if quote:
            buf.append(ch)
            if ch == quote and prev != "\\":
                quote = ""
            if ch == "\n":
                line += 1
            prev = ch
            continue
        if ch in "'\"`":
            start = line if start is None else start
            quote = ch
            buf.append(ch)
        elif ch in "([":
            start = line if start is None else start
            pdepth += 1
            buf.append(ch)
        elif ch in ")]":
            pdepth = pdepth - 1 if pdepth > 0 else 0
            buf.append(ch)
        elif ch == "{":
            pc = _last_nonspace(buf)
            tail = "".join(buf).rstrip()
            initializer = pc in "=(,[:" or tail.endswith("->") or tail.endswith("return") or pdepth > 0 or init_depth > 0
            if initializer:
                init_depth += 1
                brace_stack.append(True)
                start = line if start is None else start
                buf.append(ch)
            else:
                brace_stack.append(False)
                flush()  # block brace at top level is a statement boundary
        elif ch == "}":
            if brace_stack and brace_stack[-1]:
                brace_stack.pop()
                init_depth = init_depth - 1 if init_depth > 0 else 0
                buf.append(ch)
            else:
                if brace_stack:
                    brace_stack.pop()
                flush()
        elif ch == ";" and pdepth == 0 and init_depth == 0:
            flush()
        else:
            if start is None and not ch.isspace():
                start = line
            buf.append(ch)
        if ch == "\n":
            line += 1
        prev = ch
    flush()
    return out


def split_stmts(line: str) -> list[str]:
    """Split a physical line into statements on top-level ``;`` (string/paren/brace aware)."""
    out: list[str] = []
    depth = 0
    quote = ""
    cur: list[str] = []
    prev = ""
    for ch in line:
        if quote:
            cur.append(ch)
            if ch == quote and prev != "\\":
                quote = ""
            prev = ch
            continue
        if ch in "'\"`":
            quote = ch
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == ";" and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        prev = ch
    if cur:
        out.append("".join(cur))
    return out
