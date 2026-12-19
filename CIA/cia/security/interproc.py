"""Interprocedural / cross-file data-flow (taint) analysis for Python (security roadmap P3-2).

Where ``cia.security.taint`` follows a value only *within one function*, this module follows it
**across function calls and across files** inside a single project. It does it in two read-only AST
passes (nothing is executed):

1. **Function summaries (a fixpoint).** For every function in the project it computes, conservatively:
   * ``returns_source`` - the function can return a value derived from request input;
   * ``returns_params`` - parameters whose taint propagates to the return value;
   * ``sink_params`` - parameters whose taint reaches an injection sink inside the function
     (directly, or transitively through calls it makes).
   Because a function may call another, the three summaries are recomputed until they stop growing.

2. **Finding generation.** For each function it seeds taint from request input (``request.*`` / ``input()``)
   and propagates it, consulting the summaries for call results. It reports two cross-function shapes:
   * **return flow** - a value returned by a (possibly distant) function reaches a sink in *this* function;
   * **argument-to-sink** - request input is passed into a function that reaches a sink with that argument.
   Each finding names both ends of the flow (source side and sink side), with file:line on both.

Honest limits (documented, by design):
  * Call resolution is **name-based**: a call is resolved to a definition in the same file, or to the
    *only* project-wide definition of that name; genuinely ambiguous names are left unresolved (skipped),
    which trades recall for far fewer false positives. Dynamic dispatch, monkey-patching, decorators that
    replace a function, and ``getattr`` calls are not resolved.
  * Sources are the ``request`` object and ``input()`` (same heuristic as the intraprocedural pass); a value
    arriving purely as a route parameter is not treated as a source.
  * It is **flow-insensitive across branches** (taint is over-approximated forward, like the intraprocedural
    pass) and does not prove exploitability. A finding is a high-signal *candidate*, labelled with lower
    confidence than an intraprocedural one (``medium`` when both ends resolve within one file, ``low`` when
    the flow crosses files, because cross-file name resolution is less certain).

Pure and side-effect free: :func:`analyze_project_taint` takes ``{rel_path: source}`` and returns findings;
the pipeline wiring that reads files and writes rows lives in ``cia.security.phase``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from cia.core.masking import redact_line
from cia.security.taint import (
    _SANITIZERS,
    _STRING_METHODS,
    _calls_in,
    _is_source,
    _last_name,
    _sink,
)

MAX_FUNCS = 6000           # per project: cap the whole-program analysis size
MAX_ITERATIONS = 8         # summary fixpoint bound (summaries only grow, so this converges well before)
MAX_FINDINGS_PER_PROJECT = 100
MAX_EVIDENCE = 240
_SOURCE = "$src$"          # origin marker for intrinsic request/input taint


@dataclass
class InterprocFinding:
    """One cross-function taint finding. ``path``/``line`` point at the caller side (the pivot)."""

    rule_id: str
    category: str
    cwe: str
    severity: str
    confidence: str
    path: str
    line: int | None
    title: str
    description: str
    evidence: str
    callee_qual: str
    callee_path: str
    callee_line: int | None
    kind: str  # "return_flow" | "arg_to_sink"


@dataclass
class _Func:
    fid: int
    name: str            # simple name
    qual: str            # "rel/path.py::name"
    path: str
    lineno: int | None
    pos_params: list[str]       # effective positional params (a leading self/cls dropped)
    all_params: set[str]        # every param name (positional + keyword-only), self/cls dropped
    node: ast.AST


@dataclass
class _Flow:
    """Why an expression is tainted after crossing >=1 user-function call (for the report)."""

    callee_qual: str
    callee_path: str
    callee_line: int | None
    how: str  # "same_file" | "cross_file"


def _effective_params(node: ast.AST) -> tuple[list[str], set[str]]:
    args = getattr(node, "args", None)
    if args is None:
        return [], set()
    positional = [a.arg for a in list(args.posonlyargs) + list(args.args)]
    if positional and positional[0] in ("self", "cls"):
        positional = positional[1:]
    allp = set(positional) | {a.arg for a in args.kwonlyargs}
    return positional, allp


def _build_funcs(files: dict[str, str]) -> tuple[list[_Func], dict[str, list[_Func]], dict[tuple[str, str], list[_Func]]]:
    funcs: list[_Func] = []
    by_name: dict[str, list[_Func]] = {}
    by_path_name: dict[tuple[str, str], list[_Func]] = {}
    for path in sorted(files):
        try:
            tree = ast.parse(files[path])
        except (SyntaxError, ValueError, RecursionError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            pos, allp = _effective_params(node)
            f = _Func(fid=len(funcs), name=node.name, qual=f"{path}::{node.name}", path=path,
                      lineno=getattr(node, "lineno", None), pos_params=pos, all_params=allp, node=node)
            funcs.append(f)
            by_name.setdefault(node.name, []).append(f)
            by_path_name.setdefault((path, node.name), []).append(f)
            if len(funcs) >= MAX_FUNCS:
                return funcs, by_name, by_path_name
    return funcs, by_name, by_path_name


class _Analyzer:
    def __init__(self, files: dict[str, str], funcs: list[_Func],
                 by_name: dict[str, list[_Func]], by_path_name: dict[tuple[str, str], list[_Func]]) -> None:
        self.files = files
        self.funcs = funcs
        self.by_name = by_name
        self.by_path_name = by_path_name
        self.returns_source: dict[int, bool] = {f.fid: False for f in funcs}
        self.returns_params: dict[int, set[str]] = {f.fid: set() for f in funcs}
        self.sink_params: dict[int, set[str]] = {f.fid: set() for f in funcs}
        self.sink_site: dict[int, tuple[str, int | None, tuple] | None] = {f.fid: None for f in funcs}

    # --------------------------------------------------------------- resolution / binding
    def resolve(self, call: ast.Call, caller_path: str) -> tuple[list[_Func], str]:
        """Resolve a call to candidate definitions. Same-file wins; else the unique project-wide name."""
        name = _last_name(call.func)
        if not name:
            return [], "none"
        same = self.by_path_name.get((caller_path, name))
        if same:
            return same, "same_file"
        allf = self.by_name.get(name, [])
        if len(allf) == 1:
            return allf, "cross_file"
        return [], "ambiguous"

    @staticmethod
    def bind(call: ast.Call, func: _Func) -> dict[str, ast.AST]:
        """Map the called function's parameter names to the argument AST nodes at this call site."""
        m: dict[str, ast.AST] = {}
        for i, a in enumerate(call.args):
            if isinstance(a, ast.Starred):
                break  # *args: give up on precise positional binding past this point
            if i < len(func.pos_params):
                m[func.pos_params[i]] = a
        for kw in call.keywords:
            if kw.arg is not None:
                m[kw.arg] = kw.value
        return m

    # --------------------------------------------------------------- pass 1: summaries
    def expr_origins(self, env: dict[str, set[str]], node: ast.AST | None, path: str) -> set[str]:
        if node is None:
            return set()
        out: set[str] = set()
        if _is_source(node):
            out.add(_SOURCE)
        if isinstance(node, ast.Name):
            out |= env.get(node.id, set())
        elif isinstance(node, ast.BinOp):
            out |= self.expr_origins(env, node.left, path) | self.expr_origins(env, node.right, path)
        elif isinstance(node, ast.BoolOp):
            for v in node.values:
                out |= self.expr_origins(env, v, path)
        elif isinstance(node, ast.IfExp):
            out |= self.expr_origins(env, node.body, path) | self.expr_origins(env, node.orelse, path)
        elif isinstance(node, ast.JoinedStr):
            for v in node.values:
                if isinstance(v, ast.FormattedValue):
                    out |= self.expr_origins(env, v.value, path)
        elif isinstance(node, ast.FormattedValue):
            out |= self.expr_origins(env, node.value, path)
        elif isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
            out |= self.expr_origins(env, node.value, path)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            for e in node.elts:
                out |= self.expr_origins(env, e, path)
        elif isinstance(node, ast.Dict):
            for k in node.keys:
                if k is not None:
                    out |= self.expr_origins(env, k, path)
            for v in node.values:
                out |= self.expr_origins(env, v, path)
        elif isinstance(node, ast.Call):
            out |= self._call_origins(env, node, path)
        return out

    def _call_origins(self, env: dict[str, set[str]], node: ast.Call, path: str) -> set[str]:
        fname = _last_name(node.func)
        if fname in _SANITIZERS:
            return set()
        out: set[str] = set()
        funcs, _how = self.resolve(node, path)
        for g in funcs:
            if self.returns_source[g.fid]:
                out.add(_SOURCE)
            if self.returns_params[g.fid]:
                b = self.bind(node, g)
                for pn in self.returns_params[g.fid]:
                    arg = b.get(pn)
                    if arg is not None:
                        out |= self.expr_origins(env, arg, path)
        recv = node.func.value if isinstance(node.func, ast.Attribute) else None
        recv_o = self.expr_origins(env, recv, path) if recv is not None else set()
        args_o: set[str] = set()
        for a in node.args:
            args_o |= self.expr_origins(env, a, path)
        for k in node.keywords:
            args_o |= self.expr_origins(env, k.value, path)
        if fname == "str":
            out |= args_o
        elif fname in _STRING_METHODS and (recv_o or args_o):
            out |= recv_o | args_o
        return out

    def _summarize(self, f: _Func) -> bool:
        before = (self.returns_source[f.fid], len(self.returns_params[f.fid]), len(self.sink_params[f.fid]))
        env: dict[str, set[str]] = {p: {p} for p in f.all_params}
        self._walk_summary(f, getattr(f.node, "body", []) or [], env)
        after = (self.returns_source[f.fid], len(self.returns_params[f.fid]), len(self.sink_params[f.fid]))
        return before != after

    def _walk_summary(self, f: _Func, body: list[ast.stmt], env: dict[str, set[str]]) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            self._summary_sinks(f, stmt, env)
            if isinstance(stmt, ast.Return) and stmt.value is not None:
                o = self.expr_origins(env, stmt.value, f.path)
                if _SOURCE in o:
                    self.returns_source[f.fid] = True
                self.returns_params[f.fid] |= {x for x in o if x in f.all_params}
            self._apply_assignments(stmt, env, f.path)
            for fieldname in ("body", "orelse", "finalbody"):
                blk = getattr(stmt, fieldname, None)
                if blk:
                    self._walk_summary(f, blk, env)
            for h in getattr(stmt, "handlers", []) or []:
                self._walk_summary(f, h.body, env)

    def _summary_sinks(self, f: _Func, stmt: ast.stmt, env: dict[str, set[str]]) -> None:
        for call in _calls_in(stmt):
            hit = _sink(call)
            if hit is not None:
                meta, danger = hit
                o = self.expr_origins(env, danger, f.path)
                if o:
                    if self.sink_site[f.fid] is None:
                        self.sink_site[f.fid] = (f.path, getattr(call, "lineno", None), meta)
                    self.sink_params[f.fid] |= {x for x in o if x in f.all_params}
            funcs, _how = self.resolve(call, f.path)
            for g in funcs:
                if not self.sink_params[g.fid]:
                    continue
                b = self.bind(call, g)
                for pn in self.sink_params[g.fid]:
                    arg = b.get(pn)
                    if arg is None:
                        continue
                    o = self.expr_origins(env, arg, f.path)
                    if o:
                        if self.sink_site[f.fid] is None:
                            self.sink_site[f.fid] = self.sink_site[g.fid] or (f.path, getattr(call, "lineno", None), None)
                        self.sink_params[f.fid] |= {x for x in o if x in f.all_params}

    def _apply_assignments(self, stmt: ast.stmt, env: dict[str, set[str]], path: str) -> None:
        if isinstance(stmt, ast.Assign):
            o = self.expr_origins(env, stmt.value, path)
            for tgt in stmt.targets:
                for name in _targets(tgt):
                    if o:
                        env[name] = set(o)
                    else:
                        env.pop(name, None)
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            o = self.expr_origins(env, stmt.value, path)
            if o:
                for name in _targets(stmt.target):
                    env[name] = set(o)
        elif isinstance(stmt, ast.AugAssign):
            o = self.expr_origins(env, stmt.value, path)
            if o:
                for name in _targets(stmt.target):
                    env.setdefault(name, set()).update(o)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            o = self.expr_origins(env, stmt.iter, path)
            if o:
                for name in _targets(stmt.target):
                    env.setdefault(name, set()).update(o)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    o = self.expr_origins(env, item.context_expr, path)
                    if o:
                        for name in _targets(item.optional_vars):
                            env.setdefault(name, set()).update(o)

    def summarize(self) -> None:
        for _ in range(MAX_ITERATIONS):
            changed = False
            for f in self.funcs:
                if self._summarize(f):
                    changed = True
            if not changed:
                break

    # --------------------------------------------------------------- pass 2: findings
    def findings(self) -> list[InterprocFinding]:
        out: list[InterprocFinding] = []
        seen: set[tuple] = set()
        for f in self.funcs:
            if len(out) >= MAX_FINDINGS_PER_PROJECT:
                break
            _Finder(self, f, out, seen).run(getattr(f.node, "body", []) or [])
        return out


