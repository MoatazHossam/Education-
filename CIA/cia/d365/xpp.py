"""X++ lexical and structural analysis.

What this module does (and does not do):
  * A real tokenizer for X++ (case-insensitive keywords, // and /* */ comments, "..." and '...' strings,
    verbatim @"..." strings, macros #name / #localmacro..#endmacro, numbers, operators).
  * A declaration-level structural parser using balanced-bracket matching: classes, interfaces,
    attributes, extends/implements, methods (modifiers, return type, parameters), delegates, fields.
  * Statement-level *pattern* detection over the token stream: select / while select (options, field
    lists, joins, where), set-based operations, ttsbegin/ttscommit/ttsabort, try/catch/retry, loops,
    next() calls, row-by-row data operations, string literals (labels, URLs, credentials).
  * It is NOT the X++ compiler: there is no type checking, no name resolution beyond local declarations,
    and macros are not expanded. Results are labelled accordingly (method "mixed": structural
    declarations + pattern-detected statements).
  * Source extraction from Ax* metadata XML keeps line numbers of the XML file (CDATA mapping).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------------------- tokens


@dataclass
class Tok:
    kind: str  # id | num | str | op | macro
    value: str
    line: int  # 1-based, relative to the analysed block

    @property
    def low(self) -> str:
        return self.value.lower()


_OPS2 = ("==", "!=", "<=", ">=", "&&", "||", "++", "--", "+=", "-=", "*=", "/=", "::", "=>", "<<", ">>")


@dataclass
class TokenizeResult:
    tokens: list[Tok]
    comment_lines: set[int]
    code_lines: set[int]
    total_lines: int
    errors: list[str]
    todo_count: int = 0


def tokenize(src: str) -> TokenizeResult:
    toks: list[Tok] = []
    comment_lines: set[int] = set()
    code_lines: set[int] = set()
    errors: list[str] = []
    todo = 0
    i, n, line = 0, len(src), 1
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v﻿":
            i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j == -1 else j
            text = src[i:j]
            if re.search(r"\b(TODO|FIXME|HACK|XXX)\b", text):
                todo += 1
            comment_lines.add(line)
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            if j == -1:
                errors.append(f"line {line}: unterminated block comment")
                j = n
            text = src[i:j]
            if re.search(r"\b(TODO|FIXME|HACK|XXX)\b", text):
                todo += 1
            nl = text.count("\n")
            for k in range(line, line + nl + 1):
                comment_lines.add(k)
            line += nl
            i = j + 2
            continue
        if c == "@" and i + 1 < n and src[i + 1] == '"':
            start_line = line
            j = i + 2
            buf = []
            while j < n:
                if src[j] == '"':
                    if j + 1 < n and src[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                if src[j] == "\n":
                    line += 1
                buf.append(src[j])
                j += 1
            else:
                errors.append(f"line {start_line}: unterminated verbatim string")
            toks.append(Tok("str", "".join(buf), start_line))
            code_lines.add(start_line)
            i = j + 1
            continue
        if c in "\"'":
            q = c
            start_line = line
            j = i + 1
            buf = []
            while j < n and src[j] != q:
                if src[j] == "\\" and j + 1 < n:
                    buf.append(src[j : j + 2])
                    j += 2
                    continue
                if src[j] == "\n":
                    errors.append(f"line {start_line}: string literal spans a line break")
                    line += 1
                buf.append(src[j])
                j += 1
            if j >= n:
                errors.append(f"line {start_line}: unterminated string literal")
            toks.append(Tok("str", "".join(buf), start_line))
            code_lines.add(start_line)
            i = j + 1
            continue
        if c == "#":
            m = re.match(r"#[A-Za-z_][\w.]*", src[i:])
            if m:
                word = m.group(0)
                low = word.lower()
                if low == "#localmacro" or low.startswith("#localmacro.") or low == "#globalmacro" or low.startswith("#globalmacro."):
                    end = src.lower().find("#endmacro", i)
                    end = n if end == -1 else end + len("#endmacro")
                    seg = src[i:end]
                    for k in range(line, line + seg.count("\n") + 1):
                        code_lines.add(k)
                    toks.append(Tok("macro", word, line))
                    line += seg.count("\n")
                    i = end
                    continue
                toks.append(Tok("macro", word, line))
                code_lines.add(line)
                i += len(word)
                # #define.Name(value) - keep the parenthesised value as ordinary tokens
                continue
            toks.append(Tok("op", "#", line))
            i += 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(Tok("id", src[i:j], line))
            code_lines.add(line)
            i = j
            continue
        if c.isdigit():
            m = re.match(r"0[xX][0-9A-Fa-f]+[uUlL]*|\d+(\.\d+)?([eE][+-]?\d+)?[A-Za-z]*", src[i:])
            word = m.group(0) if m else c
            toks.append(Tok("num", word, line))
            code_lines.add(line)
            i += len(word)
            continue
        two = src[i : i + 2]
        if two in _OPS2:
            toks.append(Tok("op", two, line))
            i += 2
        else:
            toks.append(Tok("op", c, line))
            i += 1
        code_lines.add(line)
    total = src.count("\n") + (0 if src.endswith("\n") or not src else 1)
    return TokenizeResult(toks, comment_lines - code_lines, code_lines, total, errors, todo)


def match_brackets(toks: list[Tok]) -> tuple[dict[int, int], list[str]]:
    """Map every opening bracket index to its closing index (and vice versa)."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    closers = {v: k for k, v in pairs.items()}
    stack: list[int] = []
    match: dict[int, int] = {}
    errors: list[str] = []
    for idx, t in enumerate(toks):
        if t.kind != "op":
            continue
        if t.value in pairs:
            stack.append(idx)
        elif t.value in closers:
            if stack and toks[stack[-1]].value == closers[t.value]:
                o = stack.pop()
                match[o] = idx
                match[idx] = o
            else:
                errors.append(f"line {t.line}: unbalanced '{t.value}'")
                # try to recover: pop until the matching opener
                k = len(stack) - 1
                while k >= 0 and toks[stack[k]].value != closers[t.value]:
                    k -= 1
                if k >= 0:
                    o = stack[k]
                    del stack[k:]
                    match[o] = idx
                    match[idx] = o
    for o in stack:
        errors.append(f"line {toks[o].line}: unclosed '{toks[o].value}'")
    return match, errors


