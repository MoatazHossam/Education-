"""Same-file, cross-function data-flow (taint) analysis for Java (roadmap Horizon 1.1).

Java is where the external OWASP Benchmark showed CIA's pattern-only detection near zero — because that
benchmark reaches sinks through variables built earlier, which only data-flow can follow (see
``docs/OWASP_BENCHMARK.md``). This module brings the same cross-function taint CIA already has for Python
(``interproc``) and JS/TS (``taint_js``) to Java, on the project's regex + brace scanner (no Java parser runs).

Sources: the servlet request (``request.getParameter/getHeader/getCookies/getQueryString/...``) and Spring
controller parameters annotated ``@RequestParam`` / ``@PathVariable`` / ``@RequestHeader`` / ``@RequestBody`` /
``@CookieValue`` / ``@ModelAttribute``. Sinks: JDBC (``executeQuery``/``executeUpdate``/``execute``/
``prepareStatement``/``prepareCall``/``addBatch``/JPA ``createQuery``/``createNativeQuery``), command execution
(``Runtime.exec``/``ProcessBuilder``), path (``new File``/``FileInputStream``/``Paths.get``/``Files.*``), SSRF
(``new URL``/``new URI``/``RestTemplate``), dynamic eval (``ScriptEngine.eval``) and reflected XSS
(``response.getWriter().print*/write``).

Honest limits (shared with the other taint engines): same-file only, name-based resolution, flow-insensitive,
heuristic (no parser), not a proof of exploitability. ``Integer.parseInt``/``Long.parseLong``/… are universal
sanitizers; HTML/output encoders (``ESAPI.encoder().encodeForHTML``, ``HtmlUtils.htmlEscape``,
``StringEscapeUtils.escapeHtml4``, …) are **category-specific** — they neutralize the XSS sink only, never
SQL/command/path (see ``_CAT_SANITIZERS``).
Pure and side-effect free: :func:`analyze_java_taint` takes source text and returns a ``SecurityRec`` list.
"""

from __future__ import annotations

import re

from cia.analyzers.base import SecurityRec
from cia.analyzers.common import annotate_blocks, parse_blocks, strip_source
from cia.core.constants import Confidence, Severity, Verification
from cia.core.masking import redact_line
from cia.security.taint_common import (
    _IDENT,
    args_after,
    blank_allowlist_strips,
    blank_sanitizers,
    code_only,
    match_paren,
    split_args,
    split_logical_stmts,
)

MAX_FINDINGS = 50
MAX_ITERATIONS = 8

_SOURCE_RE = re.compile(
    r"\b(?:request|req)\s*\.\s*get(?:Parameter|ParameterValues|ParameterMap|Header|Headers|QueryString|"
    r"Cookies|InputStream|Reader|RequestURI|RequestURL|PathInfo)\b"
)
# Annotations whose annotated method parameter is attacker-controlled.
_SOURCE_ANNOT = re.compile(r"@(?:RequestParam|PathVariable|RequestHeader|RequestBody|CookieValue|ModelAttribute|RequestPart|MatrixVariable)\b")

# meta = (rule_suffix, category, cwe, severity, label)
_SQLI = ("SQLI", "sql_injection", "CWE-89", Severity.HIGH, "SQL query")
_CMDI = ("CMDI", "command_injection", "CWE-78", Severity.HIGH, "OS command")
_PATH = ("PATH", "path_traversal", "CWE-22", Severity.HIGH, "file path")
_SSRF = ("SSRF", "ssrf", "CWE-918", Severity.HIGH, "outbound request")
_CODE = ("CODE", "code_injection", "CWE-95", Severity.CRITICAL, "dynamic code evaluation")
_XSS = ("XSS", "xss", "CWE-79", Severity.MEDIUM, "HTTP response")

_SQL_METHODS = ("executeQuery", "executeUpdate", "execute", "prepareStatement", "prepareCall",
                "addBatch", "createQuery", "createNativeQuery", "createSQLQuery", "nativeQuery",
                # Spring JdbcTemplate (distinctive names, low false-positive risk)
                "queryForObject", "queryForList", "queryForMap", "queryForRowSet", "batchUpdate")