class _TaintEnv:
    __slots__ = ("src", "hop", "flow")

    def __init__(self) -> None:
        self.src: set[str] = set()
        self.hop: set[str] = set()
        self.flow: dict[str, _Flow] = {}


class _Finder:
    """Pass 2 over one function: seed request-input taint, report cross-function flows."""

    def __init__(self, an: _Analyzer, f: _Func, out: list[InterprocFinding], seen: set[tuple]) -> None:
        self.an = an
        self.f = f
        self.out = out
        self.seen = seen
        self.env = _TaintEnv()

    def run(self, body: list[ast.stmt]) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            self._check(stmt)
            self._apply(stmt)
            for fieldname in ("body", "orelse", "finalbody"):
                blk = getattr(stmt, fieldname, None)
                if blk:
                    self.run(blk)
            for h in getattr(stmt, "handlers", []) or []:
                self.run(h.body)

    def _eval(self, node: ast.AST | None) -> tuple[bool, bool, _Flow | None]:
        if node is None:
            return False, False, None
        src = hop = False
        flow: _Flow | None = None
        if _is_source(node):
            src = True
        if isinstance(node, ast.Name):
            if node.id in self.env.src:
                src = True
            if node.id in self.env.hop:
                hop = True
                flow = flow or self.env.flow.get(node.id)
        elif isinstance(node, ast.BinOp):
            for sub in (node.left, node.right):
                s, h, fl = self._eval(sub)
                src |= s
                hop |= h
                flow = flow or fl
        elif isinstance(node, ast.BoolOp):
            for v in node.values:
                s, h, fl = self._eval(v)
                src |= s
                hop |= h
                flow = flow or fl
        elif isinstance(node, ast.IfExp):
            for sub in (node.body, node.orelse):
                s, h, fl = self._eval(sub)
                src |= s
                hop |= h
                flow = flow or fl
        elif isinstance(node, ast.JoinedStr):
            for v in node.values:
                if isinstance(v, ast.FormattedValue):
                    s, h, fl = self._eval(v.value)
                    src |= s
                    hop |= h
                    flow = flow or fl
        elif isinstance(node, ast.FormattedValue):
            return self._eval(node.value)
        elif isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
            return self._eval(node.value)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            for e in node.elts:
                s, h, fl = self._eval(e)
                src |= s
                hop |= h
                flow = flow or fl
        elif isinstance(node, ast.Dict):
            for e in [*node.keys, *node.values]:
                if e is None:
                    continue
                s, h, fl = self._eval(e)
                src |= s
                hop |= h
                flow = flow or fl
        elif isinstance(node, ast.Call):
            return self._eval_call(node)
        return src, hop, flow

    def _eval_call(self, node: ast.Call) -> tuple[bool, bool, _Flow | None]:
        fname = _last_name(node.func)
        if fname in _SANITIZERS:
            return False, False, None
        src = hop = False
        flow: _Flow | None = None
        funcs, how = self.an.resolve(node, self.f.path)
        for g in funcs:
            if self.an.returns_source[g.fid]:
                hop = True
                flow = flow or _Flow(g.qual, g.path, g.lineno, how)
            if self.an.returns_params[g.fid]:
                b = self.an.bind(node, g)
                for pn in self.an.returns_params[g.fid]:
                    arg = b.get(pn)
                    if arg is None:
                        continue
                    s2, h2, _fl = self._eval(arg)
                    if s2 or h2:
                        hop = True
                        flow = flow or _Flow(g.qual, g.path, g.lineno, how)
        recv = node.func.value if isinstance(node.func, ast.Attribute) else None
        parts = list(node.args) + [k.value for k in node.keywords]
        if recv is not None:
            parts_recv = self._eval(recv)
        else:
            parts_recv = (False, False, None)
        agg_src = agg_hop = False
        agg_flow: _Flow | None = None
        for p in parts:
            s, h, fl = self._eval(p)
            agg_src |= s
            agg_hop |= h
            agg_flow = agg_flow or fl
        if fname == "str":
            src |= agg_src
            hop |= agg_hop
            flow = flow or agg_flow
        elif fname in _STRING_METHODS:
            rs, rh, rfl = parts_recv
            if rs or rh or agg_src or agg_hop:
                src |= rs or agg_src
                hop |= rh or agg_hop
                flow = flow or rfl or agg_flow
        return src, hop, flow

    def _check(self, stmt: ast.stmt) -> None:
        for call in _calls_in(stmt):
            if len(self.out) >= MAX_FINDINGS_PER_PROJECT:
                return
            hit = _sink(call)
            if hit is not None:
                meta, danger = hit
                s, h, flow = self._eval(danger)
                if h and flow is not None:  # a cross-function return reached a sink here
                    self._emit_return_flow(meta, call, flow)
            funcs, how = self.an.resolve(call, self.f.path)
            for g in funcs:
                if not self.an.sink_params[g.fid]:
                    continue
                b = self.an.bind(call, g)
                fired = False
                for pn in self.an.sink_params[g.fid]:
                    arg = b.get(pn)
                    if arg is None:
                        continue
                    s, h, _flow = self._eval(arg)
                    if s or h:
                        self._emit_arg_to_sink(call, g, how)
                        fired = True
                        break
                if fired:
                    continue

    def _apply(self, stmt: ast.stmt) -> None:
        def set_name(name: str, s: bool, h: bool, fl: _Flow | None, *, clear: bool) -> None:
            if s:
                self.env.src.add(name)
            elif clear:
                self.env.src.discard(name)
            if h:
                self.env.hop.add(name)
                if fl is not None:
                    self.env.flow[name] = fl
            elif clear:
                self.env.hop.discard(name)
                self.env.flow.pop(name, None)

        if isinstance(stmt, ast.Assign):
            s, h, fl = self._eval(stmt.value)
            for tgt in stmt.targets:
                for name in _targets(tgt):
                    set_name(name, s, h, fl, clear=True)
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            s, h, fl = self._eval(stmt.value)
            for name in _targets(stmt.target):
                set_name(name, s, h, fl, clear=True)
        elif isinstance(stmt, ast.AugAssign):
            s, h, fl = self._eval(stmt.value)
            for name in _targets(stmt.target):
                set_name(name, s, h, fl, clear=False)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            s, h, fl = self._eval(stmt.iter)
            for name in _targets(stmt.target):
                set_name(name, s, h, fl, clear=False)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    s, h, fl = self._eval(item.context_expr)
                    for name in _targets(item.optional_vars):
                        set_name(name, s, h, fl, clear=False)

    # --------------------------------------------------------------- emit
    def _evidence(self, path: str, call: ast.Call) -> str:
        src = self.an.files.get(path, "")
        seg = ast.get_source_segment(src, call) or ""
        return redact_line(" ".join(seg.split()))[:MAX_EVIDENCE]

    def _emit_return_flow(self, meta: tuple, call: ast.Call, flow: _Flow) -> None:
        rule_id, category, cwe, severity, label = meta
        line = getattr(call, "lineno", None)
        key = ("return_flow", self.f.path, line, flow.callee_qual, category)
        if key in self.seen:
            return
        self.seen.add(key)
        conf = "medium" if flow.how == "same_file" else "low"
        desc = (f"Request input returned by {flow.callee_qual} (defined at {flow.callee_path}:"
                f"{flow.callee_line}) flows into this {label} in {self.f.qual} - a cross-function data flow "
                f"the per-function pass cannot see. Confirm the value is attacker-controlled and unsanitised; "
                f"use parameterised queries / argument lists / safe APIs. This is a static over-approximation "
                f"(name-based call resolution) and does not prove exploitability.")
        self.out.append(InterprocFinding(
            rule_id=_ip_rule(rule_id), category=category, cwe=cwe, severity=severity, confidence=conf,
            path=self.f.path, line=line, title=f"Request input reaches a {label} across a function return ({_cat(category)})",
            description=desc, evidence=self._evidence(self.f.path, call),
            callee_qual=flow.callee_qual, callee_path=flow.callee_path, callee_line=flow.callee_line,
            kind="return_flow"))

    def _emit_arg_to_sink(self, call: ast.Call, g: _Func, how: str) -> None:
        site = self.an.sink_site[g.fid]
        meta = site[2] if site else None
        if meta is None:
            # transitive sink without a captured meta; fall back to a generic injection label
            rule_id, category, cwe, severity, label = ("CIA-TAINT-SQLI", "injection", "CWE-74", "high", "injection sink")
        else:
            rule_id, category, cwe, severity, label = meta
        sink_path = site[0] if site else g.path
        sink_line = site[1] if site else g.lineno
        line = getattr(call, "lineno", None)
        key = ("arg_to_sink", self.f.path, line, g.qual, category)
        if key in self.seen:
            return
        self.seen.add(key)
        conf = "medium" if (how == "same_file" and g.path == self.f.path) else "low"
        desc = (f"Request input flows from {self.f.qual} into {g.qual}(), where it reaches a {label} "
                f"at {sink_path}:{sink_line} - a cross-function data flow the per-function pass cannot see. "
                f"Confirm the value is attacker-controlled and unsanitised; use parameterised queries / "
                f"argument lists / safe APIs. This is a static over-approximation (name-based call "
                f"resolution) and does not prove exploitability.")
        self.out.append(InterprocFinding(
            rule_id=_ip_rule(rule_id), category=category, cwe=cwe, severity=severity, confidence=conf,
            path=self.f.path, line=line, title=f"Request input reaches a {label} in a called function ({_cat(category)})",
            description=desc, evidence=self._evidence(self.f.path, call),
            callee_qual=g.qual, callee_path=sink_path, callee_line=sink_line, kind="arg_to_sink"))


def _targets(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        out: list[str] = []
        for e in node.elts:
            out += _targets(e)
        return out
    return []


def _ip_rule(base_rule_id: str) -> str:
    # CIA-TAINT-SQLI -> CIA-TAINT-IP-SQLI
    return base_rule_id.replace("CIA-TAINT-", "CIA-TAINT-IP-", 1)


def _cat(category: str) -> str:
    return category.replace("_", " ")


def analyze_project_taint(files: dict[str, str]) -> list[InterprocFinding]:
    """Interprocedural taint findings for one project's Python ``{rel_path: source}``. Never raises."""
    if not files:
        return []
    try:
        funcs, by_name, by_path_name = _build_funcs(files)
        if not funcs:
            return []
        an = _Analyzer(files, funcs, by_name, by_path_name)
        an.summarize()
        return an.findings()
    except RecursionError:
        return []


__all__ = ["InterprocFinding", "analyze_project_taint"]
