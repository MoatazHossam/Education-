"""Project-level, **cross-file** data-flow (taint) analysis.

The per-file engines (``taint_js``, ``taint_java``, ``taint_csharp``) follow a value across functions *within one
file*. This
module follows it **across files**: request input read in one file that is passed into a function/method defined
in *another* file which reaches an injection sink is reported — the shape that dominates real codebases (and the
OWASP Benchmark, where the sink lives in a shared helper class).

It mirrors Python's ``cia.security.interproc``: two read-only passes, name-based call resolution (a call is
resolved to a definition in the *same file*, else to the *unique* project-wide definition of that name;
genuinely ambiguous names are skipped, trading recall for precision), a summary fixpoint
(``sink_params`` / ``returns_source`` / ``returns_params``), then finding generation. It reports only flows that
**cross a file boundary** — same-file flows are already covered per-file in ``scan_text`` — so it does not
duplicate them.

Honest limits: name-based resolution only (no type/overload resolution, no dynamic dispatch); flow-insensitive;
heuristic (no language parser); not a proof of exploitability. Cross-file findings are low confidence and name
the callee's file and line.

Pure and side-effect free: :func:`analyze_java_project` takes ``{rel_path: source}`` and returns findings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from cia.core.constants import Confidence, Verification
from cia.core.masking import redact_line
from cia.security.taint_common import (
    _IDENT,
    args_after,
    blank_allowlist_strips,
    blank_sanitizers,
    code_only,
    split_args,
    split_logical_stmts,
)

MAX_FINDINGS = 200
MAX_ITERATIONS = 6


@dataclass
class ProjectTaintFinding:
    """One cross-file taint finding. ``path``/``line`` point at the caller side (where the input flows out)."""

    rule_id: str
    category: str
    cwe: str
    severity: str
    title: str
    description: str
    remediation: str
    evidence: str
    path: str
    line: int
    confidence: str = Confidence.LOW
    verification: str = Verification.POTENTIAL
    metadata: dict = field(default_factory=dict)


@dataclass
class _PFunc:
    name: str
    params: list[str]
    src_params: set[str]
    body: str
    path: str
    line: int
    idx: int = -1  # stable id within the project


@dataclass
class _Spec:
    """Per-language policy the cross-file engine needs."""

    strip_family: str
    build_funcs: object       # (code_nostr, code_str) -> list of objects with .name/.params/.src_params/.body/.line
    sinks_on: object          # (line, func) -> list[(meta, danger_arg)]; func gives per-file context (JS child_process)
    source_re: object         # compiled regex
    blank_sanitizers: object  # (expr) -> expr  (universal sanitizers for this language)
    rule_prefix: str
    analysis: str
    src_params_of: object = None  # (func) -> set[str]; None => func.src_params or empty
    cat_sanitizers: dict = field(default_factory=dict)  # category -> sanitizers that neutralize that sink only
    code_only: object = code_only  # (expr) -> expr; blanks string text but keeps interpolation holes (C# overrides)


class _Project:
    def __init__(self, files: dict[str, str], spec: _Spec) -> None:
        from cia.analyzers.common import strip_source

        self.spec = spec
        self.funcs: list[_PFunc] = []
        self.by_name: dict[str, list[_PFunc]] = {}
        for path in sorted(files):
            try:
                code_str, code_nostr = strip_source(files[path] or "", spec.strip_family)
            except Exception:  # noqa: BLE001
                continue
            for f in spec.build_funcs(code_nostr, code_str):
                srcp = set(getattr(f, "src_params", None) or set())
                pf = _PFunc(f.name, list(f.params), srcp, f.body, path, f.line, idx=len(self.funcs))
                self.funcs.append(pf)
                self.by_name.setdefault(pf.name, []).append(pf)
        n = len(self.funcs)
        self.sink_params: list[set[str]] = [set() for _ in range(n)]
        self.returns_source: list[bool] = [False] * n
        self.returns_params: list[set[str]] = [set() for _ in range(n)]
        self.family: list[tuple | None] = [None] * n

    def resolve(self, name: str, caller: _PFunc) -> _PFunc | None:
        cands = self.by_name.get(name)
        if not cands:
            return None
        same = [c for c in cands if c.path == caller.path]
        if same:
            return same[0]
        return cands[0] if len(cands) == 1 else None

    def _expr_tainted(self, expr: str, tainted: set[str], caller: _PFunc, category: str | None = None,
                      safe_for: dict[str, set[str]] | None = None) -> bool:
        if not expr:
            return False
        expr = blank_allowlist_strips(expr, self.spec.strip_family)  # allow-list strip on the raw text first
        expr = self.spec.blank_sanitizers(self.spec.code_only(expr))
        if category and category in self.spec.cat_sanitizers:
            expr = blank_sanitizers(expr, self.spec.cat_sanitizers[category], allow_receiver=True)
        if self.spec.source_re.search(expr):
            return True
        for v in tainted:
            if safe_for and category and category in safe_for.get(v, ()):
                continue  # v was neutralized for this sink category (e.g. HTML-encoded before an XSS sink)
            if re.search(r"(?<![\w$])" + re.escape(v) + r"(?![\w$])", expr):
                return True
        for m in re.finditer(r"\b(" + _IDENT + r")\s*\(", expr):
            callee = self.resolve(m.group(1), caller)
            if callee is None:
                continue
            if self.returns_source[callee.idx]:
                return True
            rp = self.returns_params[callee.idx]
            if rp:
                for i, arg in enumerate(split_args(args_after(expr, m.end() - 1))):
                    if i < len(callee.params) and callee.params[i] in rp and \
                            self._expr_tainted(arg, tainted, caller, category, safe_for):
                        return True
        return False

    def _run(self, func: _PFunc, seed: set[str], emit: list | None, with_sources: bool):
        tainted = set(seed)
        safe_for: dict[str, set[str]] = {}  # var -> sink categories it has been neutralized for
        if with_sources:
            tainted |= func.src_params
        hit = ret = False
        for loff, stmt in split_logical_stmts(func.body):  # logical statements may span physical lines
            line_no = func.line + loff
            evidence = stmt[:200]
            for meta, danger in self.spec.sinks_on(stmt, func):
                if self._expr_tainted(danger, tainted, func, category=meta[1], safe_for=safe_for):
                    hit = True
                    if emit is not None and len(emit) < MAX_FINDINGS:
                        emit.append(("same", meta, line_no, evidence, func))
            rm = re.search(r"\breturn\b(.*)", stmt)
            if rm and self._expr_tainted(rm.group(1), tainted, func):  # return flow is category-agnostic
                ret = True
            for m in re.finditer(r"\b(" + _IDENT + r")\s*\(", stmt):
                callee = self.resolve(m.group(1), func)
                if callee is None or callee.idx == func.idx or not self.sink_params[callee.idx]:
                    continue
                sp = self.sink_params[callee.idx]
                for i, arg in enumerate(split_args(args_after(stmt, m.end() - 1))):
                    if i < len(callee.params) and callee.params[i] in sp and self._expr_tainted(arg, tainted, func):
                        hit = True
                        if emit is not None and len(emit) < MAX_FINDINGS:
                            emit.append(("cross", callee, line_no, evidence, func))
            am = re.search(r"(?:final\s+)?[\w.$<>\[\]]+\s+(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt) or \
                re.search(r"(?:const|let|var)\s+(" + _IDENT + r")\s*(?::[^=;]+?)?=\s*(?!=)(.+)$", stmt) or \
                re.search(r"(?<![=!<>+\-*/%&|^])\b(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt)
            if am:
                name, rhs = am.group(1), am.group(2)
                if self._expr_tainted(rhs, tainted, func):
                    sf = {c for c in self.spec.cat_sanitizers
                          if not self._expr_tainted(rhs, tainted, func, category=c, safe_for=safe_for)}
                    tainted.add(name)
                    if sf:
                        safe_for[name] = sf
                    else:
                        safe_for.pop(name, None)
                else:
                    tainted.discard(name)
                    safe_for.pop(name, None)
        return hit, ret

    def compute_summaries(self) -> None:
        for _ in range(MAX_ITERATIONS):
            changed = False
            for f in self.funcs:
                _, rsrc = self._run(f, set(), None, with_sources=True)
                if rsrc and not self.returns_source[f.idx]:
                    self.returns_source[f.idx] = True
                    changed = True
                for p in f.params:
                    h, rt = self._run(f, {p}, None, with_sources=False)
                    if h and p not in self.sink_params[f.idx]:
                        self.sink_params[f.idx].add(p)
                        changed = True
                    if rt and p not in self.returns_params[f.idx]:
                        self.returns_params[f.idx].add(p)
                        changed = True
            if not changed:
                break
        # resolve each sink-reaching function's family (for the record's category)
        pending: dict[int, int] = {}
        for f in self.funcs:
            if not self.sink_params[f.idx]:
                continue
            direct = cross_to = None
            for p in f.params:
                emit: list = []
                self._run(f, {p}, emit, with_sources=False)
                direct = next((it[1] for it in emit if it[0] == "same"), None)
                if direct is not None:
                    break
                cross_to = cross_to or next((it[1].idx for it in emit if it[0] == "cross"), None)
            if direct is not None:
                self.family[f.idx] = direct
            elif cross_to is not None:
                pending[f.idx] = cross_to
        for _ in range(MAX_ITERATIONS):
            progressed = False
            for fi, ci in list(pending.items()):
                if self.family[ci] is not None:
                    self.family[fi] = self.family[ci]
                    del pending[fi]
                    progressed = True
            if not progressed:
                break

    def findings(self) -> list[ProjectTaintFinding]:
        out: list[ProjectTaintFinding] = []
        seen: set[tuple] = set()
        for f in self.funcs:
            emit: list = []
            self._run(f, set(), emit, with_sources=True)
            for kind, payload, line_no, evidence, caller in emit:
                if kind != "cross":
                    continue  # same-file flows are reported per-file in scan_text; avoid duplicates
                callee: _PFunc = payload
                if callee.path == caller.path:
                    continue  # same-file: already covered per-file
                fam = self.family[callee.idx]
                if fam is None:
                    continue
                rec = _record(self.spec, fam, caller.path, line_no, evidence, callee)
                key = (rec.path, rec.line, rec.category)
                if key in seen:
                    continue
                seen.add(key)
                out.append(rec)
                if len(out) >= MAX_FINDINGS:
                    return out
        return out


def _record(spec: _Spec, meta: tuple, path: str, line: int, evidence: str, callee: _PFunc) -> ProjectTaintFinding:
    suffix, category, cwe, severity, label = meta
    ev = redact_line(" ".join(evidence.split()))[:240]
    callee_file = callee.path.rsplit("/", 1)[-1]
    return ProjectTaintFinding(
        rule_id=f"{spec.rule_prefix}{suffix}", category=category, cwe=cwe, severity=severity,
        title=f"Request input reaches a {label} across files ({category.replace('_', ' ')})",
        description=(f"Request input is passed into `{callee.name}()` (defined in {callee_file} line {callee.line}) "
                     f"at a parameter that reaches a {label} inside it — a cross-file data-flow. Name-based "
                     "resolution, heuristic (no parser); confirm the call target and that the input is unsanitised."),
        remediation="Validate/encode at the boundary, and in the callee use parameterised queries, argument "
        "lists without a shell, or allow-listed paths/URLs.",
        evidence=ev, path=path, line=line,
        metadata={"analysis": spec.analysis, "basis": "cross_file_data_flow", "flow_kind": "cross_file_argument_to_sink",
                  "callee": callee.name, "callee_path": callee.path, "callee_line": callee.line},
    )


def _run_project(files: dict[str, str], spec: _Spec) -> list[ProjectTaintFinding]:
    try:
        proj = _Project(files, spec)
        if not proj.funcs:
            return []
        proj.compute_summaries()
        return proj.findings()
    except Exception:  # noqa: BLE001 - analysis must never break the pipeline
        return []


def analyze_java_project(files: dict[str, str]) -> list[ProjectTaintFinding]:
    """Cross-file Java taint. ``files`` maps rel_path -> source for one project's .java files."""
    from cia.security import taint_java as tj

    spec = _Spec(
        strip_family="c", build_funcs=tj._build_funcs, sinks_on=tj.java_sinks_on,
        source_re=tj._SOURCE_RE, blank_sanitizers=tj._blank_sanitizers,
        rule_prefix="CIA-TAINT-JAVA-XF-", analysis="java_taint", cat_sanitizers=tj._CAT_SANITIZERS,
    )
    return _run_project(files, spec)


