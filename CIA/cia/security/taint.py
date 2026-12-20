"""Intraprocedural data-flow (taint) analysis for Python (security roadmap P2-1).

Within a single function (or the module top level) it tracks values that come from request input
(a ``request.*`` object or ``input()``) and flags when such a value reaches an injection sink
(SQL ``execute``/``raw``, ``os.system`` / ``subprocess(..., shell=True)`` / ``os.popen``, or
``eval`` / ``exec`` / ``compile``). Unlike the pattern rules, a finding here means CIA saw the value
*flow* from the source to the sink inside the same function, which cuts false positives (e.g. a
parameterised ``cursor.execute("... %s", (user,))`` is not flagged) and false negatives (a query built
over several statements is).

Honest limits (by design, documented): it is **intraprocedural** - it does not follow values across
function calls (interprocedural taint is P3-2) - and it does not prove exploitability. Sources are the
``request`` object and ``input()``; a value passed into a route handler as a parameter is not treated
as tainted. A finding is therefore a high-signal *candidate* ("data-flow evidence within the function"),
not a whole-program proof. Nothing is executed; only the AST is read.
"""

from __future__ import annotations

import ast

from cia.analyzers.base import SecurityRec
from cia.core.constants import Confidence, Severity, Verification
from cia.core.masking import redact_line

MAX_FINDINGS = 50

# Calls that neutralise taint for injection purposes (coerce to a number, quote/escape for a shell/SQL/HTML).
_SANITIZERS = frozenset({"int", "float", "bool", "complex", "len", "abs", "round",
                         "quote", "quote_plus", "escape", "escape_string", "re_escape"})
# String-building methods that carry taint from their receiver/arguments into the result.
_STRING_METHODS = frozenset({"format", "format_map", "replace", "join", "strip", "lstrip", "rstrip",
                             "lower", "upper", "title", "capitalize", "ljust", "rjust", "center", "zfill",
                             "encode", "decode", "expandtabs", "swapcase", "casefold", "removeprefix", "removesuffix"})


def _last_name(func: ast.AST) -> str:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _root_name(node: ast.AST) -> str:
    """Leftmost identifier of an attribute/subscript/call chain (e.g. os.path.join -> 'os')."""
    cur = node
    while True:
        if isinstance(cur, ast.Attribute):
            cur = cur.value
        elif isinstance(cur, ast.Subscript):
            cur = cur.value
        elif isinstance(cur, ast.Call):
            cur = cur.func
        elif isinstance(cur, ast.Name):
            return cur.id
        else:
            return ""


def _touches_request(node: ast.AST) -> bool:
    """True if an access chain reads from a ``request`` object (request.*, self.request.*, flask.request.*)."""
    cur = node
    while True:
        if isinstance(cur, ast.Attribute):
            if cur.attr == "request":
                return True
            cur = cur.value
        elif isinstance(cur, ast.Subscript):
            cur = cur.value
        elif isinstance(cur, ast.Call):
            cur = cur.func
        elif isinstance(cur, ast.Name):
            return cur.id == "request"
        else:
            return False


def _is_source(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "input":
            return True
        return _touches_request(node.func)
    return _touches_request(node)


def _expr_tainted(node: ast.AST | None, tainted: set[str]) -> bool:
    if node is None:
        return False
    if _is_source(node):
        return True
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.BinOp):
        return _expr_tainted(node.left, tainted) or _expr_tainted(node.right, tainted)
    if isinstance(node, ast.BoolOp):
        return any(_expr_tainted(v, tainted) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _expr_tainted(node.body, tainted) or _expr_tainted(node.orelse, tainted)
    if isinstance(node, ast.JoinedStr):  # f-string
        return any(_expr_tainted(v.value, tainted) for v in node.values if isinstance(v, ast.FormattedValue))
    if isinstance(node, ast.FormattedValue):
        return _expr_tainted(node.value, tainted)
    if isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
        return _expr_tainted(node.value, tainted)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(_expr_tainted(e, tainted) for e in node.elts)
    if isinstance(node, ast.Call):
        return _call_tainted(node, tainted)
    return False


def _call_tainted(node: ast.Call, tainted: set[str]) -> bool:
    fname = _last_name(node.func)
    if fname in _SANITIZERS:
        return False
    recv_tainted = isinstance(node.func, ast.Attribute) and _expr_tainted(node.func.value, tainted)
    args_tainted = any(_expr_tainted(a, tainted) for a in node.args) or any(_expr_tainted(k.value, tainted) for k in node.keywords)
    if fname == "str" and args_tainted:
        return True
    if fname in _STRING_METHODS and (recv_tainted or args_tainted):
        return True
    return False


def _shell_true(node: ast.Call) -> bool:
    return any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords)


# (rule_id, category, cwe, severity, short sink label)
_SQLI = ("CIA-TAINT-SQLI", "sql_injection", "CWE-89", Severity.HIGH, "SQL query")
_CMDI = ("CIA-TAINT-CMDI", "command_injection", "CWE-78", Severity.HIGH, "shell command")
_CODE = ("CIA-TAINT-CODE", "code_injection", "CWE-95", Severity.CRITICAL, "dynamic code evaluation")
_SSRF = ("CIA-TAINT-SSRF", "ssrf", "CWE-918", Severity.HIGH, "outbound request")
_SQL_METHODS = frozenset({"execute", "executemany", "executescript", "raw"})
_SUBPROCESS_FUNCS = frozenset({"run", "call", "Popen", "check_output", "check_call"})
_SUBPROCESS_SHELL_ALWAYS = frozenset({"getoutput", "getstatusoutput"})
# SSRF sinks: HTTP client libraries whose first argument is the request URL.
_REQUEST_ROOTS = frozenset({"requests", "httpx", "aiohttp", "urllib3"})
_HTTP_VERBS = frozenset({"get", "post", "put", "delete", "patch", "head", "options"})


