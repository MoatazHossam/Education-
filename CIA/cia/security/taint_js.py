"""Same-file, cross-function data-flow (taint) analysis for JavaScript / TypeScript (roadmap Horizon 1).

Where the JS/TS *pattern* rules match an injection on a single line, this module follows a value **across
function boundaries within one file**: a route handler that reads ``req.query`` and passes it — directly or
through a local variable — into a helper that reaches an injection sink is reported, even though no single line
is suspicious on its own.

Design (mirrors ``cia.security.interproc`` for Python, but there is no JS parser — we reuse the project's
regex + brace-matching scanner, so this is heuristic and labelled as such):

1. **Function models.** ``cia.analyzers.common.parse_blocks`` + ``annotate_blocks`` give every function /
   method / arrow with its name, parameter list and body span.
2. **Summaries (a fixpoint).** For each function we compute, conservatively:
   * ``sink_params`` — parameters whose taint reaches an injection sink inside the function (directly, or
     through a call it makes to another same-file function), plus the sink *family* each reaches;
   * ``returns_source`` — the function can return a value derived from a request source;
   * ``returns_params`` — parameters whose taint reaches the function's ``return`` expression.
   Because functions call each other, the summaries are recomputed until they stop growing.
3. **Finding generation.** Seeding taint from request sources, we report:
   * **same function** — a source reaches a sink inside one function (confidence medium);
   * **argument-to-sink** — a tainted value is passed into a same-file function at a parameter that reaches a
     sink (confidence low — cross-function).

Honest limits (by design, to keep precision high — we prefer false negatives to false positives):
  * No JS engine or parser runs; structure is recovered by the brace scanner, so unusual formatting, heavy
    minification or exotic syntax can be missed.
  * Call resolution is **name-based and same-file only** (cross-file JS taint is a later slice; cross-file for
    Python already exists in ``interproc``). Dynamic dispatch and computed members are not resolved.
  * Sources are the request object (``req`` / ``request`` / ``ctx`` ``.query/.body/.params/...``) and
    ``process.argv``. Command-injection sinks are only names actually bound from ``child_process`` (so a
    ``RegExp.prototype.exec`` is never mistaken for a shell call).
  * Flow-insensitive across branches; not a proof of exploitability.

Pure and side-effect free: :func:`analyze_js_taint` takes source text and returns a ``SecurityRec`` list.
"""

from __future__ import annotations

import re

from cia.analyzers.base import SecurityRec
from cia.analyzers.common import annotate_blocks, parse_blocks, strip_source
from cia.core.constants import Confidence, Severity, Verification
from cia.core.masking import redact_line

MAX_FINDINGS = 50
MAX_ITERATIONS = 8  # summary fixpoint bound (summaries only grow)

_IDENT = r"[A-Za-z_$][\w$]*"

_SOURCE_RE = re.compile(
    r"\b(?:req|request)\s*\.\s*(?:query|body|params|param|headers|header|cookies|rawBody|url|originalUrl)\b"
    r"|\bctx\s*\.\s*(?:request|req)\s*\.\s*(?:query|body|params|header|headers|url)\b"
    r"|\bctx\s*\.\s*(?:query|params)\b"
    r"|\bprocess\s*\.\s*argv\b"
)

# meta = (rule_suffix, category, cwe, severity, label)
_CMDI = ("CMDI", "command_injection", "CWE-78", Severity.HIGH, "shell command")
_SQLI = ("SQLI", "sql_injection", "CWE-89", Severity.HIGH, "SQL query")
_SSRF = ("SSRF", "ssrf", "CWE-918", Severity.HIGH, "outbound request")
_CODE = ("CODE", "code_injection", "CWE-95", Severity.CRITICAL, "dynamic code evaluation")

_SQL_METHODS = ("query", "execute", "raw", "unsafe", "$queryRawUnsafe", "$executeRawUnsafe")
_SSRF_CALLS = ("fetch", "axios", "got", "superagent")
_SSRF_METHODS = ("get", "post", "put", "delete", "patch", "head", "request")