# ------------------------------------------------------------------------------- structures

MODIFIERS = {
    "public", "private", "protected", "internal", "static", "final", "abstract", "client", "server",
    "display", "edit", "hookable", "wrappable", "replaceable", "extends", "implements",
}
CONTROL_KW = {"if", "else", "while", "for", "do", "switch", "case", "default", "return", "try", "catch", "finally",
              "throw", "retry", "break", "continue", "select", "ttsbegin", "ttscommit", "ttsabort", "new", "next",
              "update_recordset", "insert_recordset", "delete_from", "changecompany", "using", "var", "print",
              "pause", "window", "breakpoint", "flush", "unchecked", "is", "as", "like", "in"}
SELECT_OPTIONS = {
    "firstonly", "firstonly10", "firstonly100", "firstonly1000", "firstfast", "forupdate", "crosscompany", "nofetch",
    "reverse", "optimisticlock", "pessimisticlock", "repeatableread", "validtimestate", "forceliterals",
    "forceplaceholders", "forcenestedloop", "forceselectorder", "generateonly", "forupdatelock",
}
AGGREGATES = {"count", "sum", "avg", "minof", "maxof"}
HANDLER_ATTRS = {
    "subscribesto": "delegate_subscriber",
    "posthandlerfor": "post_handler",
    "prehandlerfor": "pre_handler",
    "formeventhandler": "form_event_handler",
    "formdatasourceeventhandler": "form_datasource_event_handler",
    "formdatafieldeventhandler": "form_datafield_event_handler",
    "formcontroleventhandler": "form_control_event_handler",
    "dataeventhandler": "data_event_handler",
}
INTRINSIC_TYPES = {
    "classstr": "AxClass", "tablestr": "AxTable", "formstr": "AxForm", "formdatasourcestr": "AxForm",
    "formdatafieldstr": "AxForm", "formcontrolstr": "AxForm", "querystr": "AxQuery", "viewstr": "AxView",
    "mapstr": "AxMap", "enumstr": "AxEnum", "extendedtypestr": "AxEdt", "menuitemdisplaystr": "AxMenuItemDisplay",
    "menuitemactionstr": "AxMenuItemAction", "menuitemoutputstr": "AxMenuItemOutput", "ssrsreportstr": "AxReport",
    "dataentitydatasourcestr": "AxDataEntityView", "dataentityviewstr": "AxDataEntityView", "delegatestr": "AxClass",
    "tablemethodstr": "AxTable", "methodstr": "AxClass", "staticmethodstr": "AxClass", "fieldstr": "AxTable",
    "workflowtypestr": "AxWorkflowTemplate", "securityprivilegestr": "AxSecurityPrivilege",
    "dutystr": "AxSecurityDuty", "rolestr": "AxSecurityRole", "literalstr": None,
}
INTEGRATION_PATTERNS: list[tuple[str, str, str, str]] = [
    # (regex on qualified identifier, integration kind, protocol, label)
    (r"^system\.net\.http\.|^httpclient$|^system\.net\.http$", "rest", "HTTP", "System.Net.Http"),
    (r"^system\.net\.(httpwebrequest|webrequest|webclient)", "rest", "HTTP", "System.Net WebRequest"),
    (r"restsharp|^restclient$", "rest", "HTTP", "REST client"),
    (r"^system\.servicemodel\.|soapclient|basichttpbinding", "soap", "SOAP", "WCF/SOAP client"),
    (r"servicebus|^azure\.messaging\.servicebus", "service_bus", "AMQP", "Azure Service Bus"),
    (r"^businesseventsbase$|^businesseventscontract$|businesseventscontract|^businesseventsbase", "business_event", "Business events", "Business events framework"),
    (r"^odbcconnection$|^oledbconnection$|sqlclient\.sqlconnection|^system\.data\.sqlclient|^loginproperty$", "external_db", "ODBC/SQL", "External database connection"),
    (r"^commastreamio$|^asciistreamio$|^textstreamio$|^commatextstreamio$|^textio$|^commaio$|^asciiio$|^binaryio$|^system\.io\.file|^system\.io\.streamreader|^system\.io\.streamwriter|^file$", "file", "File", "File-based I/O"),
    (r"windowsazure\.storage|^azure\.storage\.blobs|cloudblob|blobcontainerclient", "file", "Azure Blob", "Azure Blob storage"),
    (r"^ermodelmappingtable$|^erformatmappingrun|^erobjectsfactory$|^erformatmappingtable$|^erconfigurationstorage", "electronic_reporting", "ER", "Electronic reporting"),
    (r"^dmfentity$|^dmfdefinitiongroup|^dmfpackageimporter|^dmfentityexporter|^dmfexecution", "dmf", "DMF", "Data management framework"),
    (r"^sysintegration|recurringintegration|^dmfrecurring", "recurring_integration", "DMF/REST", "Recurring integrations"),
    (r"^sysodata|odataclient|^system\.web\.http", "odata", "OData", "OData client"),
    (r"^sysmailer|^sysmailerfactory|^sysemaildistributor|smtpclient", "email", "SMTP", "E-mail"),
]
BATCH_BASES = {"runbasebatch", "sysoperationservicecontroller", "sysoperationservicebase", "batchrunable", "runbasereport", "srsreportruncontroller", "sysoperationcontroller"}