_PATH_CTORS = ("File", "FileInputStream", "FileOutputStream", "FileReader", "FileWriter", "RandomAccessFile")
_FILES_METHODS = ("newInputStream", "newOutputStream", "readAllBytes", "readAllLines", "lines",
                  "newBufferedReader", "newBufferedWriter", "copy", "write", "delete")
_SSRF_CTORS = ("URL", "URI")
_SSRF_METHODS = ("getForObject", "getForEntity", "postForObject", "postForEntity", "exchange", "openStream")
_SANITIZERS = ("Integer.parseInt", "Long.parseLong", "Double.parseDouble", "Float.parseFloat",
               "Boolean.parseBoolean", "Integer.valueOf", "Long.valueOf", "Double.valueOf",
               "Short.parseShort", "Byte.parseByte", "UUID.fromString",
               # numeric coercions: the result is a number (or throws), so it cannot carry an injection payload
               "Integer.parseUnsignedInt", "Long.parseUnsignedLong", "Integer.decode", "Long.decode",
               "NumberUtils.toInt", "NumberUtils.toLong", "NumberUtils.toDouble", "NumberUtils.toFloat",
               "Ints.tryParse", "Longs.tryParse", "Doubles.tryParse")
# Enum coercion: ``SomeEnum.valueOf(x)`` returns one of a fixed set of constants (or throws), so its value is not
# attacker-controlled. Matched as ``<Type>.valueOf(`` for a capitalised type, excluding ``String.valueOf`` (which
# merely stringifies and does not constrain the value). Heuristic: a non-enum ``Foo.valueOf`` returning a raw
# string would be a (rare) false negative.
_ENUM_VALUEOF_RE = re.compile(r"(?<![\w$.])([A-Z][\w$]*)\s*\.\s*valueOf\s*\(")

# Category-specific sanitizers: each neutralizes ONE sink family, not all. An HTML/output encoder stops
# reflected XSS but does nothing against SQL/command/path injection, so it must be blanked only for the XSS
# sink — blanking it everywhere would turn genuinely vulnerable SQLi/CMDi cases (which may HTML-encode an
# unrelated error message) into false negatives. Matched as a method on any receiver
# (``ESAPI.encoder().encodeForHTML(..)``, ``HtmlUtils.htmlEscape(..)``, ``StringEscapeUtils.escapeHtml4(..)``).
_XSS_SANITIZERS = ("encodeForHTML", "encodeForHTMLAttribute", "encodeForJavaScript", "encodeForCSS",
                   "encodeForXML", "encodeForXMLAttribute", "htmlEscape",
                   "escapeHtml", "escapeHtml3", "escapeHtml4", "escapeEcmaScript", "escapeXml",
                   "escapeXml10", "escapeXml11")
# category (meta[1]) -> sanitizers that neutralize that sink only.
_CAT_SANITIZERS: dict[str, tuple[str, ...]] = {"xss": _XSS_SANITIZERS}


def _blank_sanitizers(expr: str) -> str:
    # enum coercion: blank `<Type>.valueOf(...)` and its args, but never `String.valueOf` (which does not constrain)
    pos = 0
    while True:
        m = _ENUM_VALUEOF_RE.search(expr, pos)
        if not m:
            break
        if m.group(1) == "String":
            pos = m.end()
            continue
        end = match_paren(expr, m.end() - 1)
        expr = expr[: m.start()] + " " * (end - m.start()) + expr[end:]
        pos = end
    # allow_receiver so a package qualifier (java.lang.Integer.parseInt, ...math.NumberUtils.toInt) still matches
    return blank_sanitizers(expr, _SANITIZERS, allow_receiver=True)