def _sink(node: ast.Call):
    """Return (meta, danger_arg) for a sink call, else None. danger_arg is the arg whose taint matters."""
    func = node.func
    name = _last_name(func)
    args = node.args
    if not args:
        return None
    if isinstance(func, ast.Name) and name in ("eval", "exec", "compile"):
        return _CODE, args[0]
    if isinstance(func, ast.Name) and name == "urlopen":  # from urllib.request import urlopen
        return _SSRF, args[0]
    if isinstance(func, ast.Attribute):
        root = _root_name(func)
        if name in _SQL_METHODS:
            return _SQLI, args[0]
        if root == "os" and name in ("system", "popen"):
            return _CMDI, args[0]
        if root == "subprocess" and name in _SUBPROCESS_SHELL_ALWAYS:
            return _CMDI, args[0]
        if root == "subprocess" and name in _SUBPROCESS_FUNCS and _shell_true(node):
            return _CMDI, args[0]
        if name == "urlopen":  # urllib.request.urlopen(...)
            return _SSRF, args[0]
        if root in _REQUEST_ROOTS:
            if name in _HTTP_VERBS:
                return _SSRF, args[0]
            if name == "request":  # requests.request("GET", url) / httpx.request(method, url)
                return _SSRF, args[1] if len(args) >= 2 else args[0]
    return None


class _ScopeAnalyzer:
    """Forward taint over one scope's statements; recurses into nested blocks (not nested functions)."""

    def __init__(self, source: str, findings: list[SecurityRec]) -> None:
        self.source = source
        self.findings = findings

    def run(self, body: list[ast.stmt], tainted: set[str]) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue  # analysed as their own scopes
            self._check_sinks(stmt, tainted)
            self._apply_assignments(stmt, tainted)
            self._recurse_blocks(stmt, tainted)

    def _apply_assignments(self, stmt: ast.stmt, tainted: set[str]) -> None:
        if isinstance(stmt, ast.Assign):
            is_t = _expr_tainted(stmt.value, tainted)
            for tgt in stmt.targets:
                for name in _target_names(tgt):
                    (tainted.add if is_t else tainted.discard)(name)
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            if _expr_tainted(stmt.value, tainted):
                for name in _target_names(stmt.target):
                    tainted.add(name)
        elif isinstance(stmt, ast.AugAssign):
            if _expr_tainted(stmt.value, tainted):
                for name in _target_names(stmt.target):
                    tainted.add(name)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            if _expr_tainted(stmt.iter, tainted):
                for name in _target_names(stmt.target):
                    tainted.add(name)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None and _expr_tainted(item.context_expr, tainted):
                    for name in _target_names(item.optional_vars):
                        tainted.add(name)

    def _recurse_blocks(self, stmt: ast.stmt, tainted: set[str]) -> None:
        for field in ("body", "orelse", "finalbody"):
            block = getattr(stmt, field, None)
            if block:
                self.run(block, tainted)  # union semantics: taint set is shared forward (over-approximate)
        for handler in getattr(stmt, "handlers", []) or []:
            self.run(handler.body, tainted)

    def _check_sinks(self, stmt: ast.stmt, tainted: set[str]) -> None:
        for call in _calls_in(stmt):
            hit = _sink(call)
            if hit is None:
                continue
            meta, danger = hit
            if _expr_tainted(danger, tainted) and len(self.findings) < MAX_FINDINGS:
                self.findings.append(_record(meta, call, self.source))


def _target_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        out: list[str] = []
        for e in node.elts:
            out += _target_names(e)
        return out
    return []


def _calls_in(stmt: ast.stmt):
    """All Call nodes in a statement, but NOT descending into nested function/class bodies."""
    for node in ast.iter_child_nodes(stmt):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            yield node
        yield from _calls_in(node)


def _record(meta, call: ast.Call, source: str) -> SecurityRec:
    rule_id, category, cwe, severity, label = meta
    line = getattr(call, "lineno", None)
    seg = ast.get_source_segment(source, call) or ""
    evidence = redact_line(" ".join(seg.split()))[:240]
    return SecurityRec(
        rule_id=rule_id, category=category, finding_class="vulnerability", severity=severity,
        confidence=Confidence.MEDIUM, verification=Verification.POTENTIAL,
        title=f"Request input may reach a {label} ({category.replace('_', ' ')})",
        line=line,
        description=("A value derived from request input (request.* or input()) flows into this "
                     f"{label} within the same function (intraprocedural data-flow evidence). Confirm the "
                     "input is attacker-controlled and unsanitised; use parameterised queries / argument "
                     "lists / safe APIs. This is not a whole-program proof and does not follow calls into "
                     "other functions."),
        evidence=evidence, remediation="Use parameterised queries, pass command arguments as a list without a shell, "
        "or avoid dynamic evaluation; validate and sanitise request input.",
        cwe=cwe, scanner="cia", metadata={"analysis": "intraprocedural_taint", "basis": "data_flow"},
    )


def analyze_python_taint(source: str) -> list[SecurityRec]:
    """Return taint findings for Python ``source``. Never raises; a parse error yields no findings."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    findings: list[SecurityRec] = []
    analyzer = _ScopeAnalyzer(source, findings)
    # Each function/method is its own scope; module-level statements are a scope too.
    scopes: list[list[ast.stmt]] = [tree.body]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append(node.body)
    for body in scopes:
        if len(findings) >= MAX_FINDINGS:
            break
        analyzer.run(body, set())
    return findings