@dataclass
class XAttr:
    name: str
    line: int
    args: list[str] = field(default_factory=list)  # flattened identifiers/strings in the argument list
    refs: list[tuple[str, list[str]]] = field(default_factory=list)  # intrinsic(classStr, [args])


@dataclass
class Statement:
    kind: str  # select|update_recordset|insert_recordset|delete_from|row_op|tts|catch|message|literal|loop|next|crosscompany
    line: int
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class XMethod:
    name: str
    line_start: int
    line_end: int
    modifiers: list[str] = field(default_factory=list)
    return_type: str | None = None
    params: int = 0
    attributes: list[XAttr] = field(default_factory=list)
    is_delegate: bool = False
    has_body: bool = True
    calls_next: bool = False
    complexity: int = 1
    max_nesting: int = 0
    code_lines: int = 0
    statements: list[Statement] = field(default_factory=list)
    references: list[tuple[str, str, int]] = field(default_factory=list)  # (element_type|None, name, line)
    owner: str | None = None  # class name, or form data source / control owning the method
    owner_kind: str = "class"

    @property
    def is_static(self) -> bool:
        return "static" in self.modifiers

    @property
    def length(self) -> int:
        return self.line_end - self.line_start + 1


@dataclass
class XClass:
    name: str
    kind: str  # class|interface
    line_start: int
    line_end: int
    modifiers: list[str] = field(default_factory=list)
    extends: str | None = None
    implements: list[str] = field(default_factory=list)
    attributes: list[XAttr] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)  # var -> type
    methods: list[XMethod] = field(default_factory=list)


@dataclass
class CodeUnit:
    classes: list[XClass] = field(default_factory=list)
    methods: list[XMethod] = field(default_factory=list)  # methods not inside a class body (XML method blocks)
    errors: list[str] = field(default_factory=list)
    integrations: list[dict[str, Any]] = field(default_factory=list)
    code_lines: int = 0
    comment_lines: int = 0
    blank_lines: int = 0
    todo_count: int = 0

    def all_methods(self) -> list[XMethod]:
        out = list(self.methods)
        for c in self.classes:
            out.extend(c.methods)
        return out


# ------------------------------------------------------------------------------- parsing


def _qualified(toks: list[Tok], i: int) -> tuple[str, int]:
    """Join id ('.' id)* starting at i. Returns (name, next_index)."""
    parts = [toks[i].value]
    j = i + 1
    while j + 1 < len(toks) and toks[j].value == "." and toks[j + 1].kind == "id":
        parts.append(toks[j + 1].value)
        j += 2
    return ".".join(parts), j


def _parse_attribute_block(toks: list[Tok], start: int, end: int) -> list[XAttr]:
    """Parse ``[Attr1(args), Attr2]`` between brackets start..end (exclusive of brackets)."""
    attrs: list[XAttr] = []
    i = start
    while i < end:
        t = toks[i]
        if t.kind == "id":
            name = t.value
            attr = XAttr(name=name, line=t.line)
            j = i + 1
            if j < end and toks[j].value == "(":
                depth = 0
                k = j
                while k < end:
                    v = toks[k].value
                    if v == "(":
                        depth += 1
                    elif v == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                inner = toks[j + 1 : k]
                attr.args = [x.value for x in inner if x.kind in ("id", "str", "num")]
                # intrinsic functions: classStr(X), formDataSourceStr(F, DS) ...
                m = 0
                while m < len(inner):
                    x = inner[m]
                    if x.kind == "id" and x.low in INTRINSIC_TYPES and m + 1 < len(inner) and inner[m + 1].value == "(":
                        d = 0
                        q = m + 1
                        argv: list[str] = []
                        while q < len(inner):
                            if inner[q].value == "(":
                                d += 1
                            elif inner[q].value == ")":
                                d -= 1
                                if d == 0:
                                    break
                            elif d == 1 and inner[q].kind in ("id", "str"):
                                argv.append(inner[q].value)
                            q += 1
                        attr.refs.append((x.low, argv))
                        m = q + 1
                        continue
                    m += 1
                i = k + 1
            else:
                i = j
            attrs.append(attr)
            continue
        i += 1
    return attrs


def parse_code(src: str, owner: str | None = None, owner_kind: str = "class", class_fields: dict[str, str] | None = None) -> CodeUnit:
    """Parse one X++ code block (a full class text, a class declaration or a single method)."""
    tr = tokenize(src)
    unit = CodeUnit(errors=list(tr.errors), todo_count=tr.todo_count)
    toks = tr.tokens
    match, berr = match_brackets(toks)
    unit.errors.extend(berr)
    unit.code_lines = len(tr.code_lines)
    unit.comment_lines = len(tr.comment_lines)
    unit.blank_lines = max(0, tr.total_lines - unit.code_lines - unit.comment_lines)
    _parse_members(toks, 0, len(toks), match, unit, None, owner, owner_kind, dict(class_fields or {}))
    unit.integrations = _integrations(toks)
    return unit