def _child_process_names(code: str) -> tuple[set[str], set[str]]:
    """(bare_names, namespace_vars) bound from child_process, so exec/execSync are precise (no RegExp.exec)."""
    bare: set[str] = set()
    ns: set[str] = set()
    cp = r"""['"](?:node:)?child_process['"]"""
    for m in re.finditer(r"(?:const|let|var)\s*\{([^}]*)\}\s*=\s*require\(\s*" + cp + r"\s*\)", code):
        bare |= {p.split(":")[0].strip() for p in m.group(1).split(",") if p.strip()}
    for m in re.finditer(r"(?:const|let|var)\s+(" + _IDENT + r")\s*=\s*require\(\s*" + cp + r"\s*\)", code):
        ns.add(m.group(1))
    for m in re.finditer(r"import\s*\*\s*as\s+(" + _IDENT + r")\s*from\s*" + cp, code):
        ns.add(m.group(1))
    for m in re.finditer(r"import\s+(" + _IDENT + r")\s*from\s*" + cp, code):
        ns.add(m.group(1))
    for m in re.finditer(r"import\s*\{([^}]*)\}\s*from\s*" + cp, code):
        bare |= {p.split(" as ")[-1].strip() for p in m.group(1).split(",") if p.strip()}
    return bare, ns


def _split_args(arglist: str) -> list[str]:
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


def _code_only(expr: str) -> str:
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


# Calls whose result is safe regardless of input (coercions that cannot carry an injection payload).
_SANITIZERS = ("Number", "parseInt", "parseFloat", "BigInt", "Boolean")


def _match_paren(code: str, open_idx: int) -> int:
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


def _blank_sanitizers(expr: str) -> str:
    """Blank ``Number(...)`` / ``parseInt(...)`` etc. spans so their (safe) result is not treated as tainted."""
    for san in _SANITIZERS:
        pat = re.compile(r"\b" + san + r"\s*\(")
        while True:
            m = pat.search(expr)
            if not m:
                break
            end = _match_paren(expr, m.end() - 1)
            expr = expr[: m.start()] + " " * (end - m.start()) + expr[end:]
    return expr


def _split_stmts(line: str) -> list[str]:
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


def _args_after(code: str, paren_open: int) -> str:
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


class _Func:
    __slots__ = ("name", "params", "body", "line")

    def __init__(self, name: str, params: list[str], body: str, line: int) -> None:
        self.name = name
        self.params = params
        self.body = body
        self.line = line


def _param_names(params: str | None) -> list[str]:
    if not params:
        return []
    names: list[str] = []
    for p in _split_args(params):
        p = p.split("=")[0].split(":")[0].strip().lstrip(".")
        m = re.match(r"\{?\s*(" + _IDENT + r")", p)
        if m:
            names.append(m.group(1))
    return names


def _build_funcs(code_nostr: str, code_str: str) -> list[_Func]:
    blocks = parse_blocks(code_nostr)  # structure on strings-blanked code (braces in strings don't fool it)
    annotate_blocks(code_nostr, blocks)
    funcs: list[_Func] = []
    for b in blocks:
        if b.kind not in ("function", "lambda"):
            continue
        name = b.name or f"<anon@{b.open}>"
        body = code_str[b.open + 1 : b.close] if b.close > b.open else code_str[b.open + 1 :]  # content keeps strings
        funcs.append(_Func(name, _param_names(b.params), body, code_nostr.count("\n", 0, b.open) + 1))
    return funcs


