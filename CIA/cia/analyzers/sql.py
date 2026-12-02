"""SQL analyzer (pattern-based, dialect-tolerant: T-SQL, PostgreSQL/PL-pgSQL, MySQL, Oracle, SQLite).

Recovers schema objects (tables with columns and primary keys, views, procedures, functions,
triggers, indexes), foreign-key relations (inline REFERENCES, table constraints and ALTER TABLE),
DML usage and dynamic SQL. It is not a SQL parser: unusual syntax may be missed (file marked partial
only when statements could not be read at all).
"""

from __future__ import annotations

import re
from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, LanguageAnalyzer, LanguageResult, QualityRec, SymbolRec
from cia.analyzers.common import LineIndex, cap_long_lines, count_todos, strip_source

IDENT = r'(?:\[[^\]\n]+\]|"[^"\n]+"|`[^`\n]+`|[A-Za-z_#@$][\w#@$]*)'
QNAME = rf"{IDENT}(?:\s*\.\s*{IDENT}){{0,2}}"
CREATE_TABLE_RE = re.compile(
    rf"(?is)\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:GLOBAL\s+|LOCAL\s+)?(?:TEMP(?:ORARY)?\s+|UNLOGGED\s+|VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{QNAME})\s*\("
)
CREATE_OBJ_RE = re.compile(
    rf"(?is)\b(?:CREATE|ALTER)\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?(?:DEFINER\s*=\s*\S+\s+)?(?:EDITIONABLE\s+|NONEDITIONABLE\s+)?(?:MATERIALIZED\s+)?"
    rf"(?P<kind>VIEW|PROCEDURE|PROC|FUNCTION|TRIGGER|PACKAGE\s+BODY|PACKAGE|TYPE|SEQUENCE|SCHEMA)\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{QNAME})"
)
CREATE_INDEX_RE = re.compile(
    rf"(?is)\bCREATE\s+(?P<uniq>UNIQUE\s+)?(?:CLUSTERED\s+|NONCLUSTERED\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{QNAME})\s+ON\s+(?P<table>{QNAME})\s*\((?P<cols>[^)]*)\)"
)
ALTER_FK_RE = re.compile(
    rf"(?is)\bALTER\s+TABLE\s+(?:ONLY\s+)?(?P<table>{QNAME})\s+(?:WITH\s+(?:NO)?CHECK\s+)?ADD\s+(?:CONSTRAINT\s+{IDENT}\s+)?FOREIGN\s+KEY\s*\((?P<cols>[^)]*)\)\s*REFERENCES\s+(?P<ref>{QNAME})\s*(?:\((?P<refcols>[^)]*)\))?"
)
FK_RE = re.compile(rf"(?is)FOREIGN\s+KEY\s*\((?P<cols>[^)]*)\)\s*REFERENCES\s+(?P<ref>{QNAME})\s*(?:\((?P<refcols>[^)]*)\))?")
INLINE_REF_RE = re.compile(rf"(?is)\bREFERENCES\s+(?P<ref>{QNAME})\s*(?:\((?P<refcols>[^)]*)\))?")
DML_RE = re.compile(r"(?i)\b(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE\s+INTO|TRUNCATE\s+TABLE)\b")
DYNAMIC_RE = re.compile(r"(?i)\bEXEC(?:UTE)?\s*\(\s*@\w+|\bsp_executesql\b|\bEXECUTE\s+IMMEDIATE\b|\bEXECUTE\s+format\s*\(|\bPREPARE\s+\w+\s+FROM\b")
DEFAULT_SCHEMAS = {"dbo", "public", "main"}
CONSTRAINT_START = re.compile(r"(?i)^\s*(CONSTRAINT|PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK|INDEX|KEY|FULLTEXT|SPATIAL|EXCLUDE|PERIOD)\b")


def norm_ident(q: str) -> str:
    parts = [p.strip().strip('[]"`') for p in re.split(r"\s*\.\s*(?=(?:\[|\"|`|[A-Za-z_#@$]))", q.strip())]
    parts = [p for p in parts if p]
    if len(parts) >= 2 and parts[-2].lower() in DEFAULT_SCHEMAS:
        parts = parts[-1:]
    if len(parts) > 2:
        parts = parts[-2:]
    return ".".join(parts)


def _cols(s: str | None) -> list[str]:
    if not s:
        return []
    return [c.strip().strip('[]"`').split()[0] for c in s.split(",") if c.strip()]