def _parse_members(toks: list[Tok], start: int, end: int, match: dict[int, int], unit: CodeUnit, cls: XClass | None,
                   owner: str | None, owner_kind: str, fields: dict[str, str]) -> None:
    i = start
    pending_attrs: list[XAttr] = []
    while i < end:
        t = toks[i]
        if t.kind == "op" and t.value == "[" and i in match and match[i] < end:
            pending_attrs.extend(_parse_attribute_block(toks, i + 1, match[i]))
            i = match[i] + 1
            continue
        if t.kind == "op" and t.value in (";", "}"):
            i += 1
            continue
        if t.kind == "macro":
            i += 1
            # skip a macro argument list such as #define.X(...)
            if i < end and toks[i].value == "(" and i in match:
                i = match[i] + 1
            continue
        # collect a member header up to '(' / '{' / ';'
        j = i
        header: list[Tok] = []
        while j < end and not (toks[j].kind == "op" and toks[j].value in ("(", "{", ";", "=")):
            header.append(toks[j])
            j += 1
        lows = [h.low for h in header if h.kind == "id"]
        if "class" in lows or "interface" in lows:
            kw_index = next(k for k, h in enumerate(header) if h.kind == "id" and h.low in ("class", "interface"))
            kind = header[kw_index].low
            mods = [h.low for h in header[:kw_index] if h.kind == "id"]
            name_tok = header[kw_index + 1] if kw_index + 1 < len(header) else None
            name = name_tok.value if name_tok else "(anonymous)"
            extends = None
            implements: list[str] = []
            k = kw_index + 2
            mode = None
            while k < len(header):
                h = header[k]
                if h.kind == "id" and h.low == "extends":
                    mode = "ext"
                elif h.kind == "id" and h.low == "implements":
                    mode = "impl"
                elif h.kind == "id":
                    q, nk = _qualified(header, k)
                    if mode == "ext" and extends is None:
                        extends = q
                    elif mode == "impl":
                        implements.append(q)
                    elif mode == "ext" and kind == "interface":
                        implements.append(q)
                    k = nk
                    continue
                k += 1
            if j < end and toks[j].value == "{" and j in match:
                body_end = match[j]
                c = XClass(name=name, kind=kind, line_start=(header[0].line if header else t.line), line_end=toks[body_end].line,
                           modifiers=mods, extends=extends, implements=implements, attributes=pending_attrs)
                if pending_attrs:
                    c.line_start = min(c.line_start, pending_attrs[0].line)
                pending_attrs = []
                cls_fields = dict(fields)
                _parse_members(toks, j + 1, body_end, match, unit, c, name, "class", cls_fields)
                c.fields = {k2: v2 for k2, v2 in cls_fields.items() if k2 not in fields}
                unit.classes.append(c)
                i = body_end + 1
                continue
            pending_attrs = []
            i = j + 1
            continue
        if j < end and toks[j].value == "(" and header and header[-1].kind == "id" and j in match:
            close = match[j]
            after = close + 1
            name_tok = header[-1]
            mods = [h.low for h in header[:-1] if h.kind == "id" and h.low in MODIFIERS]
            others = [h for h in header[:-1] if not (h.kind == "id" and h.low in MODIFIERS)]
            is_delegate = any(h.low == "delegate" for h in header if h.kind == "id")
            ret = None
            if others:
                ret = "".join(h.value for h in others if h.low != "delegate") or None
            params = _count_params(toks, j, close)
            if after < end and toks[after].value == "{" and after in match:
                body_end = match[after]
                m = XMethod(name=name_tok.value, line_start=(pending_attrs[0].line if pending_attrs else (header[0].line)),
                            line_end=toks[body_end].line, modifiers=mods, return_type=ret, params=params,
                            attributes=pending_attrs, is_delegate=is_delegate, owner=owner if cls is None else cls.name,
                            owner_kind=owner_kind if cls is None else "class")
                local_fields = dict(fields)
                _declared_params(toks, j, close, local_fields)
                _analyze_body(toks, after, body_end, match, m, local_fields)
                pending_attrs = []
                if cls is not None:
                    cls.methods.append(m)
                else:
                    unit.methods.append(m)
                i = body_end + 1
                continue
            # declaration without body (interface / abstract method)
            m = XMethod(name=name_tok.value, line_start=name_tok.line, line_end=name_tok.line, modifiers=mods, return_type=ret,
                        params=params, attributes=pending_attrs, is_delegate=is_delegate, has_body=False,
                        owner=owner if cls is None else cls.name)
            pending_attrs = []
            if cls is not None:
                cls.methods.append(m)
            else:
                unit.methods.append(m)
            i = after
            continue
        # field / variable declaration:  Type name [, name] [= expr];
        ids = [h for h in header if h.kind == "id"]
        if len(ids) >= 2 and ids[0].low not in CONTROL_KW:
            typ = ids[0].value
            fields[ids[1].value.lower()] = typ
        # skip to the end of the statement
        depth = 0
        while j < end:
            v = toks[j].value
            if toks[j].kind == "op":
                if v in ("(", "[", "{"):
                    if j in match:
                        j = match[j] + 1
                        continue
                if v == ";" and depth == 0:
                    break
            j += 1
        pending_attrs = []
        i = j + 1


def _count_params(toks: list[Tok], open_i: int, close_i: int) -> int:
    if close_i == open_i + 1:
        return 0
    depth = 0
    count = 1
    for k in range(open_i + 1, close_i):
        v = toks[k].value
        if v in ("(", "[", "{"):
            depth += 1
        elif v in (")", "]", "}"):
            depth -= 1
        elif v == "," and depth == 0:
            count += 1
    return count


def _declared_params(toks: list[Tok], open_i: int, close_i: int, out: dict[str, str]) -> None:
    seg: list[Tok] = []
    for k in range(open_i + 1, close_i + 1):
        if k == close_i or (toks[k].value == "," ):
            ids = [s for s in seg if s.kind == "id"]
            if len(ids) >= 2:
                out[ids[1].value.lower()] = ids[0].value
            seg = []
            continue
        if toks[k].value == "=":
            # default value: ignore the rest of this parameter
            seg.append(Tok("op", "=", toks[k].line))
            continue
        if seg and seg[-1].value == "=":
            continue
        seg.append(toks[k])


