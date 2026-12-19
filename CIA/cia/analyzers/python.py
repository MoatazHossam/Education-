"""Python analyzer (parser-based, ``ast``) and Jupyter notebook analyzer.

The code is parsed, never imported or executed. Cyclomatic complexity follows McCabe as commonly
implemented for Python (radon's rules): 1 + if/elif/ternary + for/while (+1 for an ``else`` clause) +
except handlers (+1 for a try ``else``) + comprehension ``for``/``if`` + boolean operators
(values-1) + ``match`` cases + ``assert``. Nested functions and classes are measured separately.
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, ImportRec, LanguageAnalyzer, LanguageResult, QualityRec, SymbolRec
from cia.analyzers.common import ComponentCollector, count_todos, naming_summary, url_hosts

HTTP_VERBS = {"get", "post", "put", "delete", "patch", "head", "options"}
ROUTE_ATTRS = HTTP_VERBS | {"route", "api_route", "websocket", "add_api_route"}

DB_MODULES = {
    "sqlalchemy": "SQLAlchemy", "sqlmodel": "SQLModel", "django.db": "Django ORM", "psycopg2": "PostgreSQL (psycopg2)",
    "psycopg": "PostgreSQL (psycopg)", "asyncpg": "PostgreSQL (asyncpg)", "pymysql": "MySQL (PyMySQL)",
    "mysql.connector": "MySQL (connector)", "MySQLdb": "MySQL (MySQLdb)", "sqlite3": "SQLite", "pymongo": "MongoDB",
    "motor": "MongoDB (motor)", "mongoengine": "MongoDB (mongoengine)", "cx_Oracle": "Oracle", "oracledb": "Oracle",
    "pyodbc": "ODBC", "pymssql": "SQL Server", "peewee": "Peewee ORM", "tortoise": "Tortoise ORM",
    "elasticsearch": "Elasticsearch", "cassandra": "Cassandra", "neo4j": "Neo4j", "influxdb": "InfluxDB",
    "databases": "databases", "records": "records", "pony": "Pony ORM", "dataset": "dataset",
}
CACHE_MODULES = {"redis": "Redis", "aioredis": "Redis", "pymemcache": "Memcached", "memcache": "Memcached",
                 "cachetools": "in-process cache", "django.core.cache": "Django cache", "flask_caching": "Flask-Caching"}
QUEUE_MODULES = {"pika": "RabbitMQ", "aio_pika": "RabbitMQ", "kafka": "Kafka", "confluent_kafka": "Kafka",
                 "aiokafka": "Kafka", "azure.servicebus": "Azure Service Bus", "google.cloud.pubsub": "Google Pub/Sub",
                 "nats": "NATS", "paho.mqtt": "MQTT", "kombu": "Kombu", "zmq": "ZeroMQ", "rq": "RQ (Redis queue)"}
BACKGROUND_MODULES = {"celery": "Celery", "apscheduler": "APScheduler", "schedule": "schedule", "dramatiq": "Dramatiq",
                      "huey": "Huey", "rq": "RQ", "crontab": "crontab", "arq": "arq"}
AUTH_MODULES = {"jwt": "JWT (PyJWT)", "jose": "JWT (python-jose)", "authlib": "Authlib (OAuth/OIDC)",
                "flask_login": "Flask-Login", "flask_jwt_extended": "Flask-JWT-Extended", "django.contrib.auth": "Django auth",
                "rest_framework.permissions": "DRF permissions", "rest_framework_simplejwt": "DRF SimpleJWT",
                "passlib": "passlib", "bcrypt": "bcrypt", "oauthlib": "oauthlib", "msal": "MSAL (Azure AD)",
                "fastapi.security": "FastAPI security", "ldap3": "LDAP", "onelogin": "SAML"}
INTEGRATION_MODULES = {"requests": "HTTP (requests)", "httpx": "HTTP (httpx)", "aiohttp": "HTTP (aiohttp)",
                       "urllib.request": "HTTP (urllib)", "urllib3": "HTTP (urllib3)", "http.client": "HTTP (http.client)",
                       "boto3": "AWS SDK", "botocore": "AWS SDK", "azure": "Azure SDK", "google.cloud": "Google Cloud SDK",
                       "stripe": "Stripe", "twilio": "Twilio", "sendgrid": "SendGrid", "smtplib": "SMTP",
                       "paramiko": "SSH (paramiko)", "ftplib": "FTP", "grpc": "gRPC", "zeep": "SOAP (zeep)",
                       "suds": "SOAP (suds)", "slack_sdk": "Slack", "openai": "OpenAI API", "anthropic": "Anthropic API",
                       "ldap3": "LDAP", "pysftp": "SFTP", "websockets": "WebSocket", "socketio": "Socket.IO",
                       "firebase_admin": "Firebase", "pysnmp": "SNMP", "xmlrpc.client": "XML-RPC"}
LOGGING_MODULES = {"logging": "logging", "loguru": "loguru", "structlog": "structlog", "logbook": "logbook"}
TEST_MODULES = {"pytest": "pytest", "unittest": "unittest", "nose": "nose", "hypothesis": "hypothesis", "behave": "behave"}
HTTP_CLIENT_FUNCS = {"get", "post", "put", "delete", "patch", "head", "request", "urlopen", "Request", "stream", "options"}
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
SQL_RE = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|EXEC|CALL|WITH)\b", re.I)


def _match_module(mod: str, table: dict[str, str]) -> str | None:
    for key, label in table.items():
        if mod == key or mod.startswith(key + "."):
            return label
    return None


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func) + "()"
    return ""


class _Complexity(ast.NodeVisitor):
    """McCabe complexity of one function body (nested defs/classes excluded)."""

    def __init__(self) -> None:
        self.value = 1
        self.max_nesting = 0
        self._depth = 0

    def _block(self, node: ast.AST, extra: int = 0) -> None:
        self.value += extra
        self._depth += 1
        self.max_nesting = max(self.max_nesting, self._depth)
        self.generic_visit(node)
        self._depth -= 1

    def visit_FunctionDef(self, node: ast.AST) -> None:  # nested function: separate unit
        return

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_If(self, node: ast.If) -> None:
        self._block(node, 1)

    def visit_For(self, node: ast.For) -> None:
        self._block(node, 1 + (1 if node.orelse else 0))

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        self._block(node, 1 + (1 if node.orelse else 0))

    def visit_Try(self, node: ast.Try) -> None:
        self._block(node, len(node.handlers) + (1 if node.orelse else 0))

    visit_TryStar = visit_Try

    def visit_With(self, node: ast.With) -> None:
        self._block(node, 0)

    visit_AsyncWith = visit_With

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.value += 1
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self.value += len(node.values) - 1
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.value += 1 + len(node.ifs)
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        self.value += 1
        self.generic_visit(node)

    def visit_Match(self, node: ast.AST) -> None:
        self._depth += 1
        self.max_nesting = max(self.max_nesting, self._depth)
        self.value += len(getattr(node, "cases", []))
        self.generic_visit(node)
        self._depth -= 1


class PythonAnalyzer(LanguageAnalyzer):
    name = "python-ast"
    version = "1.0"
    languages = {"Python"}
    default_method = "parser"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        try:
            tree = ast.parse(text, filename=task.rel_path, type_comments=False)
        except SyntaxError as exc:
            res = self._fallback(text, task)
            res.notes.insert(0, f"Python syntax error at line {exc.lineno} (possibly Python 2 or invalid code); pattern-based fallback used")
            return res
        except (ValueError, RecursionError, MemoryError, TypeError) as exc:
            res = self._fallback(text, task)
            res.notes.insert(0, f"Python parser failed ({type(exc).__name__}); pattern-based fallback used")
            return res
        v = _Visitor(task, text)
        try:
            v.visit(tree)
        except RecursionError:
            res = self._fallback(text, task)
            res.notes.insert(0, "AST too deeply nested; pattern-based fallback used")
            return res
        res = LanguageResult(method="parser")
        res.symbols = v.symbols
        res.imports = v.imports
        v.finish()
        res.components = v.comps.items
        res.quality = v.quality
        m = v.metrics
        res.metrics = m
        m["todo_count"] = count_todos(text)
        m["function_count"] = sum(1 for s in v.symbols if s.kind in ("function", "method"))
        m["class_count"] = sum(1 for s in v.symbols if s.kind == "class")
        cx = [s.complexity for s in v.symbols if s.complexity is not None]
        if cx:
            m["avg_complexity"] = round(sum(cx) / len(cx), 2)
            m["max_complexity"] = max(cx)
        m["complexity_method"] = "mccabe_ast"
        m["naming"] = naming_summary(s.name for s in v.symbols if s.kind in ("function", "method"))
        try:
            from radon.metrics import mi_visit

            m["maintainability_index"] = round(float(mi_visit(text, True)), 2)
            m["maintainability_index_tool"] = "radon"
        except Exception:  # radon may fail on unusual code; MI is optional
            pass
        return res

    def _fallback(self, text: str, task: FileTask) -> LanguageResult:
        res = LanguageResult(method="pattern", partial=True)
        lines = text.splitlines()
        cls_stack: list[tuple[int, str]] = []
        for i, ln in enumerate(lines, 1):
            if len(ln) > 2000:
                continue
            indent = len(ln) - len(ln.lstrip())
            while cls_stack and indent <= cls_stack[-1][0] and ln.strip():
                cls_stack.pop()
            m = re.match(r"\s*class\s+([A-Za-z_]\w*)", ln)
            if m:
                res.symbols.append(SymbolRec(kind="class", name=m.group(1), line_start=i, qualified_name=m.group(1),
                                             metadata={"extraction": "pattern"}))
                cls_stack.append((indent, m.group(1)))
                continue
            m = re.match(r"\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", ln)
            if m:
                parent = cls_stack[-1][1] if cls_stack and indent > cls_stack[-1][0] else None
                res.symbols.append(SymbolRec(kind="method" if parent else "function", name=m.group(1), line_start=i, parent=parent,
                                             qualified_name=f"{parent}.{m.group(1)}" if parent else m.group(1),
                                             metadata={"extraction": "pattern"}))
                continue
            m = re.match(r"\s*from\s+(\.*[\w.]*)\s+import\s+(.+)", ln)
            if m:
                mod = m.group(1)
                res.imports.append(ImportRec(module=mod.lstrip(".") or ".", line=i, kind="from", is_relative=mod.startswith("."),
                                             names=[n.strip() for n in m.group(2).split(",") if n.strip()][:30]))
                continue
            m = re.match(r"\s*import\s+([\w.]+(?:\s*,\s*[\w.]+)*)", ln)
            if m:
                for mod in m.group(1).split(","):
                    res.imports.append(ImportRec(module=mod.strip(), line=i, kind="import"))
            if re.match(r"\s*if\s+__name__\s*==\s*['\"]__main__['\"]", ln):
                res.components.append(ComponentRec(kind="entry_point", name="__main__ guard", line=i, confidence="high"))
            if re.match(r"\s*print\s+[^(=]", ln):
                res.metrics["python2_print_statements"] = res.metrics.get("python2_print_statements", 0) + 1
        res.metrics["todo_count"] = count_todos(text)
        res.metrics["complexity_method"] = "unavailable (syntax error)"
        return res


class _Visitor(ast.NodeVisitor):
    def __init__(self, task: FileTask, text: str) -> None:
        self.task = task
        self.text = text
        self.symbols: list[SymbolRec] = []
        self.imports: list[ImportRec] = []
        self.comps = ComponentCollector()
        self.quality: list[QualityRec] = []
        self.metrics: dict[str, Any] = {
            "try_count": 0, "except_handlers": 0, "bare_except": 0, "broad_except": 0, "swallowed_exceptions": 0,
            "raise_count": 0, "log_calls": 0, "print_calls": 0, "test_count": 0,
        }
        self._stack: list[tuple[str, str]] = []  # (kind, name)
        self._modules: set[str] = set()
        self._aliases: dict[str, str] = {}
        self._router_prefix: dict[str, str] = {}
        self._first_lines: dict[str, int] = {}
        self._log_frameworks: dict[str, int] = {}
        self._is_test_file = task.is_test or bool(re.match(r"(test_.*|.*_test|conftest)\.py$", task.filename))

    # ----------------------------------------------------------------- helpers
    def _qual(self, name: str) -> str:
        return ".".join([n for _, n in self._stack] + [name])

    def _framework(self) -> str:
        if any(m == "fastapi" or m.startswith("fastapi.") for m in self._modules):
            return "FastAPI"
        if any(m == "flask" or m.startswith("flask") for m in self._modules):
            return "Flask"
        if any(m.startswith("django") or m.startswith("rest_framework") for m in self._modules):
            return "Django"
        if any(m.startswith(("starlette", "aiohttp", "sanic", "bottle", "tornado", "falcon", "pyramid", "quart", "litestar")) for m in self._modules):
            return next(m.split(".")[0] for m in self._modules if m.startswith(("starlette", "aiohttp", "sanic", "bottle", "tornado", "falcon", "pyramid", "quart", "litestar")))
        return "Python web"

    def _register_module(self, mod: str, line: int) -> None:
        self._modules.add(mod)
        for table, kind in ((DB_MODULES, "db_access"), (CACHE_MODULES, "cache"), (QUEUE_MODULES, "queue"),
                            (BACKGROUND_MODULES, "background_job"), (AUTH_MODULES, "auth"), (INTEGRATION_MODULES, "integration")):
            label = _match_module(mod, table)
            if label:
                self.comps.add(ComponentRec(kind=kind, name=label, line=line, detail=f"import {mod}", confidence="medium",
                                            metadata={"evidence": "import", "module": mod}))
        lab = _match_module(mod, LOGGING_MODULES)
        if lab:
            self._log_frameworks.setdefault(lab, line)
        lab = _match_module(mod, TEST_MODULES)
        if lab:
            self.metrics.setdefault("test_frameworks", [])
            if lab not in self.metrics["test_frameworks"]:
                self.metrics["test_frameworks"].append(lab)

    # ----------------------------------------------------------------- imports
    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.imports.append(ImportRec(module=a.name, line=node.lineno, kind="import", names=[a.asname] if a.asname else []))
            if a.asname:
                self._aliases[a.asname] = a.name
            self._register_module(a.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        names = [a.name for a in node.names][:50]
        rel = (node.level or 0) > 0
        self.imports.append(ImportRec(module=("." * (node.level or 0)) + mod if rel else mod, line=node.lineno, kind="from",
                                      names=names, is_relative=rel))
        if not rel and mod:
            self._register_module(mod, node.lineno)
            for a in node.names:
                self._aliases[a.asname or a.name] = f"{mod}.{a.name}"
                self._register_module(f"{mod}.{a.name}", node.lineno)

    # ----------------------------------------------------------------- definitions
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        bases = [_dotted(b) for b in node.bases]
        parent = self._stack[-1][1] if self._stack else None
        meta: dict[str, Any] = {"bases": bases[:10], "decorators": [_dotted(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list][:10]}
        methods = sum(1 for b in node.body if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)))
        meta["methods"] = methods
        self.symbols.append(SymbolRec(kind="class", name=node.name, line_start=node.lineno, line_end=getattr(node, "end_lineno", None),
                                      qualified_name=self._qual(node.name), parent=parent,
                                      length=(getattr(node, "end_lineno", node.lineno) - node.lineno + 1), metadata=meta))
        self._orm_model(node, bases)
        if any(b.endswith("TestCase") for b in bases) or (self._is_test_file and node.name.startswith("Test")):
            self.comps.add(ComponentRec(kind="test", name=node.name, line=node.lineno, detail="test class", confidence="high",
                                        metadata={"framework": "unittest" if any(b.endswith("TestCase") for b in bases) else "pytest"}))
        self._stack.append(("class", node.name))
        self.generic_visit(node)
        self._stack.pop()

    def _func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        in_class = bool(self._stack) and self._stack[-1][0] == "class"
        cv = _Complexity()
        for stmt in node.body:
            cv.visit(stmt)
        args = node.args
        params = len(args.posonlyargs) + len(args.args) + len(args.kwonlyargs) + (1 if args.vararg else 0) + (1 if args.kwarg else 0)
        if in_class and (args.posonlyargs or args.args):
            first = (args.posonlyargs + args.args)[0].arg
            if first in ("self", "cls"):
                params -= 1
        decorators = [_dotted(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list]
        end = getattr(node, "end_lineno", node.lineno)
        meta: dict[str, Any] = {"decorators": decorators[:10], "async": isinstance(node, ast.AsyncFunctionDef), "complexity_method": "mccabe_ast"}
        if ast.get_docstring(node):
            meta["has_docstring"] = True
        self.symbols.append(SymbolRec(kind="method" if in_class else "function", name=node.name, line_start=node.lineno, line_end=end,
                                      qualified_name=self._qual(node.name), parent=self._stack[-1][1] if self._stack else None,
                                      complexity=cv.value, length=end - node.lineno + 1, nesting=cv.max_nesting, params=params,
                                      metadata=meta))
        self._routes_from_decorators(node)
        if node.name.startswith("test") and (self._is_test_file or in_class):
            self.metrics["test_count"] += 1
            self.comps.add(ComponentRec(kind="test", name=self._qual(node.name), line=node.lineno, detail="test function", confidence="high",
                                        metadata={"framework": "pytest" if not in_class else "unittest/pytest"}))
        if node.name == "main" and not self._stack:
            self.comps.add(ComponentRec(kind="entry_point", name="main()", line=node.lineno, confidence="medium", detail="module-level main()"))
        for d in node.decorator_list:
            dn = _dotted(d.func if isinstance(d, ast.Call) else d)
            low = dn.lower()
            if low.endswith(("task", "shared_task", "periodic_task")) or ".scheduled_job" in low or low.endswith("scheduled_job"):
                self.comps.add(ComponentRec(kind="background_job", name=self._qual(node.name), line=node.lineno, detail=f"@{dn}",
                                            confidence="high", metadata={"decorator": dn}))
            if any(k in low for k in ("login_required", "permission_required", "jwt_required", "requires_auth", "authenticated", "permission_classes", "auth_required")):
                self.comps.add(ComponentRec(kind="auth", name=f"@{dn}", line=node.lineno, detail=f"protects {self._qual(node.name)}",
                                            confidence="high", metadata={"decorator": dn, "target": self._qual(node.name)}))
            if dn.endswith("csrf_exempt"):
                self.comps.add(ComponentRec(kind="auth", name="@csrf_exempt", line=node.lineno, detail=f"CSRF protection disabled for {self._qual(node.name)}",
                                            confidence="high", metadata={"decorator": dn}))
        self._stack.append(("function", node.name))
        self.generic_visit(node)
        self._stack.pop()

    visit_FunctionDef = _func
    visit_AsyncFunctionDef = _func

    def _routes_from_decorators(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for d in node.decorator_list:
            if not isinstance(d, ast.Call) or not isinstance(d.func, ast.Attribute):
                continue
            attr = d.func.attr
            if attr not in ROUTE_ATTRS:
                continue
            path = _const_str(d.args[0]) if d.args else None
            if path is None:
                for kw in d.keywords:
                    if kw.arg in ("path", "rule", "url"):
                        path = _const_str(kw.value)
            if path is None:
                continue
            owner = _dotted(d.func.value)
            methods: list[str] = []
            if attr in HTTP_VERBS:
                methods = [attr.upper()]
            else:
                for kw in d.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                        methods = [str(_const_str(e)).upper() for e in kw.value.elts if _const_str(e)]
                if attr == "websocket":
                    methods = ["WEBSOCKET"]
                methods = methods or ["GET"]
            prefix = self._router_prefix.get(owner, "")
            full = (prefix.rstrip("/") + "/" + path.lstrip("/")) if prefix else path
            for meth in methods:
                self.comps.add(ComponentRec(kind="endpoint", name=f"{meth} {full}", line=d.lineno, confidence="high",
                                            detail=f"handler {self._qual(node.name)}",
                                            metadata={"method": meth, "path": full, "framework": self._framework(),
                                                      "handler": self._qual(node.name), "router": owner}))
        dnames = [_dotted(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list]
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and _dotted(d.func).endswith("api_view"):
                methods = []
                if d.args and isinstance(d.args[0], (ast.List, ast.Tuple)):
                    methods = [str(_const_str(e)).upper() for e in d.args[0].elts if _const_str(e)]
                for meth in methods or ["GET"]:
                    self.comps.add(ComponentRec(kind="endpoint", name=f"{meth} (view {node.name})", line=d.lineno, confidence="medium",
                                                detail="Django REST framework @api_view; URL defined in urls.py",
                                                metadata={"method": meth, "framework": "Django REST framework", "handler": self._qual(node.name)}))
        _ = dnames

    def _orm_model(self, node: ast.ClassDef, bases: list[str]) -> None:
        mods = "".join(self._modules)
        tablename = None  # SQLAlchemy __tablename__
        odoo_name = None  # Odoo _name / _inherit (its "table" identity, e.g. 'sale.order')
        is_sqla = False
        is_odoo = False
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                tid = stmt.targets[0].id
                if tid == "__tablename__":
                    tablename = _const_str(stmt.value)
                    is_sqla = True
                elif tid in ("_name", "_inherit"):
                    is_odoo = True
                    if odoo_name is None:
                        odoo_name = _const_str(stmt.value)
        # Odoo models inherit models.Model / TransientModel / AbstractModel - the same models.Model base as
        # Django - so they are told apart by the odoo import and the _name/_inherit attributes.
        base_is_model = any(b.endswith(("models.Model", "models.TransientModel", "models.AbstractModel")) for b in bases)
        if base_is_model and (is_odoo or "odoo" in mods or "openerp" in mods):
            is_odoo = True
        is_django = not is_odoo and any(b.endswith("models.Model") or (b == "Model" and "django.db" in mods) for b in bases)
        if any(b in ("Base", "DeclarativeBase", "db.Model", "SQLModel") or b.endswith(".Base") for b in bases) and (tablename or "sqlalchemy" in mods or "sqlmodel" in mods):
            is_sqla = True
        if not (is_django or is_sqla or is_odoo):
            return
        orm = "Odoo" if is_odoo else ("Django" if is_django else "SQLAlchemy")
        table = odoo_name or tablename or node.name
        fields: list[str] = []
        for stmt in node.body:
            target = None
            value = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                target, value = stmt.targets[0].id, stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                target, value = stmt.target.id, stmt.value
            if target is None or target.startswith("__"):
                continue
            call_name = _dotted(value.func) if isinstance(value, ast.Call) else ""
            parts = call_name.split(".")
            last = parts[-1]
            via_fields = len(parts) >= 2 and parts[-2] == "fields"  # Odoo: fields.Char(...), fields.Many2one(...)
            if is_django and (last.endswith("Field") or last in ("ForeignKey", "OneToOneField", "ManyToManyField")):
                fields.append(target)
            elif is_sqla and (last in ("Column", "mapped_column", "relationship", "Field") or value is None):
                fields.append(target)
            elif is_odoo and via_fields:
                fields.append(target)
            if isinstance(value, ast.Call):
                target_table = None
                if is_odoo and via_fields and last in ("Many2one", "One2many", "Many2many") and value.args:
                    target_table = _const_str(value.args[0])  # Odoo comodel_name, e.g. 'res.partner'
                elif last in ("ForeignKey", "OneToOneField", "ManyToManyField") and value.args:
                    target_table = _const_str(value.args[0]) or _dotted(value.args[0])
                for a in value.args:
                    if isinstance(a, ast.Call) and _dotted(a.func).split(".")[-1] == "ForeignKey" and a.args:
                        ref = _const_str(a.args[0])
                        if ref:
                            target_table = ref.split(".")[0]
                for kw in value.keywords:
                    if kw.arg in ("foreign_key", "comodel_name"):
                        ref = _const_str(kw.value)
                        if ref:
                            target_table = ref if is_odoo else ref.split(".")[0]
                if target_table:
                    self.comps.add(ComponentRec(kind="db_relation", name=f"{table}->{target_table}", line=stmt.lineno, confidence="high",
                                                detail=f"{orm} relation field {target}",
                                                metadata={"from_table": table, "to_table": target_table, "columns": [target],
                                                          "relation": last, "orm": orm}))
        self.comps.add(ComponentRec(kind="db_table", name=table, line=node.lineno, confidence="high",
                                    detail=f"{orm} model {node.name}",
                                    metadata={"orm": orm, "model": node.name, "name": table, "columns": fields[:200]}))

    # ----------------------------------------------------------------- statements / calls
    def visit_Try(self, node: ast.Try) -> None:
        self.metrics["try_count"] += 1
        for h in node.handlers:
            self.metrics["except_handlers"] += 1
            if h.type is None:
                self.metrics["bare_except"] += 1
                self.quality.append(QualityRec(rule_id="PY-BARE-EXCEPT", category="error_handling", severity="medium",
                                               message="bare 'except:' catches every exception including SystemExit/KeyboardInterrupt",
                                               line=h.lineno, basis="measured"))
            elif _dotted(h.type) in ("Exception", "BaseException"):
                self.metrics["broad_except"] += 1
            if all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in h.body):
                self.metrics["swallowed_exceptions"] += 1
                self.quality.append(QualityRec(rule_id="PY-SWALLOWED-EXCEPTION", category="error_handling", severity="medium",
                                               message="exception handler silently ignores the error (only 'pass')",
                                               line=h.lineno, basis="measured"))
        self.generic_visit(node)

    visit_TryStar = visit_Try

    def visit_Raise(self, node: ast.Raise) -> None:
        self.metrics["raise_count"] += 1
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        t = node.test
        if (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__"
                and t.comparators and _const_str(t.comparators[0]) == "__main__"):
            self.comps.add(ComponentRec(kind="entry_point", name="__main__ guard", line=node.lineno, confidence="high",
                                        detail="if __name__ == '__main__'"))
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        # FastAPI/Flask routers with a prefix: router = APIRouter(prefix="/items") / Blueprint(..., url_prefix="/x")
        if isinstance(node.value, ast.Call) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            fn = _dotted(node.value.func).split(".")[-1]
            if fn in ("APIRouter", "Blueprint"):
                for kw in node.value.keywords:
                    if kw.arg in ("prefix", "url_prefix"):
                        p = _const_str(kw.value)
                        if p:
                            self._router_prefix[node.targets[0].id] = p
            if fn in ("Flask", "FastAPI", "Quart", "Starlette", "Sanic", "Litestar"):
                self.comps.add(ComponentRec(kind="entry_point", name=f"{fn} application '{node.targets[0].id}'", line=node.lineno,
                                            confidence="high", detail=f"{node.targets[0].id} = {fn}(...)", metadata={"framework": fn}))
        if (self.task.filename == "urls.py" or self.task.filename.endswith("urls.py")) and any(
            isinstance(t, ast.Name) and t.id == "urlpatterns" for t in node.targets
        ):
            self._django_urls(node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name) and node.target.id == "urlpatterns":
            self._django_urls(node.value)
        self.generic_visit(node)

    def _django_urls(self, value: ast.AST) -> None:
        for call in ast.walk(value):
            if isinstance(call, ast.Call):
                fn = _dotted(call.func).split(".")[-1]
                if fn in ("path", "re_path", "url") and call.args:
                    route = _const_str(call.args[0])
                    if route is None:
                        continue
                    view = _dotted(call.args[1]) if len(call.args) > 1 else ""
                    if view.endswith("include()") or view == "include()" or (len(call.args) > 1 and isinstance(call.args[1], ast.Call) and _dotted(call.args[1].func).endswith("include")):
                        target = _const_str(call.args[1].args[0]) if isinstance(call.args[1], ast.Call) and call.args[1].args else None
                        self.comps.add(ComponentRec(kind="endpoint", name=f"ANY /{route.lstrip('^/')} (include)", line=call.lineno,
                                                    confidence="medium", detail=f"includes {target or 'urlconf'}",
                                                    metadata={"method": "ANY", "path": "/" + route.lstrip("^/"), "framework": "Django",
                                                              "include": target}))
                        continue
                    self.comps.add(ComponentRec(kind="endpoint", name=f"ANY /{route.lstrip('^/')}", line=call.lineno, confidence="high",
                                                detail=f"view {view}", metadata={"method": "ANY", "path": "/" + route.lstrip("^/"),
                                                                                  "framework": "Django", "handler": view, "regex": fn != "path"}))

    def visit_Call(self, node: ast.Call) -> None:
        fn = _dotted(node.func)
        last = fn.split(".")[-1] if fn else ""
        base = fn.rsplit(".", 1)[0] if "." in fn else ""
        root = fn.split(".")[0] if fn else ""
        resolved_root = self._aliases.get(root, root)
        # configuration references (names only)
        if fn in ("os.getenv", "getenv", "os.environ.get", "environ.get", "os.environ.setdefault", "config", "env", "env.str",
                  "env.int", "env.bool", "decouple.config") and node.args:
            name = _const_str(node.args[0])
            if name and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.\-]{0,100}", name):
                self.comps.add(ComponentRec(kind="config_ref", name=name, line=node.lineno, detail=fn, confidence="high",
                                            metadata={"accessor": fn}))
        # HTTP client calls -> integrations
        if last in HTTP_CLIENT_FUNCS and (resolved_root in ("requests", "httpx", "urllib", "urllib3", "aiohttp", "session", "client")
                                          or base.endswith(("requests", "httpx", "session", "client", "Session", "AsyncClient", "Client", "request"))
                                          or fn in ("urlopen", "urllib.request.urlopen")):
            url = _const_str(node.args[0]) if node.args else None
            if url is None:
                for kw in node.keywords:
                    if kw.arg == "url":
                        url = _const_str(kw.value)
            hosts = url_hosts(url) if url else []
            name = hosts[0][0] if hosts else (f"{resolved_root} call" if resolved_root in ("requests", "httpx", "aiohttp", "urllib3") else None)
            if name:
                self.comps.add(ComponentRec(kind="integration", name=name, line=node.lineno, confidence="high" if hosts else "medium",
                                            detail=f"{fn}({'URL' if url else '...'})",
                                            metadata={"client": fn, "method": last.upper() if last in HTTP_VERBS else last, "protocol": "HTTP"}))
        # raw SQL / ORM usage
        if last in ("execute", "executemany", "executescript", "raw", "text", "mogrify", "fetch", "fetchrow", "fetchval") and node.args:
            sql = _const_str(node.args[0])
            if sql and SQL_RE.match(sql):
                op = SQL_RE.match(sql).group(1).upper()
                self.comps.add(ComponentRec(kind="db_access", name="raw SQL", line=node.lineno, confidence="high",
                                            detail=f"{op} via {fn}", metadata={"operation": op, "api": fn,
                                                                                "dynamic": isinstance(node.args[0], ast.JoinedStr)}))
            elif node.args and isinstance(node.args[0], (ast.BinOp, ast.JoinedStr)) and last in ("execute", "executemany", "raw"):
                self.comps.add(ComponentRec(kind="db_access", name="dynamic SQL", line=node.lineno, confidence="medium",
                                            detail=f"SQL built at runtime passed to {fn}", metadata={"api": fn, "dynamic": True}))
        if last in ("objects",) or ".objects." in fn:
            self.comps.add(ComponentRec(kind="db_access", name="Django ORM", line=node.lineno, confidence="medium", detail=fn,
                                        metadata={"orm": "Django"}))
        if fn in ("create_engine", "sqlalchemy.create_engine", "sessionmaker", "psycopg2.connect", "pymysql.connect", "sqlite3.connect",
                  "pymongo.MongoClient", "MongoClient", "pyodbc.connect", "cx_Oracle.connect", "oracledb.connect", "asyncpg.connect",
                  "asyncpg.create_pool", "redis.Redis", "Redis", "redis.StrictRedis"):
            kind = "cache" if "edis" in fn else "db_access"
            self.comps.add(ComponentRec(kind=kind, name=fn, line=node.lineno, confidence="high", detail="connection created",
                                        metadata={"api": fn}))
        # logging
        if last in LOG_METHODS and (root in ("logging", "logger", "log", "LOGGER", "LOG", "_logger", "_log", "self") or "log" in base.lower()):
            self.metrics["log_calls"] += 1
        if fn == "print":
            self.metrics["print_calls"] += 1
        if fn in ("app.run", "uvicorn.run", "web.run_app", "serve", "waitress.serve", "execute_from_command_line"):
            self.comps.add(ComponentRec(kind="entry_point", name=f"{fn}()", line=node.lineno, confidence="high", detail="server start"))
        if last in ("add_job", "add_periodic_task", "every") or fn.endswith("beat_schedule"):
            self.comps.add(ComponentRec(kind="background_job", name=fn, line=node.lineno, confidence="medium", detail="scheduled job registration"))
        if last == "add_url_rule" and node.args:
            path = _const_str(node.args[0])
            if path:
                self.comps.add(ComponentRec(kind="endpoint", name=f"ANY {path}", line=node.lineno, confidence="high",
                                            detail="Flask add_url_rule", metadata={"method": "ANY", "path": path, "framework": "Flask"}))
        if last == "register" and base.endswith("router") and node.args:
            prefix = _const_str(node.args[0])
            if prefix is not None:
                self.comps.add(ComponentRec(kind="endpoint", name=f"ANY /{prefix.lstrip('^/')} (viewset)", line=node.lineno, confidence="medium",
                                            detail="DRF router.register", metadata={"method": "ANY", "path": "/" + prefix.lstrip("^/"),
                                                                                     "framework": "Django REST framework"}))
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if _dotted(node.value) in ("os.environ", "environ"):
            name = _const_str(node.slice)
            if name:
                self.comps.add(ComponentRec(kind="config_ref", name=name, line=node.lineno, detail="os.environ[...]", confidence="high",
                                            metadata={"accessor": "os.environ"}))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and "://" in node.value and len(node.value) < 2000:
            for host, _ in url_hosts(node.value)[:3]:
                self.comps.add(ComponentRec(kind="integration", name=host, line=getattr(node, "lineno", None), confidence="low",
                                            detail="URL literal", metadata={"evidence": "url_literal", "protocol": "HTTP"}))

    def finish(self) -> None:
        for fw, line in self._log_frameworks.items():
            self.comps.add(ComponentRec(kind="logging", name=fw, line=line, confidence="high",
                                        metadata={"framework": fw, "log_calls": self.metrics["log_calls"], "print_calls": self.metrics["print_calls"]}))
        if self.metrics["try_count"] or self.metrics["raise_count"]:
            self.comps.add(ComponentRec(kind="error_handling", name="exception handling", line=None, confidence="high",
                                        metadata={k: self.metrics[k] for k in ("try_count", "except_handlers", "bare_except", "broad_except",
                                                                               "swallowed_exceptions", "raise_count")}))


class NotebookAnalyzer(LanguageAnalyzer):
    """Jupyter notebooks: code cells are concatenated and parsed (never executed).

    Line numbers refer to the concatenated code of all code cells, not to the .ipynb JSON file;
    ``metadata.cell`` gives the cell index."""

    name = "notebook-ast"
    version = "1.0"
    languages = {"Jupyter Notebook"}
    default_method = "parser"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        try:
            nb = json.loads(text)
        except ValueError as exc:
            return LanguageResult(method="parser", partial=True, notes=[f"invalid notebook JSON: {exc}"])
        cells = nb.get("cells") if isinstance(nb, dict) else None
        if cells is None and isinstance(nb, dict):  # nbformat 3
            cells = [c for ws in nb.get("worksheets", []) for c in ws.get("cells", [])]
        code_lines: list[str] = []
        cell_of_line: list[int] = []
        md_cells = code_cells = 0
        for idx, c in enumerate(cells or []):
            if not isinstance(c, dict):
                continue
            src = c.get("source") if "source" in c else c.get("input", "")
            src = "".join(src) if isinstance(src, list) else str(src or "")
            if c.get("cell_type") == "code":
                code_cells += 1
                for ln in src.splitlines():
                    s = ln.lstrip()
                    # IPython magics / shell escapes are not Python: keep the line count, neutralise the content
                    code_lines.append(("# " + ln) if s.startswith(("%", "!", "?")) else ln)
                    cell_of_line.append(idx)
                code_lines.append("")
                cell_of_line.append(idx)
            elif c.get("cell_type") == "markdown":
                md_cells += 1
        code = "\n".join(code_lines)
        res = PythonAnalyzer().analyze(code, task, settings)
        res.notes.append("line numbers refer to the concatenated code cells of the notebook")
        for s in res.symbols:
            if s.line_start and 0 < s.line_start <= len(cell_of_line):
                s.metadata["cell"] = cell_of_line[s.line_start - 1]
        res.metrics.update({"notebook_code_cells": code_cells, "notebook_markdown_cells": md_cells})
        res.code_lines = sum(1 for ln in code_lines if ln.strip() and not ln.strip().startswith("#"))
        return res
