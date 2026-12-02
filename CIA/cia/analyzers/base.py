"""Analyzer contracts.

A language analyzer receives the decoded text of ONE file and returns structure (symbols, imports,
components) plus metrics. It never executes, imports or evaluates the analysed code.

Results are plain dataclasses so they can cross process boundaries (worker processes) and be cached
as JSON (content-addressed cache = incremental analysis).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class FileTask:
    file_id: int
    abs_path: str
    rel_path: str
    filename: str
    language: str | None
    file_type: str | None
    size: int
    sha256: str | None
    encoding: str | None
    line_count: int | None
    is_test: bool = False
    project_root: str | None = None


@dataclass
class SymbolRec:
    kind: str  # class|function|method|interface|namespace|module|struct|enum|trait|procedure|table|view|trigger
    name: str
    line_start: int | None = None
    line_end: int | None = None
    qualified_name: str | None = None
    parent: str | None = None
    complexity: int | None = None  # cyclomatic complexity (parser or keyword-count estimate, see metadata.complexity_method)
    length: int | None = None  # lines
    nesting: int | None = None  # max nesting depth inside the symbol
    params: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ImportRec:
    module: str
    line: int | None = None
    names: list[str] = field(default_factory=list)
    kind: str = "import"  # import|require|using|include|use|from|dynamic
    is_relative: bool = False


@dataclass
class ComponentRec:
    """Architecture-relevant element.

    kind vocabulary (keep consistent, reports group by it):
      endpoint        HTTP route/API endpoint (name = "GET /api/users", metadata: method, path, framework, handler)
      db_access       code touching a database (name = technology/table, metadata: operation, orm)
      db_table        table/view defined in SQL or ORM model (name = table)
      db_relation     foreign key (name = "orders->customers", metadata: from_table, to_table, columns)
      integration     outbound HTTP/SOAP/gRPC/SMTP/FTP client call or SDK (name = host or SDK)
      queue           message broker usage (kafka, rabbitmq, sqs, azure service bus, redis pubsub)
      cache           caching usage (redis, memcached, in-memory cache API)
      auth            authentication/authorization mechanism (jwt, oauth, session, [Authorize], @PreAuthorize)
      background_job  scheduled/background work (celery, hangfire, cron, quartz, bull, sidekiq)
      config_ref      reference to configuration (env var name, config key) - name only, never value
      entry_point     program entry (main, if __name__ == "__main__", Program.cs, server listen)
      test            test case / test suite
      logging         logging framework usage (metadata: framework, count)
      error_handling  error-handling summary (metadata: try_count, bare_except, empty_catch ...)
      docker_service  service in docker-compose
      container_image base image in a Dockerfile
      ci_pipeline     CI/CD pipeline definition
      iac_resource    infrastructure-as-code resource (terraform/bicep/k8s)
      ui_view         page/view/template
    """

    kind: str
    name: str
    line: int | None = None
    detail: str | None = None
    confidence: str = "medium"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SecurityRec:
    rule_id: str
    category: str
    finding_class: str  # secret|vulnerability|misconfiguration|weakness
    severity: str
    confidence: str
    verification: str  # see cia.core.constants.Verification
    title: str
    line: int | None = None
    description: str = ""
    evidence: str = ""  # MASKED snippet only
    remediation: str = ""
    cwe: str | None = None
    secret_fingerprint: str | None = None
    scanner: str = "cia"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class QualityRec:
    rule_id: str
    category: str  # complexity|size|nesting|duplication|dead_code|naming|error_handling|logging|tests|documentation|maintainability|dependencies
    severity: str
    message: str
    line: int | None = None
    symbol: str | None = None
    metric_name: str | None = None
    metric_value: float | None = None
    threshold: float | None = None
    basis: str = "measured"  # measured|heuristic
    tool: str = "cia"


@dataclass
class LanguageResult:
    """What a language analyzer returns for one file."""

    method: str = "parser"  # parser|pattern|config|mixed
    partial: bool = False  # True when a fallback was used or parts could not be analysed
    notes: list[str] = field(default_factory=list)
    symbols: list[SymbolRec] = field(default_factory=list)
    imports: list[ImportRec] = field(default_factory=list)
    components: list[ComponentRec] = field(default_factory=list)
    quality: list[QualityRec] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    # Optional: line classification computed by the analyzer (otherwise the generic counter is used)
    code_lines: int | None = None
    comment_lines: int | None = None
    blank_lines: int | None = None


@dataclass
class FileAnalysisResult:
    file_id: int
    status: str  # analyzed|partial|failed|metadata_only
    method: str
    analyzer: str
    error: str | None = None
    notes: list[str] = field(default_factory=list)
    line_count: int | None = None
    code_lines: int | None = None
    comment_lines: int | None = None
    blank_lines: int | None = None
    symbols: list[SymbolRec] = field(default_factory=list)
    imports: list[ImportRec] = field(default_factory=list)
    components: list[ComponentRec] = field(default_factory=list)
    security: list[SecurityRec] = field(default_factory=list)
    quality: list[QualityRec] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    signature: bytes | None = None
    shingles: int = 0
    from_cache: bool = False
    elapsed_ms: float = 0.0

    def cache_payload(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("file_id", None)
        d.pop("from_cache", None)
        d.pop("elapsed_ms", None)
        d["signature"] = self.signature.hex() if self.signature else None
        return d

    @classmethod
    def from_cache_payload(cls, file_id: int, d: dict[str, Any]) -> "FileAnalysisResult":
        sig = d.get("signature")
        return cls(
            file_id=file_id,
            status=d["status"],
            method=d["method"],
            analyzer=d["analyzer"],
            error=d.get("error"),
            notes=list(d.get("notes") or []),
            line_count=d.get("line_count"),
            code_lines=d.get("code_lines"),
            comment_lines=d.get("comment_lines"),
            blank_lines=d.get("blank_lines"),
            symbols=[SymbolRec(**x) for x in d.get("symbols") or []],
            imports=[ImportRec(**x) for x in d.get("imports") or []],
            components=[ComponentRec(**x) for x in d.get("components") or []],
            security=[SecurityRec(**x) for x in d.get("security") or []],
            quality=[QualityRec(**x) for x in d.get("quality") or []],
            metrics=dict(d.get("metrics") or {}),
            signature=bytes.fromhex(sig) if sig else None,
            shingles=d.get("shingles", 0),
            from_cache=True,
        )


class LanguageAnalyzer:
    """Base class. Subclasses set ``name``, ``version`` and ``languages`` and implement ``analyze``."""

    name = "base"
    version = "1"
    languages: set[str] = set()

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:  # pragma: no cover - interface
        raise NotImplementedError