_CRED_NAME_RE = re.compile(r"(?i)(pass(word|wd)?|pwd|secret|apikey|api_key|accesskey|access_key|token|clientsecret|connectionstring|connstr|sharedaccesskey)")
_URL_RE = re.compile(r"(?i)^(https?|ftp|sftp)://")
# A hardcoded Windows drive path (C:\...) or UNC share (\\server\...). Both backslash forms (verbatim @"..." and
# escaped "...\\...") start the same way. Drive + UNC are D365-specific and precise; bare POSIX paths are skipped.
_PATH_RE = re.compile(r"^(?:[A-Za-z]:\\|\\\\[^\\/]+\\)")
_MSG_FUNCS = {"info", "warning", "error", "checkfailed"}


def _analyze_body(toks: list[Tok], open_i: int, close_i: int, match: dict[int, int], m: XMethod, var_types: dict[str, str]) -> None:
    """Statement-level pattern detection inside a method body."""
    complexity = 1
    max_depth = 0
    lines: set[int] = set()
    # block stack entries: (closing_index, is_loop, start_line)
    blocks: list[tuple[int, bool, int]] = []
    single_loop_until: list[int] = []  # statement-level loops without braces: index of terminating ';'
    tts_level = 0
    tts_begin = tts_commit = tts_abort = 0
    loops_in_tts: list[int] = []
    pending_loop = False
    i = open_i + 1
    while i < close_i:
        t = toks[i]
        lines.add(t.line)
        low = t.low
        # close finished blocks
        while blocks and i > blocks[-1][0]:
            blocks.pop()
        while single_loop_until and i > single_loop_until[-1]:
            single_loop_until.pop()
        in_loop = any(b[1] for b in blocks) or bool(single_loop_until)
        if t.kind == "op":
            if t.value == "{":
                end = match.get(i, close_i)
                blocks.append((end, pending_loop, t.line))
                pending_loop = False
                max_depth = max(max_depth, len(blocks))
            elif t.value in ("&&", "||", "?"):
                complexity += 1
            i += 1
            continue
        if t.kind == "str":
            _literal(t, toks, i, m, var_types)
            i += 1
            continue
        if t.kind != "id":
            i += 1
            continue
        prev = toks[i - 1] if i - 1 > open_i else None
        nxt = toks[i + 1] if i + 1 < close_i else None
        if low in ("if", "case", "catch"):
            complexity += 1
        if low == "catch":
            _catch(toks, i, close_i, match, m)
        if low == "while" and nxt is not None and nxt.low == "select":
            complexity += 1
            stmt_end, sel = _parse_select(toks, i + 1, close_i, match, var_types, is_while=True)
            sel["in_loop"] = in_loop
            sel["in_tts"] = tts_level > 0
            m.statements.append(Statement("select", nxt.line, sel))
            if stmt_end < close_i and toks[stmt_end].value == "{":
                pending_loop = True
                i = stmt_end
            else:
                i = stmt_end + 1
            if tts_level > 0:
                loops_in_tts.append(t.line)
            continue
        if low in ("while", "for") and nxt is not None and nxt.value == "(" and (i + 1) in match:
            # do { } while (cond);  -> trailing while of a do-loop
            if prev is not None and prev.value == "}" and low == "while":
                i = match[i + 1] + 1
                complexity += 1
                continue
            complexity += 1
            cond_end = match[i + 1]
            after = cond_end + 1
            if after < close_i and toks[after].value == "{":
                pending_loop = True
            else:
                single_loop_until.append(_stmt_end(toks, after, close_i, match))
            if tts_level > 0:
                loops_in_tts.append(t.line)
            i = cond_end + 1
            continue
        if low == "do" and nxt is not None and nxt.value == "{":
            complexity += 1
            pending_loop = True
            if tts_level > 0:
                loops_in_tts.append(t.line)
            i += 1
            continue
        if low == "select" and not (prev is not None and prev.value == "."):
            stmt_end, sel = _parse_select(toks, i, close_i, match, var_types, is_while=False)
            sel["in_loop"] = in_loop
            sel["in_tts"] = tts_level > 0
            m.statements.append(Statement("select", t.line, sel))
            i = stmt_end + 1
            continue
        if low in ("update_recordset", "insert_recordset", "delete_from"):
            buf = nxt.value if nxt is not None and nxt.kind == "id" else None
            opts = []
            k = i + 1
            while k < close_i and toks[k].kind == "id" and toks[k].low in SELECT_OPTIONS:
                opts.append(toks[k].low)
                k += 1
            if k < close_i and toks[k].kind == "id":
                buf = toks[k].value
            end = _stmt_end(toks, i, close_i, match)
            has_where = any(toks[q].low == "where" for q in range(i, end) if toks[q].kind == "id")
            m.statements.append(Statement(low, t.line, {"buffer": buf, "table": var_types.get((buf or "").lower(), buf),
                                                       "in_loop": in_loop, "in_tts": tts_level > 0, "where": has_where,
                                                       "options": opts}))
            i = end + 1
            continue
        if low == "ttsbegin":
            tts_level += 1
            tts_begin += 1
            m.statements.append(Statement("tts", t.line, {"op": "ttsbegin", "in_loop": in_loop}))
        elif low == "ttscommit":
            tts_level = max(0, tts_level - 1)
            tts_commit += 1
            m.statements.append(Statement("tts", t.line, {"op": "ttscommit", "in_loop": in_loop}))
        elif low == "ttsabort":
            tts_level = 0
            tts_abort += 1
            m.statements.append(Statement("tts", t.line, {"op": "ttsabort", "in_loop": in_loop}))
        elif low == "next" and nxt is not None and nxt.kind == "id":
            m.calls_next = True
            m.statements.append(Statement("next", t.line, {"method": nxt.value}))
        elif low == "changecompany" and nxt is not None and nxt.value == "(":
            arg = toks[i + 2] if i + 2 < close_i else None
            m.statements.append(Statement("changecompany", t.line, {"literal": arg.value if arg is not None and arg.kind == "str" else None}))
        elif low in INTRINSIC_TYPES and nxt is not None and nxt.value == "(" and INTRINSIC_TYPES[low]:
            arg = toks[i + 2] if i + 2 < close_i else None
            if arg is not None and arg.kind == "id":
                m.references.append((INTRINSIC_TYPES[low], arg.value, t.line))
        elif low == "new" and nxt is not None and nxt.kind == "id":
            q, _ = _qualified(toks, i + 1)
            m.references.append((None, q, t.line))
        elif prev is not None and prev.value == "." and nxt is not None and nxt.value == "(":
            call = low
            if call in ("insert", "update", "delete", "doinsert", "doupdate", "dodelete", "write", "skipdatamethods",
                        "skipdatabaselog", "skipevents", "skipaosvalidation", "settmp", "settmpdata", "validatewrite"):
                obj = toks[i - 2].value if i - 2 > open_i and toks[i - 2].kind == "id" else None
                arg = toks[i + 2] if i + 2 < close_i else None
                m.statements.append(Statement("row_op", t.line, {"call": call, "buffer": obj,
                                                               "table": var_types.get((obj or "").lower(), None),
                                                               "arg": arg.value if arg is not None else None,
                                                               "in_loop": in_loop, "in_tts": tts_level > 0}))
        elif nxt is not None and nxt.value == "::" and i + 2 < close_i and toks[i + 2].kind == "id":
            if t.value[:1].isupper() and low not in ("exception", "global"):
                m.references.append((None, t.value, t.line))
        elif low in _MSG_FUNCS and nxt is not None and nxt.value == "(" and i + 2 < close_i:
            arg = toks[i + 2]
            if arg.kind == "str" and not arg.value.startswith("@") and arg.value.strip():
                m.statements.append(Statement("message", t.line, {"func": low, "text": arg.value[:120]}))
        elif low in ("print", "pause") and (prev is None or prev.value in (";", "{", "}")):
            m.statements.append(Statement("debug", t.line, {"func": low}))
        # local declarations: Type var;  Type var = ...;
        if (prev is None or prev.value in (";", "{", "}")) and nxt is not None and nxt.kind == "id" and low not in CONTROL_KW:
            after = toks[i + 2] if i + 2 < close_i else None
            if after is not None and after.value in (";", "=", ","):
                var_types[nxt.value.lower()] = t.value
                m.references.append((None, t.value, t.line))
        i += 1
    m.complexity = complexity
    m.max_nesting = max_depth
    m.code_lines = len(lines) + 1
    m.statements.append(Statement("tts_summary", m.line_start, {"begin": tts_begin, "commit": tts_commit, "abort": tts_abort,
                                                                 "loops_in_tts": loops_in_tts}))