def analyze_csharp_project(files: dict[str, str]) -> list[ProjectTaintFinding]:
    """Cross-file C# taint. ``files`` maps rel_path -> source for one project's .cs files. Uses the C#-aware
    ``code_only_cs`` so a value inside an interpolated string (``$"... {x}"``) is still followed across files."""
    from cia.security import taint_csharp as tc

    spec = _Spec(
        strip_family="cs", build_funcs=tc._build_funcs, sinks_on=tc.csharp_sinks_on,
        source_re=tc._SOURCE_RE, blank_sanitizers=tc._blank_sanitizers,
        rule_prefix="CIA-TAINT-CSHARP-XF-", analysis="csharp_taint", cat_sanitizers=tc._CAT_SANITIZERS,
        code_only=tc.code_only_cs,
    )
    return _run_project(files, spec)


def analyze_js_project(files: dict[str, str]) -> list[ProjectTaintFinding]:
    """Cross-file JS/TS taint. ``files`` maps rel_path -> source for one project's .js/.ts files (analysed
    together so a value can cross a .js <-> .ts boundary).

    Unlike Java, a JS command sink (``exec``/``execSync``) is only a sink when the owning file binds that name
    from ``child_process``. The engine's ``sinks_on`` is therefore a closure over a per-file ``child_process``
    name map, keyed by the callee function's path — so a helper's ``exec(cmd)`` counts as a sink only when the
    helper's *own* file imports ``exec`` from ``child_process``.
    """
    from cia.analyzers.common import strip_source
    from cia.security import taint_js as tjs

    cp_by_path: dict[str, tuple[set[str], set[str]]] = {}
    for path, src in files.items():
        try:
            code_str, _ = strip_source(src or "", "js")
        except Exception:  # noqa: BLE001
            code_str = ""
        cp_by_path[path] = tjs._child_process_names(code_str)

    def js_sinks_on(line: str, func: object = None) -> list[tuple]:
        bare, ns = cp_by_path.get(getattr(func, "path", None), (set(), set()))
        return tjs.js_sinks_on(line, bare, ns)

    spec = _Spec(
        strip_family="js", build_funcs=tjs._build_funcs, sinks_on=js_sinks_on,
        source_re=tjs._SOURCE_RE, blank_sanitizers=tjs._blank_sanitizers,
        rule_prefix="CIA-TAINT-JS-XF-", analysis="js_taint",
    )
    return _run_project(files, spec)
