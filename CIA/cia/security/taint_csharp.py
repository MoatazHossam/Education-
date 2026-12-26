"""Same-file, cross-function data-flow (taint) analysis for C# / .NET (roadmap: C# taint).

C# is the core of the Microsoft/.NET world (and of D365 F&O extensions), yet CIA had pattern-only C#
detection. This module brings the same cross-function taint CIA already has for Python (``interproc``),
JS/TS (``taint_js``) and Java (``taint_java``) to C#, on the project's regex + brace scanner (no Roslyn/C#
parser runs). It closely mirrors ``taint_java`` — C# is the nearest language syntactically.

Sources: the ASP.NET request (``Request.QueryString/Form/Params/Cookies/Headers/...``, ``Request["x"]``,
``HttpContext.Request``) and ASP.NET Core controller parameters annotated ``[FromQuery]`` / ``[FromRoute]`` /
``[FromBody]`` / ``[FromForm]`` / ``[FromHeader]`` (plus ``Console.ReadLine``). Sinks: ADO.NET/Dapper/EF-Core
**raw** SQL (``new SqlCommand``/``cmd.CommandText=``/Dapper ``Query``/``Execute``/EF ``FromSqlRaw``/
``ExecuteSqlRaw``), command execution (``Process.Start``/``ProcessStartInfo``/``psi.Arguments=``), path
(``new FileStream``/``File.*``/``Directory.*``), SSRF (``new Uri``/``WebRequest.Create``/``HttpClient.*Async``/
``WebClient.Download*``) and reflected XSS (``Response.Write``/``Html.Raw``/``new HtmlString``).

Honest limits (shared with the other taint engines): same-file only, name-based resolution, flow-insensitive,
heuristic (no C# parser), not a proof of exploitability. ``int.Parse``/``Convert.ToInt32``/``Enum.Parse``/…
are universal sanitizers; HTML encoders (``HttpUtility.HtmlEncode``, ``WebUtility.HtmlEncode``,
``HtmlEncoder.Default.Encode``, …) are **category-specific** — they neutralize the XSS sink only, never
SQL/command/path (see ``_CAT_SANITIZERS``). EF Core's *safe* parameterizing APIs (``FromSqlInterpolated`` /
``FromSql`` / ``ExecuteSqlInterpolated``) are deliberately **not** sinks; only the ``*Raw`` variants are.
Expression-bodied members (``=> expr`` without a brace body) are not analysed (no block).

Pure and side-effect free: :func:`analyze_csharp_taint` takes source text and returns a ``SecurityRec`` list.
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
    split_args,
    split_logical_stmts,
)

MAX_FINDINGS = 50
MAX_ITERATIONS = 8

# Request-derived input. ``Request.QueryString``/``Form``/``Params``/``Cookies``/``Headers``/...,
# ``Request["id"]`` indexer, ``HttpContext.Request``, and ``Console.ReadLine()``.
_SOURCE_RE = re.compile(
    r"\b(?:Request|request)\s*\.\s*(?:QueryString|Form|Params|Cookies|Headers|ServerVariables|Url|UrlReferrer|"
    r"UserAgent|RawUrl|UserHostAddress|InputStream|Files|Query|Body|ContentType|Path)\b"
    r"|\b(?:Request|request)\s*\["
    r"|\bHttpContext\s*\.\s*Request\b"
    r"|\bConsole\s*\.\s*ReadLine\b"
)
# Attributes whose annotated action parameter is attacker-controlled (ASP.NET Core model binding).
_SOURCE_ANNOT = re.compile(r"\[\s*(?:FromQuery|FromRoute|FromBody|FromForm|FromHeader)\b")

# meta = (rule_suffix, category, cwe, severity, label)
_SQLI = ("SQLI", "sql_injection", "CWE-89", Severity.HIGH, "SQL query")
_CMDI = ("CMDI", "command_injection", "CWE-78", Severity.HIGH, "OS command")
_PATH = ("PATH", "path_traversal", "CWE-22", Severity.HIGH, "file path")
_SSRF = ("SSRF", "ssrf", "CWE-918", Severity.HIGH, "outbound request")
_XSS = ("XSS", "xss", "CWE-79", Severity.MEDIUM, "HTTP response")
_DESER = ("DESER", "deserialization", "CWE-502", Severity.HIGH, "type-building deserializer")

# ADO.NET / Dapper / EF-Core raw SQL executors (methods carrying the SQL text as their first argument).
_SQL_METHODS = (
    # Dapper (extension methods on a connection)
    "Query", "QueryAsync", "QueryFirst", "QueryFirstAsync", "QueryFirstOrDefault", "QueryFirstOrDefaultAsync",
    "QuerySingle", "QuerySingleAsync", "QuerySingleOrDefault", "QuerySingleOrDefaultAsync", "QueryMultiple",
    "QueryMultipleAsync", "Execute", "ExecuteAsync", "ExecuteScalar", "ExecuteReader",
    # EF Core RAW (the parameterizing FromSql/FromSqlInterpolated/ExecuteSqlInterpolated are intentionally omitted)
    "FromSqlRaw", "ExecuteSqlRaw", "ExecuteSqlRawAsync", "FromSqlRawAsync",
)
# SQL command constructors whose first argument is the SQL text.
_SQL_CTORS = ("SqlCommand", "OleDbCommand", "OdbcCommand", "MySqlCommand", "NpgsqlCommand", "SqliteCommand",
              "SQLiteCommand", "OracleCommand", "SqlDataAdapter")
_PATH_CTORS = ("FileStream", "StreamReader", "StreamWriter", "FileInfo")
_FILE_METHODS = ("ReadAllText", "ReadAllBytes", "ReadAllLines", "WriteAllText", "WriteAllBytes", "WriteAllLines",
                 "AppendAllText", "AppendAllLines", "Open", "OpenRead", "OpenWrite", "OpenText", "Create",
                 "CreateText", "Delete", "Copy", "Move")
_DIR_METHODS = ("CreateDirectory", "Delete", "GetFiles", "GetDirectories", "EnumerateFiles", "EnumerateDirectories",
                "Move")
_SSRF_CTORS = ("Uri", "HttpRequestMessage")
_SSRF_METHODS = ("GetAsync", "GetStringAsync", "GetByteArrayAsync", "GetStreamAsync", "PostAsync", "PutAsync",
                 "DeleteAsync", "PatchAsync", "SendAsync", "DownloadString", "DownloadStringAsync", "DownloadData",
                 "DownloadDataAsync", "DownloadFile", "DownloadFileAsync", "OpenReadAsync")
# Native .NET formatters that instantiate arbitrary types from the payload (the classic RCE gadget surface).
# Treated as a taint sink only when request data reaches the deserialized stream/string AND a dangerous formatter
# is named in the same statement (so safe typed deserializers like JsonSerializer/XmlSerializer never match). The
# *mere use* of these (regardless of data-flow) is already flagged by the pattern rule CIA-SEC-DESER-DOTNET;
# this engine upgrades the request-data-reaches-it case to a data-flow finding. Deserializers whose safety depends
# on configuration (JavaScriptSerializer with a type resolver, Json.NET with TypeNameHandling) stay pattern-only.
_DESER_TYPES = ("BinaryFormatter", "SoapFormatter", "NetDataContractSerializer", "LosFormatter", "ObjectStateFormatter")
_DESER_METHODS = ("Deserialize", "UnsafeDeserialize", "DeserializeMethodResponse", "ReadObject")
# Universal sanitizers: the result is a number/enum/guid/bool (or an exception), so it cannot carry a payload.
_SANITIZERS = (
    "int.Parse", "Int32.Parse", "int.TryParse", "Int32.TryParse", "long.Parse", "Int64.Parse",
    "long.TryParse", "Int64.TryParse", "short.Parse", "Int16.Parse", "byte.Parse", "Byte.Parse",
    "uint.Parse", "UInt32.Parse", "ulong.Parse", "UInt64.Parse",
    "double.Parse", "Double.Parse", "float.Parse", "Single.Parse", "decimal.Parse", "Decimal.Parse",
    "double.TryParse", "decimal.TryParse", "bool.Parse", "Boolean.Parse", "bool.TryParse",
    "Convert.ToInt32", "Convert.ToInt64", "Convert.ToInt16", "Convert.ToUInt32", "Convert.ToByte",
    "Convert.ToDouble", "Convert.ToDecimal", "Convert.ToSingle", "Convert.ToBoolean",
    "Guid.Parse", "Guid.TryParse", "Enum.Parse", "Enum.TryParse",
)
# Category-specific sanitizers: HTML/output encoders neutralize reflected XSS ONLY, never SQL/command/path.
_XSS_SANITIZERS = ("HtmlEncode", "HtmlAttributeEncode", "JavaScriptStringEncode", "JavaScriptEncode",
                   "HtmlEncoder", "Encode")
_CAT_SANITIZERS: dict[str, tuple[str, ...]] = {"xss": _XSS_SANITIZERS}


def code_only_cs(expr: str) -> str:
    """Blank C# string-literal text but KEEP ``{expr}`` interpolation holes from ``$"..."`` / ``$@"..."``.

    This is the C# counterpart of :func:`taint_common.code_only` (which keeps only JS ``${...}``). It is the
    key to C# recall: ``$"SELECT ... {userInput}"`` is the dominant C# SQLi shape, with the tainted value
    *inside* the string. Handles verbatim strings (``@"..."`` where ``""`` is an escaped quote), interpolated
    and interpolated-verbatim strings, char literals and plain strings. Length-preserving (blanked -> spaces)
    so offsets stay aligned. Format/alignment suffixes inside a hole (``{v:N2}``/``{v,10}``) are left as-is.
    """
    out: list[str] = []
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        verbatim = interp = False
        prefix = 0
        if expr.startswith('$@"', i) or expr.startswith('@$"', i):
            verbatim = interp = True
            prefix = 3
        elif expr.startswith('@"', i):
            verbatim = True
            prefix = 2
        elif expr.startswith('$"', i):
            interp = True
            prefix = 2
        elif ch == '"':
            prefix = 1
        elif ch == "'":  # char literal
            out.append(" ")
            i += 1
            while i < n and not (expr[i] == "'" and expr[i - 1] != "\\"):
                out.append(" ")
                i += 1
            if i < n:
                out.append(" ")
                i += 1
            continue
        else:
            out.append(ch)
            i += 1
            continue
        # consume a string literal
        out.append(" " * prefix)
        i += prefix
        while i < n:
            c = expr[i]
            if verbatim:
                if c == '"':
                    if i + 1 < n and expr[i + 1] == '"':  # "" escaped quote inside verbatim string
                        out.append("  ")
                        i += 2
                        continue
                    out.append(" ")
                    i += 1
                    break
            else:
                if c == "\\" and i + 1 < n:  # escape sequence in a regular string
                    out.append("  ")
                    i += 2
                    continue
                if c == '"':
                    out.append(" ")
                    i += 1
                    break
            if interp and c == "{":
                if i + 1 < n and expr[i + 1] == "{":  # escaped brace -> literal, not a hole
                    out.append("  ")
                    i += 2
                    continue
                out.append(" ")  # blank the opening brace, keep the inner code
                i += 1
                depth = 1
                while i < n and depth:
                    d = expr[i]
                    if d in "\"'":  # skip a nested string inside the hole (its content is not code we track)
                        q = d
                        out.append(" ")
                        i += 1
                        while i < n and not (expr[i] == q and expr[i - 1] != "\\"):
                            out.append(" ")
                            i += 1
                        if i < n:
                            out.append(" ")
                            i += 1
                        continue
                    if d == "{":
                        depth += 1
                        out.append(" ")
                        i += 1
                        continue
                    if d == "}":
                        depth -= 1
                        out.append(" ")
                        i += 1
                        continue
                    out.append(d)  # keep code character inside the interpolation hole
                    i += 1
                continue
            out.append(" ")  # plain string-literal text
            i += 1
    return "".join(out)


def _blank_sanitizers(expr: str) -> str:
    # allow_receiver so a type/namespace qualifier (System.Int32.Parse, ...) still matches the listed name
    return blank_sanitizers(expr, _SANITIZERS, allow_receiver=True)


def _csharp_params(params: str | None) -> tuple[list[str], set[str]]:
    """C# params ``[attr] modifiers Type name (= default)`` — the name is the last identifier before any
    default. Returns (names, source_annotated_names)."""
    if not params:
        return [], set()
    names: list[str] = []
    sources: set[str] = set()
    for raw in split_args(params):
        p = raw.strip()
        if not p:
            continue
        annotated = bool(_SOURCE_ANNOT.search(p))
        p = re.sub(r"\[[^\]]*\]", " ", p)                      # drop attributes
        p = re.sub(r"<[^<>]*(?:<[^<>]*>[^<>]*)*>", " ", p)     # drop generics
        p = p.split("=", 1)[0]                                  # drop default value
        p = p.replace("[]", " ").replace("?", " ")
        p = re.sub(r"\b(?:ref|out|in|params|this|readonly|scoped)\b", " ", p)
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
        params, srcs = _csharp_params(b.params)
        body = code_str[b.open + 1 : b.close] if b.close > b.open else code_str[b.open + 1 :]
        funcs.append(_Func(name, params, srcs, body, code_nostr.count("\n", 0, b.open) + 1))
    return funcs


def csharp_sinks_on(line: str, func: object = None) -> list[tuple]:
    """Return (meta, danger_arg_text) for every C# injection sink on ``line`` (a logical statement). Pure;
    reused by the same-file engine and the project-level engine (``func`` accepted and ignored, to match the
    ``sinks_on(line, func)`` convention)."""
    results: list[tuple] = []

    def emit(meta, m, idx=0):
        args = split_args(args_after(line, m.end() - 1))
        if not args:
            return
        if idx == -1:
            results.append((meta, args[-1]))
        elif 0 <= idx < len(args):
            results.append((meta, args[idx]))

    def emit_all(meta, m):  # any argument tainted matters (command parts, etc.)
        inner = args_after(line, m.end() - 1)
        if inner.strip():
            results.append((meta, inner))

    # --- SQL ---
    for ctor in _SQL_CTORS:
        for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?" + ctor + r"\s*\(", line):
            emit(_SQLI, m)
    for meth in _SQL_METHODS:
        for m in re.finditer(r"\.\s*" + meth + r"\s*(?:<[^;{}()<>]*>)?\s*\(", line):
            emit(_SQLI, m)
    for m in re.finditer(r"\.\s*CommandText\s*=\s*(?!=)", line):  # cmd.CommandText = <sql>
        rhs = line[m.end():]
        if rhs.strip():
            results.append((_SQLI, rhs))
    # --- OS command ---
    for m in re.finditer(r"\bProcess\s*\.\s*Start\s*\(", line):
        emit_all(_CMDI, m)
    for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?ProcessStartInfo\s*\(", line):
        emit_all(_CMDI, m)
    for m in re.finditer(r"\.\s*(?:Arguments|FileName)\s*=\s*(?!=)", line):  # psi.Arguments = <cmd>
        rhs = line[m.end():]
        if rhs.strip():
            results.append((_CMDI, rhs))
    # --- path ---
    for ctor in _PATH_CTORS:
        for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?" + ctor + r"\s*\(", line):
            emit(_PATH, m)
    for meth in _FILE_METHODS:
        for m in re.finditer(r"\bFile\s*\.\s*" + meth + r"\s*\(", line):
            emit(_PATH, m)
    for meth in _DIR_METHODS:
        for m in re.finditer(r"\bDirectory\s*\.\s*" + meth + r"\s*\(", line):
            emit(_PATH, m)
    # --- SSRF ---
    for ctor in _SSRF_CTORS:
        for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?" + ctor + r"\s*\(", line):
            emit(_SSRF, m)
    for m in re.finditer(r"\bWebRequest\s*\.\s*Create\s*\(", line):
        emit(_SSRF, m)
    for meth in _SSRF_METHODS:
        for m in re.finditer(r"\.\s*" + meth + r"\s*\(", line):
            emit(_SSRF, m)
    # --- reflected XSS ---
    for m in re.finditer(r"\bResponse\s*\.\s*Write(?:Async)?\s*\(", line):
        emit(_XSS, m)
    for m in re.finditer(r"\.\s*Output\s*\.\s*Write(?:Line)?\s*\(", line):
        emit(_XSS, m)
    for m in re.finditer(r"\.\s*Raw\s*\(", line):  # Html.Raw(...)
        emit(_XSS, m)
    for m in re.finditer(r"\bnew\s+(?:[\w.]*\.)?HtmlString\s*\(", line):
        emit(_XSS, m)
    # --- insecure deserialization (CWE-502): a dangerous formatter named in the same statement as the
    #     deserialize call, so request data reaching the payload is a data-flow finding. ---
    _deser_re = re.compile(
        r"\b(?:new\s+)?(?:[\w.]*\.)?(?:" + "|".join(_DESER_TYPES) + r")\b[^;{}=]*?\.\s*(?:"
        + "|".join(_DESER_METHODS) + r")\s*(?:<[^;{}()<>]*>)?\s*\(")
    for m in _deser_re.finditer(line):
        emit(_DESER, m)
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
        return csharp_sinks_on(line)

    def _expr_tainted(self, expr: str, tainted: set[str], category: str | None = None,
                      safe_for: dict[str, set[str]] | None = None) -> bool:
        if not expr:
            return False
        expr = blank_allowlist_strips(expr, "c")
        expr = _blank_sanitizers(code_only_cs(expr))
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
        safe_for: dict[str, set[str]] = {}
        if with_sources:
            tainted |= func.src_params
        hit_sink = ret_tainted = False
        for loff, stmt in split_logical_stmts(func.body):
            line_no = func.line + loff
            evidence = stmt[:200]
            for meta, danger in self._sinks_on(stmt):
                if self._expr_tainted(danger, tainted, category=meta[1], safe_for=safe_for):
                    hit_sink = True
                    if emit is not None and len(emit) < MAX_FINDINGS:
                        emit.append(("same", meta, line_no, evidence))
            rm = re.search(r"\breturn\b(.*)", stmt)
            if rm and self._expr_tainted(rm.group(1), tainted):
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
            am = re.search(r"(?:var\s+|final\s+)?[\w.$<>\[\]?]+\s+(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt) or \
                re.search(r"(?<![=!<>+\-*/%&|^])\b(" + _IDENT + r")\s*=\s*(?!=)(.+)$", stmt)
            if am:
                name, rhs = am.group(1), am.group(2)
                if self._expr_tainted(rhs, tainted):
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
                    fam = self.family.get(item[1], _SQLI)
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
        rule_id=f"CIA-TAINT-CSHARP-{suffix}", category=category, finding_class="vulnerability", severity=severity,
        confidence=Confidence.MEDIUM, verification=Verification.POTENTIAL,
        title=f"Request input may reach a {label} ({category.replace('_', ' ')})",
        line=line,
        description=("A value derived from request input (Request.*/an [FromQuery]-style parameter) flows into "
                     f"this {label} within one method (same-file data-flow evidence). Confirm the input is "
                     "attacker-controlled and unsanitised; use parameterised commands (SqlParameter / Dapper "
                     "parameters / EF FromSqlInterpolated), argument lists for processes, and validated paths/URLs. "
                     "Heuristic (no C# parser); not a whole-program proof."),
        evidence=ev,
        remediation="Use parameterised SQL (SqlParameter or Dapper/EF parameters, never string building), pass "
        "process arguments as a list, canonicalise and allow-list file paths and URLs, and HTML-encode output.",
        cwe=cwe, scanner="cia", metadata={"analysis": "csharp_taint", "basis": "data_flow",
                                          "flow_kind": "same_function"},
    )


def _record_cross(meta: tuple, callee: "_Func | None", callee_name: str, line: int, evidence: str) -> SecurityRec:
    suffix, category, cwe, severity, label = meta
    ev = redact_line(" ".join(evidence.split()))[:240]
    where = f" (defined at line {callee.line})" if callee else ""
    return SecurityRec(
        rule_id=f"CIA-TAINT-CSHARP-IP-{suffix}", category=category, finding_class="vulnerability",
        severity=severity, confidence=Confidence.LOW, verification=Verification.POTENTIAL,
        title=f"Request input reaches a {label} across a method call ({category.replace('_', ' ')})",
        line=line,
        description=(f"Request input is passed into `{callee_name}()`{where} at a parameter that reaches a "
                     f"{label} inside it (cross-function, same-file data-flow evidence). Name-based resolution, "
                     "heuristic (no C# parser); confirm the call target and that the input is unsanitised."),
        evidence=ev,
        remediation="Validate/encode at the boundary, and inside the helper use parameterised SQL, process "
        "argument lists, or allow-listed paths/URLs.",
        cwe=cwe, scanner="cia", metadata={"analysis": "csharp_taint", "basis": "cross_function_data_flow",
                                          "flow_kind": "argument_to_sink", "callee": callee_name},
    )


def analyze_csharp_taint(source: str) -> list[SecurityRec]:
    """Return same-file (intra + cross-function) taint findings for C# ``source``. Never raises."""
    try:
        code_str, code_nostr = strip_source(source, "cs")
        an = _Analyzer(code_str, code_nostr)
        if not an.funcs:
            return []
        an.compute_summaries()
        return an.findings()
    except Exception:  # noqa: BLE001 - analysis must never break a scan
        return []