def _stmt_end(toks: list[Tok], i: int, close_i: int, match: dict[int, int]) -> int:
    j = i
    while j < close_i:
        v = toks[j].value
        if toks[j].kind == "op" and v in ("(", "[") and j in match:
            j = match[j] + 1
            continue
        if toks[j].kind == "op" and v == "{" and j in match:
            return match[j]
        if toks[j].kind == "op" and v == ";":
            return j
        j += 1
    return close_i


def _parse_select(toks: list[Tok], i: int, close_i: int, match: dict[int, int], var_types: dict[str, str], is_while: bool) -> tuple[int, dict[str, Any]]:
    """Parse a select statement starting at the 'select' token. Returns (index of ';' or '{', info)."""
    j = i + 1
    opts: list[str] = []
    crosscompany_filtered = False
    while j < close_i and toks[j].kind == "id" and toks[j].low in SELECT_OPTIONS:
        opts.append(toks[j].low)
        if toks[j].low == "crosscompany" and j + 1 < close_i and toks[j + 1].value == ":":
            crosscompany_filtered = True
            j += 2
            continue
        j += 1
    end = j
    while end < close_i:
        v = toks[end].value
        if toks[end].kind == "op" and v in ("(", "[") and end in match:
            end = match[end] + 1
            continue
        if toks[end].kind == "op" and v in (";", "{"):
            break
        end += 1
    seg = toks[j:end]
    lows = [s.low if s.kind == "id" else s.value for s in seg]
    field_list = False
    aggregate = False
    main_buffer = None
    if "from" in lows:
        f = lows.index("from")
        before = seg[:f]
        field_list = bool(before)
        aggregate = any(s.kind == "id" and s.low in AGGREGATES for s in before)
        if f + 1 < len(seg) and seg[f + 1].kind == "id":
            main_buffer = seg[f + 1].value
    elif seg and seg[0].kind == "id":
        main_buffer = seg[0].value
    joins = []
    for k, s in enumerate(seg):
        if s.kind == "id" and s.low == "join":
            jt = "inner"
            if k > 0 and seg[k - 1].kind == "id" and seg[k - 1].low in ("exists", "notexists", "outer"):
                jt = seg[k - 1].low
            # join [fields from] buffer
            rest = seg[k + 1 :]
            rest_l = [r.low if r.kind == "id" else r.value for r in rest]
            buf = None
            stop = next((q for q, r in enumerate(rest_l) if r in ("where", "join", "exists", "notexists", "outer", "order", "group", "index")), len(rest))
            window = rest[:stop]
            wl = rest_l[:stop]
            if "from" in wl:
                q = wl.index("from")
                if q + 1 < len(window):
                    buf = window[q + 1].value
            elif window and window[0].kind == "id":
                buf = window[0].value
            joins.append({"type": jt, "buffer": buf, "table": var_types.get((buf or "").lower(), buf)})
    first_join = lows.index("join") if "join" in lows else len(lows)
    where_main = "where" in lows[:first_join]
    info = {
        "is_while": is_while,
        "options": opts,
        "firstonly": any(o.startswith("firstonly") for o in opts),
        "forupdate": "forupdate" in opts,
        "crosscompany": "crosscompany" in opts,
        "crosscompany_filtered": crosscompany_filtered,
        "field_list": field_list,
        "aggregate": aggregate,
        "buffer": main_buffer,
        "table": var_types.get((main_buffer or "").lower(), main_buffer),
        "where": where_main,
        "any_where": "where" in lows,
        "joins": joins,
        "index_hint": "index" in lows,
        "order_by": "order" in lows,
    }
    return end, info