def _java_params(params: str | None) -> tuple[list[str], set[str]]:
    """Java params ``Type name`` — the name is the LAST identifier. Returns (names, source_annotated_names)."""
    if not params:
        return [], set()
    names: list[str] = []
    sources: set[str] = set()
    for raw in split_args(params):
        p = raw.strip()
        if not p:
            continue
        annotated = bool(_SOURCE_ANNOT.search(p))
        p = re.sub(r"@\w+\s*(?:\([^)]*\))?", " ", p)      # drop annotations
        p = re.sub(r"<[^<>]*(?:<[^<>]*>[^<>]*)*>", " ", p)  # drop generics
        p = p.replace("[]", " ").replace("...", " ").replace("final", " ")
        idents = re.findall(_IDENT, p)
        if not idents:
            continue
        name = idents[-1]
        names.append(name)
        if annotated:
            sources.add(name)
    return names, sources


class _Func:
    __slots__ = ("name", "params", "src_params", "body", "line")

    def __init__(self, name, params, src_params, body, line):
        self.name = name
        self.params = params
        self.src_params = src_params
        self.body = body
        self.line = line


def _build_funcs(code_nostr: str, code_str: str) -> list[_Func]:
    blocks = parse_blocks(code_nostr)
    annotate_blocks(code_nostr, blocks)
    funcs: list[_Func] = []
    for b in blocks:
        if b.kind not in ("function", "lambda"):
            continue
        name = b.name or f"<anon@{b.open}>"
        params, srcs = _java_params(b.params)
        body = code_str[b.open + 1 : b.close] if b.close > b.open else code_str[b.open + 1 :]
        funcs.append(_Func(name, params, srcs, body, code_nostr.count("\n", 0, b.open) + 1))
    return funcs


