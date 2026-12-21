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


def blank_sanitizers(expr: str, sanitizers: tuple[str, ...]) -> str:
    """Blank ``sanitizer(...)`` spans so their (safe) result is not treated as tainted.

    ``sanitizers`` are call names (possibly dotted, e.g. ``Integer.parseInt``) whose output cannot carry an
    injection payload.
    """
    for san in sanitizers:
        pat = re.compile(r"(?<![\w$.])" + re.escape(san) + r"\s*\(")
        while True:
            m = pat.search(expr)
            if not m:
                break
            end = match_paren(expr, m.end() - 1)
            expr = expr[: m.start()] + " " * (end - m.start()) + expr[end:]
    return expr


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