def _catch(toks: list[Tok], i: int, close_i: int, match: dict[int, int], m: XMethod) -> None:
    j = i + 1
    ctype = None
    if j < close_i and toks[j].value == "(" and j in match:
        inner = toks[j + 1 : match[j]]
        ctype = "".join(x.value for x in inner) or None
        j = match[j] + 1
    if j < close_i and toks[j].value == "{" and j in match:
        body = toks[j + 1 : match[j]]
        empty = len(body) == 0
        has_retry = any(b.kind == "id" and b.low == "retry" for b in body)
        has_throw = any(b.kind == "id" and b.low == "throw" for b in body)
        m.statements.append(Statement("catch", toks[i].line, {"type": ctype, "empty": empty, "retry": has_retry, "rethrow": has_throw}))


def _literal(t: Tok, toks: list[Tok], i: int, m: XMethod, var_types: dict[str, str]) -> None:
    val = t.value
    if _URL_RE.match(val):
        m.statements.append(Statement("literal", t.line, {"kind": "url", "value": val[:200]}))
        return
    # credential: <name> = "literal"  or  obj.Password = "literal" or setPassword("literal")
    if i >= 2 and toks[i - 1].value == "=" and toks[i - 2].kind == "id" and _CRED_NAME_RE.search(toks[i - 2].value):
        if val and not val.startswith("@") and len(val) >= 3:
            m.statements.append(Statement("literal", t.line, {"kind": "credential", "name": toks[i - 2].value, "value": val}))
        return
    if i >= 2 and toks[i - 1].value == "(" and toks[i - 2].kind == "id" and _CRED_NAME_RE.search(toks[i - 2].value):
        if val and not val.startswith("@") and len(val) >= 3:
            m.statements.append(Statement("literal", t.line, {"kind": "credential", "name": toks[i - 2].value, "value": val}))
        return
    # hardcoded file-system path: C:\... or \\server\share
    if len(val) >= 4 and not val.startswith("@") and _PATH_RE.match(val):
        m.statements.append(Statement("literal", t.line, {"kind": "path", "value": val[:200]}))
        return
    # company / dataAreaId comparisons:  curExt() == "usmf"  /  .DataAreaId == 'usmf'
    if i >= 2 and toks[i - 1].value in ("==", "!=") and (toks[i - 2].low == "dataareaid" or (toks[i - 2].value == ")" and i >= 4 and toks[i - 4].low == "curext")):
        m.statements.append(Statement("literal", t.line, {"kind": "company", "value": val[:40]}))


def _integrations(toks: list[Tok]) -> list[dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}
    i = 0
    n = len(toks)
    while i < n:
        t = toks[i]
        if t.kind == "id":
            q, nxt = _qualified(toks, i)
            ql = q.lower()
            for rx, kind, proto, label in INTEGRATION_PATTERNS:
                if re.search(rx, ql):
                    key = (kind, label)
                    if key not in found:
                        found[key] = {"kind": kind, "protocol": proto, "label": label, "symbol": q, "line": t.line, "count": 0}
                    found[key]["count"] += 1
                    break
            i = nxt
            continue
        i += 1
    return list(found.values())


# ------------------------------------------------------------------- XML / XPO source extraction


@dataclass
class SourceBlock:
    context: str  # declaration | method | datasource_method | control_method | datafield_method | xpo_method
    method: str | None
    owner: str | None  # data source / control / field owning the method (forms, entities)
    text: str
    base_line: int  # XML line of the first character of ``text``