def _match_paren(s: str, i: int) -> int:
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "(":
            depth += 1
        elif s[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return len(s) - 1


def _split_top(s: str) -> list[tuple[int, str]]:
    out, depth, start = [], 0, 0
    for i, c in enumerate(s):
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            out.append((start, s[start:i]))
            start = i + 1
    out.append((start, s[start:]))
    return out


def guess_dialect(code: str) -> str:
    low = code.lower()
    scores = {
        "tsql": len(re.findall(r"(?im)^\s*go\s*$", code)) * 3 + low.count("nvarchar") + low.count("identity(") + low.count("[dbo]") * 2 + low.count("begin tran"),
        "postgresql": low.count("$$") * 2 + low.count("serial") + low.count("language plpgsql") * 3 + low.count("::") + low.count("bigserial"),
        "mysql": low.count("`") // 2 + low.count("auto_increment") * 2 + low.count("engine=") * 2 + low.count("delimiter") * 2,
        "oracle": low.count("varchar2") * 2 + low.count("number(") + low.count("create or replace package") * 3 + low.count("nvl("),
        "sqlite": low.count("autoincrement") * 2 + low.count("without rowid") * 3,
    }
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else "ansi/unknown"


class SqlAnalyzer(LanguageAnalyzer):
    name = "sql-pattern"
    version = "1.0"
    languages = {"SQL"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max(max_len, 20000))
        _code_str, code = strip_source(src, "sql")  # comments blanked, string contents blanked
        li = LineIndex(src)
        dialect = guess_dialect(code)
        res.metrics["sql_dialect_guess"] = dialect
        tables: dict[str, dict] = {}
        for m in CREATE_TABLE_RE.finditer(code):
            name = norm_ident(m.group("name"))
            po = m.end() - 1
            pc = _match_paren(code, po)
            body = code[po + 1 : pc]
            columns: list[str] = []
            pk: list[str] = []
            line = li.line(m.start("name"))
            for off, item in _split_top(body):
                it = item.strip()
                if not it:
                    continue
                if CONSTRAINT_START.match(it):
                    pkm = re.search(r"(?is)PRIMARY\s+KEY\s*(?:CLUSTERED|NONCLUSTERED)?\s*\(([^)]*)\)", it)
                    if pkm:
                        pk.extend(_cols(pkm.group(1)))
                    fkm = FK_RE.search(it)
                    if fkm:
                        self._relation(res, name, fkm, li.line(po + 1 + off + (len(item) - len(item.lstrip()))))
                    continue
                cm = re.match(rf"\s*({IDENT})\s+(\S+)", it)
                if not cm:
                    continue
                col = cm.group(1).strip('[]"`')
                columns.append(col)
                if re.search(r"(?i)\bPRIMARY\s+KEY\b", it):
                    pk.append(col)
                rm = INLINE_REF_RE.search(it)
                if rm:
                    ref = norm_ident(rm.group("ref"))
                    self._add_relation(res, name, ref, [col], _cols(rm.group("refcols")), li.line(po + 1 + off + (len(item) - len(item.lstrip()))))
            tables[name] = {"columns": columns, "pk": pk}
            end = li.line(pc)
            res.symbols.append(SymbolRec(kind="table", name=name, line_start=line, line_end=end, qualified_name=name, length=end - line + 1,
                                         metadata={"columns": columns[:300], "primary_key": pk, "column_count": len(columns)}))
            res.components.append(ComponentRec(kind="db_table", name=name, line=line, confidence="high", detail=f"CREATE TABLE ({len(columns)} columns)",
                                               metadata={"columns": columns[:300], "primary_key": pk, "dialect": dialect, "source": "ddl"}))
            if not pk:
                res.quality.append(QualityRec(rule_id="SQL-NO-PRIMARY-KEY", category="maintainability", severity="low",
                                              message=f"table {name} declares no primary key in this file", line=line, basis="heuristic"))
        for m in ALTER_FK_RE.finditer(code):
            self._add_relation(res, norm_ident(m.group("table")), norm_ident(m.group("ref")), _cols(m.group("cols")), _cols(m.group("refcols")),
                               li.line(m.start()))
        objs = list(CREATE_OBJ_RE.finditer(code))
        starts = sorted([m.start() for m in objs] + [m.start() for m in CREATE_TABLE_RE.finditer(code)] + [m.start() for m in re.finditer(r"(?im)^\s*GO\s*$", code)])
        for m in objs:
            kind = re.sub(r"\s+", "_", m.group("kind").lower())
            kind = {"proc": "procedure", "package_body": "package"}.get(kind, kind)
            if kind == "schema":
                continue
            name = norm_ident(m.group("name"))
            nxt = next((s for s in starts if s > m.start()), len(code))
            body = code[m.start() : nxt]
            line = li.line(m.start("name"))
            end = li.line(max(m.start(), nxt - 1))
            meta: dict[str, Any] = {"dialect": dialect}
            cx = None
            if kind in ("procedure", "function", "trigger", "package"):
                cx = 1 + len(re.findall(r"(?i)\b(?:IF|WHILE|WHEN|LOOP|ELSIF|ELSEIF)\b", body))
                meta["complexity_method"] = "keyword_estimate"
                meta["dml"] = sorted({d.split()[0].upper() for d in DML_RE.findall(body)})
                if DYNAMIC_RE.search(body):
                    meta["dynamic_sql"] = True
                    res.notes.append(f"dynamic SQL in {kind} {name} (line {line}); executed statements cannot be resolved statically")
            if kind == "trigger":
                tm = re.search(rf"(?is)\bON\s+({QNAME})", body)
                if tm:
                    meta["table"] = norm_ident(tm.group(1))
            if kind == "view":
                meta["reads"] = sorted({norm_ident(t) for t in re.findall(rf"(?is)\b(?:FROM|JOIN)\s+({QNAME})", body)})[:50]
            res.symbols.append(SymbolRec(kind=kind, name=name, line_start=line, line_end=end, qualified_name=name, complexity=cx,
                                         length=end - line + 1, metadata=meta))
            if kind == "view":
                res.components.append(ComponentRec(kind="db_table", name=name, line=line, confidence="high", detail="VIEW",
                                                   metadata={"object": "view", "reads": meta.get("reads", []), "dialect": dialect}))
        for m in CREATE_INDEX_RE.finditer(code):
            res.symbols.append(SymbolRec(kind="index", name=norm_ident(m.group("name")), line_start=li.line(m.start("name")),
                                         qualified_name=norm_ident(m.group("name")),
                                         metadata={"table": norm_ident(m.group("table")), "columns": _cols(m.group("cols")), "unique": bool(m.group("uniq"))}))
        dml: dict[str, int] = {}
        for d in DML_RE.findall(code):
            k = d.split()[0].upper()
            dml[k] = dml.get(k, 0) + 1
        res.metrics["dml_keyword_counts"] = dml
        dyn = list(DYNAMIC_RE.finditer(code))
        res.metrics["dynamic_sql_count"] = len(dyn)
        for m in dyn[:20]:
            res.components.append(ComponentRec(kind="db_access", name="dynamic SQL", line=li.line(m.start()), confidence="high",
                                               detail=m.group(0).strip()[:60], metadata={"dynamic": True}))
        statements = len(re.findall(r";", code)) + len(re.findall(r"(?im)^\s*GO\s*$", code))
        res.metrics["statement_count_estimate"] = statements
        res.metrics["table_count"] = len(tables)
        res.metrics["todo_count"] = count_todos(text)
        if dml and not tables and not objs:
            res.components.append(ComponentRec(kind="db_access", name="SQL script", line=1, confidence="medium",
                                               detail=", ".join(f"{k}:{v}" for k, v in sorted(dml.items())), metadata={"operations": dml}))
        if text.strip() and statements == 0 and not tables and not objs and not dml:
            res.notes.append("no SQL statements recognised")
        return res

    def _relation(self, res: LanguageResult, table: str, fkm: re.Match[str], line: int) -> None:
        self._add_relation(res, table, norm_ident(fkm.group("ref")), _cols(fkm.group("cols")), _cols(fkm.group("refcols")), line)

    @staticmethod
    def _add_relation(res: LanguageResult, table: str, ref: str, cols: list[str], refcols: list[str], line: int) -> None:
        res.components.append(ComponentRec(kind="db_relation", name=f"{table}->{ref}", line=line, confidence="high", detail="FOREIGN KEY",
                                           metadata={"from_table": table, "to_table": ref, "columns": cols, "ref_columns": refcols, "source": "ddl"}))