def java_sinks_on(line: str, func: object = None) -> list[tuple]:
    """Return (meta, danger_arg_text) for every Java injection sink call on ``line``. Pure; reused by the
    same-file engine and the project-level (cross-file) engine. ``func`` is accepted (and ignored) so this
    matches the project engine's ``sinks_on(line, func)`` calling convention — Java sinks are self-describing,
    unlike JS where the sink set depends on the file's ``child_process`` imports."""
    results: list[tuple] = []

    def emit(meta, m, idx=0):
        args = split_args(args_after(line, m.end() - 1))
        if not args:
            return
        if idx == -1:
            results.append((meta, args[-1]))
        elif 0 <= idx < len(args):
            results.append((meta, args[idx]))

    def emit_all(meta, m):  # any argument tainted matters (e.g. ProcessBuilder command parts)
        inner = args_after(line, m.end() - 1)
        if inner.strip():
            results.append((meta, inner))

    for meth in _SQL_METHODS:
        for m in re.finditer(r"\.\s*" + meth + r"\s*\(", line):
            emit(_SQLI, m)
    for m in re.finditer(r"\.\s*exec\s*\(", line):            # Runtime.getRuntime().exec(cmd) / exec(cmd[], env[])
        emit_all(_CMDI, m)
    for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?ProcessBuilder\s*\(", line):
        emit_all(_CMDI, m)
    for m in re.finditer(r"\.\s*command\s*\(", line):         # ProcessBuilder.command(...)
        emit_all(_CMDI, m)
    for ctor in _PATH_CTORS:
        for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?" + ctor + r"\s*\(", line):
            emit(_PATH, m)
    for m in re.finditer(r"\bPaths\s*\.\s*get\s*\(", line):
        emit(_PATH, m)
    for meth in _FILES_METHODS:
        for m in re.finditer(r"\bFiles\s*\.\s*" + meth + r"\s*\(", line):
            emit(_PATH, m)
    for ctor in _SSRF_CTORS:
        for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?" + ctor + r"\s*\(", line):
            emit(_SSRF, m)
    for meth in _SSRF_METHODS:
        for m in re.finditer(r"\.\s*" + meth + r"\s*\(", line):
            emit(_SSRF, m)
    for m in re.finditer(r"\.\s*eval\s*\(", line):            # ScriptEngine.eval(...)
        emit(_CODE, m)
    for m in re.finditer(r"getWriter\s*\(\s*\)\s*\.\s*(?:print|println|write|format|append)\s*\(", line):
        emit(_XSS, m)
    return results


class _Analyzer:
    def __init__(self, code_str: str, code_nostr: str) -> None:
        self.funcs = _build_funcs(code_nostr, code_str)
        self.by_name: dict[str, _Func] = {}
        for f in self.funcs:
            self.by_name.setdefault(f.name, f)
        self.sink_params: dict[str, set[str]] = {f.name: set() for f in self.funcs}
        self.returns_source: dict[str, bool] = {f.name: False for f in self.funcs}
        self.returns_params: dict[str, set[str]] = {f.name: set() for f in self.funcs}
        self.family: dict[str, tuple] = {}

    def _sinks_on(self, line: str):
        return java_sinks_on(line)

    def _expr_tainted(self, expr: str, tainted: set[str], category: str | None = None,
                      safe_for: dict[str, set[str]] | None = None) -> bool:
        if not expr:
            return False
        expr = blank_allowlist_strips(expr, "c")  # strip "x.replaceAll('[^..]','')" on the raw text first
        expr = _blank_sanitizers(code_only(expr))
        if category and category in _CAT_SANITIZERS:
            expr = blank_sanitizers(expr, _CAT_SANITIZERS[category], allow_receiver=True)
        if _SOURCE_RE.search(expr):
            return True
        for v in tainted:
            if safe_for and category and category in safe_for.get(v, ()):
                continue  # v was neutralized for this sink category (e.g. HTML-encoded before an XSS sink)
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
                for idx, arg in enumerate(split_args(args_after(expr, m.end() - 1))):
                    if idx < len(callee.params) and callee.params[idx] in rp and \
                            self._expr_tainted(arg, tainted, category, safe_for):
                        return True
        return False

    def _run(self, func: _Func, seed: set[str], emit: list | None, with_sources: bool):
        tainted = set(seed)
        safe_for: dict[str, set[str]] = {}  # var -> sink categories it has been neutralized for
        if with_sources:
            tainted |= func.src_params
        hit_sink = ret_tainted = False
        for loff, stmt in split_logical_stmts(func.body):  # logical statements may span physical lines
            line_no = func.line + loff
            evidence = stmt[:200]
            for meta, danger in self._sinks_on(stmt):
                if self._expr_tainted(danger, tainted, category=meta[1], safe_for=safe_for):
                    hit_sink = True
                    if emit is not None and len(emit) < MAX_FINDINGS:
                        emit.append(("same", meta, line_no, evidence))
            rm = re.search(r"\breturn\b(.*)", stmt)
            if rm and self._expr_tainted(rm.group(1), tainted):  # return flow is category-agnostic (conservative)
                ret_tainted = True
            for m in re.finditer(r"\b(" + _IDENT + r")\s*\(", stmt):
                fn = m.group(1)
                callee = self.by_name.get(fn)
                if callee is None or callee is func or not self.sink_params.get(fn):
                    continue
                sp = self.sink_params[fn]
                for idx, arg in enumerate(split_args(args_after(stmt, m.end() - 1))):
                    if idx < len(callee.params) and callee.params[idx] in sp and self._expr_tainted(arg, tainted):
                        hit_sink = True
                        if emit is not None and len(emit) < MAX_FINDINGS:
                            emit.append(("cross", fn, line_no, evidence))
            am = re.search(r"(?:final\s+)?[\w.$<>\[\]]+\s+(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt) or \
                re.search(r"(?<![=!<>+\-*/%&|^])\b(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt)
            if am:
                name, rhs = am.group(1), am.group(2)
                if self._expr_tainted(rhs, tainted):
                    # tainted overall, but record the sink categories the RHS has been neutralized for
                    sf = {c for c in _CAT_SANITIZERS
                          if not self._expr_tainted(rhs, tainted, category=c, safe_for=safe_for)}
                    tainted.add(name)
                    if sf:
                        safe_for[name] = sf
                    else:
                        safe_for.pop(name, None)
                else:
                    tainted.discard(name)
                    safe_for.pop(name, None)
        return hit_sink, ret_tainted

    def compute_summaries(self) -> None:
        for _ in range(MAX_ITERATIONS):
            changed = False
            for f in self.funcs:
                _, rsrc = self._run(f, set(), None, with_sources=True)
                if rsrc and not self.returns_source[f.name]:
                    self.returns_source[f.name] = True
                    changed = True
                for p in f.params:
                    hit, ret_t = self._run(f, {p}, None, with_sources=False)
                    if hit and p not in self.sink_params[f.name]:
                        self.sink_params[f.name].add(p)
                        changed = True
                    if ret_t and p not in self.returns_params[f.name]:
                        self.returns_params[f.name].add(p)
                        changed = True
            if not changed:
                break
        pending: dict[str, str] = {}
        for f in self.funcs:
            if not self.sink_params.get(f.name):
                continue
            direct = cross_to = None
            for p in f.params:
                emit: list = []
                self._run(f, {p}, emit, with_sources=False)
                direct = next((it[1] for it in emit if it[0] == "same"), None)
                if direct is not None:
                    break
                cross_to = cross_to or next((it[1] for it in emit if it[0] == "cross"), None)
            if direct is not None:
                self.family[f.name] = direct
            elif cross_to is not None:
                pending[f.name] = cross_to
        for _ in range(MAX_ITERATIONS):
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
            self._run(f, set(), emit, with_sources=True)
            for item in emit:
                if item[0] == "same":
                    rec = _record_same(item[1], item[2], item[3])
                else:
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
        rule_id=f"CIA-TAINT-JAVA-{suffix}", category=category, finding_class="vulnerability", severity=severity,
        confidence=Confidence.MEDIUM, verification=Verification.POTENTIAL,
        title=f"Request input may reach a {label} ({category.replace('_', ' ')})",
        line=line,
        description=("A value derived from request input (request.get*/a @RequestParam-style parameter) flows "
                     f"into this {label} within one method (same-file data-flow evidence). Confirm the input is "
                     "attacker-controlled and unsanitised; use parameterised queries / ProcessBuilder argument "
                     "lists / validated paths. Heuristic (no Java parser); not a whole-program proof."),
        evidence=ev,
        remediation="Use PreparedStatement parameters, pass command arguments as a list (no shell), "
        "canonicalise and allow-list file paths and URLs, and encode output for its context.",
        cwe=cwe, scanner="cia", metadata={"analysis": "java_taint", "basis": "data_flow", "flow_kind": "same_function"},
    )


def _record_cross(meta: tuple, callee: "_Func | None", callee_name: str, line: int, evidence: str) -> SecurityRec:
    suffix, category, cwe, severity, label = meta
    ev = redact_line(" ".join(evidence.split()))[:240]
    where = f" (defined at line {callee.line})" if callee else ""
    return SecurityRec(
        rule_id=f"CIA-TAINT-JAVA-IP-{suffix}", category=category, finding_class="vulnerability", severity=severity,
        confidence=Confidence.LOW, verification=Verification.POTENTIAL,
        title=f"Request input reaches a {label} across a method call ({category.replace('_', ' ')})",
        line=line,
        description=(f"Request input is passed into `{callee_name}()`{where} at a parameter that reaches a "
                     f"{label} inside it (cross-function, same-file data-flow evidence). Name-based resolution, "
                     "heuristic (no Java parser); confirm the call target and that the input is unsanitised."),
        evidence=ev,
        remediation="Validate/encode at the boundary, and inside the helper use PreparedStatement parameters, "
        "argument lists without a shell, or allow-listed paths/URLs.",
        cwe=cwe, scanner="cia", metadata={"analysis": "java_taint", "basis": "cross_function_data_flow",
                                          "flow_kind": "argument_to_sink", "callee": callee_name},
    )


def analyze_java_taint(source: str) -> list[SecurityRec]:
    """Return same-file (intra + cross-function) taint findings for Java ``source``. Never raises."""
    try:
        code_str, code_nostr = strip_source(source, "c")  # Java shares the C/Java string+comment family
        an = _Analyzer(code_str, code_nostr)
        if not an.funcs:
            return []
        an.compute_summaries()
        return an.findings()
    except Exception:  # noqa: BLE001 - analysis must never break a scan
        return []