_TAG_RE = re.compile(r"<(/?)([A-Za-z_][\w.\-:]*)([^>]*?)(/?)>")
_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def extract_source_blocks(xml_text: str) -> list[SourceBlock]:
    """Extract every X++ CDATA block (<Declaration>/<Source>) with its owning method/data source and XML line."""
    blocks: list[SourceBlock] = []
    # Mask CDATA so tags inside code are not scanned; remember positions.
    cdata = [(m.start(), m.end(), m.start(1), m.group(1)) for m in _CDATA_RE.finditer(xml_text)]
    if not cdata:
        return blocks
    # Tag scanning over the text between CDATA sections.
    stack: list[str] = []
    names: list[str | None] = []  # last <Name> text per stack depth
    pos = 0

    events: list[tuple[int, str, Any]] = []
    for start, end, cstart, ctext in cdata:
        events.append((start, "cdata", (end, cstart, ctext)))
    events.append((len(xml_text), "eof", None))
    for epos, ekind, payload in events:
        segment = xml_text[pos:epos]
        for tm in _TAG_RE.finditer(segment):
            closing, tag, _attrs, selfclose = tm.group(1), tm.group(2), tm.group(3), tm.group(4)
            tag = tag.split(":")[-1]
            if tag.startswith("?") or tag.startswith("!"):
                continue
            if closing:
                if tag in stack:
                    while stack and stack[-1] != tag:
                        stack.pop()
                        names.pop()
                    if stack:
                        stack.pop()
                        names.pop()
            elif not selfclose:
                stack.append(tag)
                names.append(None)
                if tag == "Name":
                    # capture the text of <Name>..</Name>
                    abs_start = pos + tm.end()
                    close = xml_text.find("</", abs_start)
                    if close != -1 and len(names) >= 2:
                        names[-2] = xml_text[abs_start:close].strip()
        if ekind == "cdata":
            end, cstart, ctext = payload
            parent = stack[-1] if stack else ""
            base_line = xml_text.count("\n", 0, cstart) + 1
            if parent in ("Declaration", "Source"):
                method_name = None
                owner = None
                ctx = "declaration" if parent == "Declaration" else "method"
                # find enclosing Method / DataSource / Control / Field
                for depth in range(len(stack) - 1, -1, -1):
                    tag = stack[depth]
                    if tag == "Method" and method_name is None:
                        method_name = names[depth]
                    elif tag in ("DataSource", "AxFormDataSource") and owner is None and method_name is not None:
                        owner = names[depth]
                        ctx = "datasource_method"
                    elif tag in ("Control", "AxFormControl") and owner is None and method_name is not None:
                        owner = names[depth]
                        ctx = "control_method"
                    elif tag in ("Field", "DataField") and owner is None and method_name is not None and ctx == "method":
                        owner = names[depth]
                        ctx = "datafield_method"
                if parent == "Source" and method_name is None:
                    method_name = None
                blocks.append(SourceBlock(ctx, method_name, owner, ctext, base_line))
            pos = end
        else:
            pos = epos
    return blocks


def extract_xpo_blocks(text: str) -> tuple[str | None, str | None, list[SourceBlock]]:
    """Best-effort extraction from AX 2012 .xpo exports: SOURCE #name ... ENDSOURCE blocks (lines prefixed '#')."""
    element_type = None
    element_name = None
    m = re.search(r"(?m)^\s*(CLASS|TABLE|FORM|QUERY|MAP|VIEW)\s+#(\w+)", text)
    if m:
        element_type = {"CLASS": "AxClass", "TABLE": "AxTable", "FORM": "AxForm", "QUERY": "AxQuery", "MAP": "AxMap", "VIEW": "AxView"}[m.group(1)]
        element_name = m.group(2)
    blocks: list[SourceBlock] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        sm = re.match(r"\s*SOURCE\s+#(\w+)", lines[i])
        if sm:
            name = sm.group(1)
            body = []
            start = i + 2
            i += 1
            while i < len(lines) and not re.match(r"\s*ENDSOURCE", lines[i]):
                ln = lines[i].lstrip()
                body.append(ln[1:] if ln.startswith("#") else ln)
                i += 1
            ctx = "declaration" if name.lower() == "classdeclaration" else "xpo_method"
            blocks.append(SourceBlock(ctx, None if ctx == "declaration" else name, None, "\n".join(body), start))
        i += 1
    return element_type, element_name, blocks


def shift_unit_lines(unit: CodeUnit, offset: int) -> None:
    """Translate block-relative line numbers to file line numbers (offset = base_line - 1)."""
    if offset == 0:
        return

    def fix_method(m: XMethod) -> None:
        m.line_start += offset
        m.line_end += offset
        for a in m.attributes:
            a.line += offset
        for s in m.statements:
            s.line += offset
            if "loops_in_tts" in s.data:
                s.data["loops_in_tts"] = [x + offset for x in s.data["loops_in_tts"]]
        m.references = [(a, b, c + offset) for a, b, c in m.references]

    for c in unit.classes:
        c.line_start += offset
        c.line_end += offset
        for a in c.attributes:
            a.line += offset
        for m in c.methods:
            fix_method(m)
    for m in unit.methods:
        fix_method(m)
    for it in unit.integrations:
        it["line"] += offset
    unit.errors = [_shift_err(e, offset) for e in unit.errors]


def _shift_err(e: str, offset: int) -> str:
    m = re.match(r"line (\d+):(.*)", e)
    if not m:
        return e
    return f"line {int(m.group(1)) + offset}:{m.group(2)}"


def extension_target(attrs: list[XAttr]) -> tuple[str, str, str | None] | None:
    """[ExtensionOf(classStr(X))] -> ('AxClass', 'X', None); formDataSourceStr(F, DS) -> ('AxForm','F','DS')."""
    for a in attrs:
        if a.name.lower() == "extensionof":
            for func, argv in a.refs:
                typ = INTRINSIC_TYPES.get(func)
                if typ and argv:
                    return typ, argv[0], (argv[1] if len(argv) > 1 else None)
            if a.args:
                return "AxClass", a.args[-1], None
    return None


def handler_targets(attrs: list[XAttr]) -> list[dict[str, Any]]:
    """Event-handler attributes -> [{'handler': kind, 'target_type', 'target', 'member', 'event'}]."""
    out = []
    for a in attrs:
        kind = HANDLER_ATTRS.get(a.name.lower())
        if not kind:
            continue
        target_type = target = member = None
        for func, argv in a.refs:
            typ = INTRINSIC_TYPES.get(func)
            if typ and argv and target is None:
                target_type, target = typ, argv[0]
                member = argv[1] if len(argv) > 1 else None
            elif typ and argv and member is None and len(argv) > 1:
                member = argv[1]
        event = None
        for k, v in enumerate(a.args):
            if "EventType" in v and k + 1 < len(a.args):
                event = a.args[k + 1]
        out.append({"handler": kind, "target_type": target_type, "target": target, "member": member, "event": event, "line": a.line})
    return out