class _Analyzer:
    def __init__(self, code_str: str, code_nostr: str) -> None:
        self.code = code_str
        self.funcs = _build_funcs(code_nostr, code_str)
        self.by_name: dict[str, _Func] = {}
        for f in self.funcs:
            self.by_name.setdefault(f.name, f)  # first definition of an (ambiguous) name wins
        self.cp_bare, self.cp_ns = _child_process_names(code_str)  # needs the 'child_process' string literal
        self.sink_params: dict[str, set[str]] = {f.name: set() for f in self.funcs}
        self.returns_source: dict[str, bool] = {f.name: False for f in self.funcs}
        self.returns_params: dict[str, set[str]] = {f.name: set() for f in self.funcs}
        self.family: dict[str, tuple] = {}  # callee name -> sink family meta (set after summaries)

    # ---- sink detection on a single line -------------------------------------------------------
    def _sinks_on(self, line: str):
        """Yield (meta, danger_arg_text) for each sink call on the line."""
        def emit(meta, m, idx=0):
            args = _split_args(_args_after(line, m.end() - 1))
            if args and 0 <= idx < len(args):
                results.append((meta, args[idx]))
            elif args and idx == -1:
                results.append((meta, args[-1]))

        results: list[tuple] = []
        for name in self.cp_bare:
            if name in ("exec", "execSync"):
                for m in re.finditer(r"\b" + re.escape(name) + r"\s*\(", line):
                    emit(_CMDI, m)
        for nsvar in self.cp_ns:
            for m in re.finditer(r"\b" + re.escape(nsvar) + r"\.(?:exec|execSync)\s*\(", line):
                emit(_CMDI, m)
        for m in re.finditer(r"\beval\s*\(", line):
            emit(_CODE, m)
        for m in re.finditer(r"\bnew\s+Function\s*\(", line):
            emit(_CODE, m, -1)
        for meth in _SQL_METHODS:
            for m in re.finditer(r"\.\s*" + re.escape(meth) + r"\s*\(", line):
                emit(_SQLI, m)
        for fn in _SSRF_CALLS:
            for m in re.finditer(r"\b" + re.escape(fn) + r"\s*\(", line):
                emit(_SSRF, m)
        for m in re.finditer(r"\.\s*(?:" + "|".join(_SSRF_METHODS) + r")\s*\(", line):
            emit(_SSRF, m)
        return results

    # ---- taint of an expression given a tainted-var set --------------------------------------
    def _expr_tainted(self, expr: str, tainted: set[str]) -> bool:
        if not expr:
            return False
        expr = _blank_sanitizers(_code_only(expr))  # ignore string text; drop sanitised (coerced) sub-exprs
        if _SOURCE_RE.search(expr):
            return True
        for v in tainted:
            if re.search(r"(?<![\w$])" + re.escape(v) + r"(?![\w$])", expr):
                return True
        for m in re.finditer(r"\b(" + _IDENT + r")\s*\(", expr):
            fn = m.group(1)
            callee = self.by_name.get(fn)
            if callee is None:
                continue
            if self.returns_source.get(fn):
                return True
            rp = self.returns_params.get(fn)
            if rp:
                for idx, arg in enumerate(_split_args(_args_after(expr, m.end() - 1))):
                    if idx < len(callee.params) and callee.params[idx] in rp and self._expr_tainted(arg, tainted):
                        return True
        return False

    # ---- one forward pass over a function body ------------------------------------------------
    def _run(self, func: _Func, seed: set[str], emit: list | None):
        """Forward taint. Returns (hit_sink, ret_tainted, src_return). If emit is a list, append findings:
        ("same", meta, line_no, evidence) or ("cross", callee_name, line_no, evidence)."""
        tainted = set(seed)
        hit_sink = ret_tainted = src_return = False
        for off, raw in enumerate(func.body.split("\n")):
            line_no = func.line + off
            evidence = raw.strip()
            for stmt in _split_stmts(raw):  # process statements in order so same-line assign-then-use works
                for meta, danger in self._sinks_on(stmt):
                    if self._expr_tainted(danger, tainted):
                        hit_sink = True
                        if emit is not None and len(emit) < MAX_FINDINGS:
                            emit.append(("same", meta, line_no, evidence))
                rm = re.search(r"\breturn\b(.*)", stmt)
                if rm:
                    if _SOURCE_RE.search(_code_only(rm.group(1))):
                        src_return = ret_tainted = True
                    elif self._expr_tainted(rm.group(1), tainted):
                        ret_tainted = True
                for m in re.finditer(r"\b(" + _IDENT + r")\s*\(", stmt):
                    fn = m.group(1)
                    callee = self.by_name.get(fn)
                    if callee is None or callee is func or not self.sink_params.get(fn):
                        continue
                    sp = self.sink_params[fn]
                    for idx, arg in enumerate(_split_args(_args_after(stmt, m.end() - 1))):
                        if idx < len(callee.params) and callee.params[idx] in sp and self._expr_tainted(arg, tainted):
                            hit_sink = True
                            if emit is not None and len(emit) < MAX_FINDINGS:
                                emit.append(("cross", fn, line_no, evidence))
                # declaration (optional TS type annotation between name and '='), or a plain reassignment
                am = re.search(r"(?:const|let|var)\s+(" + _IDENT + r")\s*(?::[^=;]+?)?=\s*(?!=)(.+)$", stmt) or \
                    re.search(r"(?<![=!<>+\-*/%&|^])\b(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt)
                if am:
                    name, rhs = am.group(1), am.group(2)
                    if self._expr_tainted(rhs, tainted):
                        tainted.add(name)
                    elif name in tainted:
                        tainted.discard(name)
        return hit_sink, ret_tainted, src_return

    def compute_summaries(self) -> None:
        for _ in range(MAX_ITERATIONS):
            changed = False
            for f in self.funcs:
                _, _, src_ret = self._run(f, set(), None)
                if src_ret and not self.returns_source[f.name]:
                    self.returns_source[f.name] = True
                    changed = True
                for p in f.params:
                    hit, ret_t, _ = self._run(f, {p}, None)
                    if hit and p not in self.sink_params[f.name]:
                        self.sink_params[f.name].add(p)
                        changed = True
                    if ret_t and p not in self.returns_params[f.name]:
                        self.returns_params[f.name].add(p)
                        changed = True
            if not changed:
                break
        # resolve each sink-reaching function's dominant sink family, transitively (for cross-function records)
        pending: dict[str, str] = {}  # fn -> first cross-callee, when it has no direct sink of its own
        for f in self.funcs:
            if not self.sink_params.get(f.name):
                continue
            direct = None
            cross_to = None
            for p in f.params:
                emit: list = []
                self._run(f, {p}, emit)
                direct = next((it[1] for it in emit if it[0] == "same"), None)
                if direct is not None:
                    break
                cross_to = cross_to or next((it[1] for it in emit if it[0] == "cross"), None)
            if direct is not None:
                self.family[f.name] = direct
            elif cross_to is not None:
                pending[f.name] = cross_to
        for _ in range(MAX_ITERATIONS):  # propagate families along cross-calls
            progressed = False
            for fn, callee in list(pending.items()):
                if callee in self.family:
                    self.family[fn] = self.family[callee]
                    del pending[fn]
                    progressed = True
            if not progressed:
                break

    def findings(self) -> list[SecurityRec]:
        out: list[SecurityRec] = []
        seen: set[tuple] = set()
        for f in self.funcs:
            emit: list = []
            self._run(f, set(), emit)
            for item in emit:
                if item[0] == "same":
                    rec = _record_same(item[1], item[2], item[3])
                else:  # cross
                    callee = self.by_name.get(item[1])
                    fam = self.family.get(item[1], _CODE)
                    rec = _record_cross(fam, callee, item[1], item[2], item[3])
                key = (rec.rule_id, rec.line, rec.category)
                if key in seen:
                    continue
                seen.add(key)
                out.append(rec)
                if len(out) >= MAX_FINDINGS:
                    return out
        return out


def _record_same(meta: tuple, line: int, evidence: str) -> SecurityRec:
    suffix, category, cwe, severity, label = meta
    ev = redact_line(" ".join(evidence.split()))[:240]
    return SecurityRec(
        rule_id=f"CIA-TAINT-JS-{suffix}", category=category, finding_class="vulnerability", severity=severity,
        confidence=Confidence.MEDIUM, verification=Verification.POTENTIAL,
        title=f"Request input may reach a {label} ({category.replace('_', ' ')})",
        line=line,
        description=("A value derived from request input (req/request/ctx or process.argv) flows into this "
                     f"{label} within one function (same-file data-flow evidence). Confirm the input is "
                     "attacker-controlled and unsanitised; use parameterised queries / argument lists / safe "
                     "APIs. Heuristic (no JS parser); not a whole-program proof."),
        evidence=ev,
        remediation="Use parameterised queries, pass command arguments without a shell, validate/allow-list "
        "URLs, and avoid dynamic evaluation of request input.",
        cwe=cwe, scanner="cia", metadata={"analysis": "js_taint", "basis": "data_flow", "flow_kind": "same_function"},
    )


def _record_cross(meta: tuple, callee: "_Func | None", callee_name: str, line: int, evidence: str) -> SecurityRec:
    suffix, category, cwe, severity, label = meta
    ev = redact_line(" ".join(evidence.split()))[:240]
    where = f" (defined at line {callee.line})" if callee else ""
    return SecurityRec(
        rule_id=f"CIA-TAINT-JS-IP-{suffix}", category=category, finding_class="vulnerability", severity=severity,
        confidence=Confidence.LOW, verification=Verification.POTENTIAL,
        title=f"Request input reaches a {label} across a function call ({category.replace('_', ' ')})",
        line=line,
        description=(f"Request input is passed into `{callee_name}()`{where} at a parameter that reaches a "
                     f"{label} inside it (cross-function, same-file data-flow evidence). Name-based resolution, "
                     "heuristic (no JS parser); confirm the call target and that the input is unsanitised."),
        evidence=ev,
        remediation="Validate/sanitise at the boundary, and inside the helper use parameterised queries, "
        "argument lists without a shell, or allow-listed URLs.",
        cwe=cwe, scanner="cia", metadata={"analysis": "js_taint", "basis": "cross_function_data_flow",
                                          "flow_kind": "argument_to_sink", "callee": callee_name},
    )


def analyze_js_taint(source: str) -> list[SecurityRec]:
    """Return same-file (intra + cross-function) taint findings for JS/TS ``source``. Never raises."""
    try:
        code_str, code_nostr = strip_source(source, "js")  # keep strings for content; blanked for structure
        an = _Analyzer(code_str, code_nostr)
        if not an.funcs:
            return []
        an.compute_summaries()
        return an.findings()
    except Exception:  # noqa: BLE001 - analysis must never break a scan
        return []
