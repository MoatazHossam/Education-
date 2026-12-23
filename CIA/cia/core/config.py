"""Configuration for CIA.

Resolution order (later wins):
  1. Built-in defaults (the pydantic models below).
  2. ``config/cia.yaml`` under CIA_HOME (or the file passed with ``--config``).
  3. Environment variables ``CIA_<SECTION>__<KEY>`` (e.g. ``CIA_ANALYSIS__WORKERS=3``).
  4. Explicit overrides (CLI flags, API requests).

All relative paths are resolved against CIA_HOME. Secrets (API keys) are never stored in the
configuration: the AI layer reads the key from the environment variable named in
``ai.api_key_env`` at call time.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, ClassVar

import yaml
from pydantic import BaseModel, Field, field_validator

GIB = 1024**3
MIB = 1024**2

DEFAULT_EXCLUDED_DIRS = [
    "node_modules",
    "bower_components",
    "jspm_packages",
    "vendor",
    "third_party",
    "third-party",
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "site-packages",
    "dist",
    "build",
    "out",
    "bin",
    "obj",
    "target",
    ".gradle",
    ".idea",
    ".vs",
    ".vscode",
    "coverage",
    ".nyc_output",
    ".next",
    ".nuxt",
    ".angular",
    ".cache",
    "Pods",
    "DerivedData",
    "__MACOSX",
]

DEFAULT_GENERATED_PATTERNS = [
    "*.min.js",
    "*.min.css",
    "*.map",
    "*.bundle.js",
    "*.chunk.js",
    "*.designer.cs",
    "*.Designer.cs",
    "*.g.cs",
    "*.g.i.cs",
    "*_pb2.py",
    "*_pb2_grpc.py",
    "*.pb.go",
    "*.generated.*",
    "AssemblyInfo.cs",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "composer.lock",
    "Cargo.lock",
    "poetry.lock",
    "Pipfile.lock",
    "go.sum",
    "packages.lock.json",
    "Gemfile.lock",
]


class ServerSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    # Binding to anything other than localhost must be switched on explicitly.
    allow_remote: bool = False
    # Try the next free ports when the configured one is busy (run_cia.bat uses this).
    port_fallback_range: int = 10

    @field_validator("port")
    @classmethod
    def _port(cls, v: int) -> int:
        if not 1 <= v <= 65535:
            raise ValueError("port must be between 1 and 65535")
        return v


class PathSettings(BaseModel):
    data_dir: str = "data"
    database: str = "data/cia.db"
    workspace_dir: str = "data/workspaces"
    uploads_dir: str = "data/uploads"
    reports_dir: str = "reports"
    logs_dir: str = "logs"
    backups_dir: str = "data/backups"


class ArchiveLimits(BaseModel):
    """Safety limits applied before and during extraction (zip-bomb / exhaustion protection)."""

    max_archive_size_bytes: int = 64 * GIB
    max_total_uncompressed_bytes: int = 120 * GIB
    max_file_size_bytes: int = 4 * GIB
    # Per-entry compression ratio (uncompressed / compressed). Only applied to entries whose
    # uncompressed size is at least ``ratio_check_min_bytes``: tiny, highly compressible files
    # are harmless and very common (e.g. empty-ish JSON, repeated SQL inserts).
    max_compression_ratio: float = 250.0
    ratio_check_min_bytes: int = 8 * MIB
    # Whole-archive ratio (total uncompressed / archive size).
    max_total_compression_ratio: float = 150.0
    max_nested_depth: int = 2
    process_nested_archives: bool = True
    max_nested_archive_size_bytes: int = 2 * GIB
    max_file_count: int = 3_000_000
    max_extraction_seconds: int = 8 * 3600
    max_path_depth: int = 64
    max_path_length: int = 1024
    # Refuse to start extraction if the destination would have less than this left.
    free_space_margin_bytes: int = 2 * GIB
    chunk_size_bytes: int = 1 * MIB


class AnalysisSettings(BaseModel):
    workers: int = 2
    batch_size: int = 150
    db_batch_size: int = 1000
    max_source_file_bytes: int = 2 * MIB
    max_source_file_lines: int = 50_000
    max_line_length_for_patterns: int = 4000
    per_file_time_budget_seconds: float = 20.0
    # Interprocedural / cross-file Python taint (security roadmap P3-2); whole-program, read-only AST pass.
    interprocedural_taint: bool = True
    interproc_max_files: int = 2000
    batch_timeout_seconds: int = 600
    excluded_dir_names: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDED_DIRS))
    generated_file_patterns: list[str] = Field(default_factory=lambda: list(DEFAULT_GENERATED_PATTERNS))
    # Deep analysis of vendor / generated directories is off by default; they are still inventoried.
    analyze_excluded_dirs: bool = False
    analyze_generated_files: bool = False
    use_analysis_cache: bool = True
    # Similarity (cross-project intelligence)
    similarity_enabled: bool = True
    similar_file_threshold: float = 0.80
    min_shingles_for_similarity: int = 30
    max_lsh_bucket_size: int = 200
    project_similarity_threshold: float = 0.30
    # Quality thresholds (documented in ANALYSIS_METHODOLOGY.md)
    long_function_lines: int = 80
    high_complexity: int = 15
    very_high_complexity: int = 30
    deep_nesting: int = 5
    long_file_lines: int = 1000
    max_function_params: int = 7

    @field_validator("workers")
    @classmethod
    def _workers(cls, v: int) -> int:
        if v < 1:
            raise ValueError("workers must be >= 1")
        return min(v, 32)


class ExternalToolSettings(BaseModel):
    enabled: bool = True
    ruff: bool = True
    eslint: bool = True
    radon: bool = True
    pylint: bool = False  # slow on large portfolios; opt-in
    semgrep: bool = True
    gitleaks: bool = True
    trivy: bool = True
    osv_scanner: bool = True
    checkov: bool = True
    syft: bool = True
    timeout_seconds: int = 1800
    # When False (default) CIA asks tools not to contact the network (e.g. trivy
    # --skip-db-update, semgrep --metrics=off with local rules only; osv-scanner uses its cached
    # database instead of refreshing it).
    allow_network: bool = False
    # Optional explicit executable paths, e.g. {"gitleaks": "C:/tools/gitleaks.exe"}.
    paths: dict[str, str] = Field(default_factory=dict)

    # Tool executable names that are not valid Python attribute names map to their setting here.
    _SETTING_ATTR: ClassVar[dict[str, str]] = {"osv-scanner": "osv_scanner"}

    def is_enabled(self, tool: str) -> bool:
        """Whether a tool is enabled, accepting executable names with hyphens (e.g. 'osv-scanner')."""
        if not self.enabled:
            return False
        return bool(getattr(self, self._SETTING_ATTR.get(tool, tool), True))


class AISettings(BaseModel):
    enabled: bool = False
    provider: str = "none"  # none | anthropic
    model: str = "claude-opus-5-5"
    effort: str = "high"  # low | medium | high | xhigh | max (Claude Opus 5.5 defaults to medium)
    # Server-side refusal fallback (routes a declined request to a fallback model inside the same call).
    use_refusal_fallbacks: bool = True
    api_key_env: str = "ANTHROPIC_API_KEY"
    api_base_url: str = "https://api.anthropic.com"
    max_file_bytes: int = 24_000
    max_excerpt_lines: int = 120
    max_files_per_project: int = 15
    max_packet_chars: int = 180_000
    max_output_tokens: int = 16000
    redact_secrets: bool = True
    require_confirmation: bool = True
    # Glob patterns of files that must never be included in an AI packet.
    never_send_patterns: list[str] = Field(
        default_factory=lambda: [
            "*.env",
            ".env*",
            "*.pem",
            "*.key",
            "*.pfx",
            "*.p12",
            "*id_rsa*",
            "*secret*",
            "*credential*",
            "*.kdbx",
            "web.config",
            "appsettings*.json",
        ]
    )


class D365Settings(BaseModel):
    """Microsoft Dynamics 365 Finance & Operations module."""

    enabled: bool = True
    # Optional Microsoft tooling (never required; never downloaded). Example on a D365 dev VM:
    #   xppc_path: "K:/AosService/PackagesLocalDirectory/bin/xppc.exe"
    #   packages_dir: "K:/AosService/PackagesLocalDirectory"
    xppc_path: str = ""
    packages_dir: str = ""
    reference_packages_dir: str = ""
    build_tools_path: str = ""
    # External compiler / best-practice runs must be explicitly authorised. Database synchronisation,
    # deployment and package deployment are never executed by CIA.
    allow_compiler_runs: bool = False
    compiler_timeout_seconds: int = 3600
    # Organisational D365 rules: a YAML file of declarative rules (see docs/D365_FO.md and
    # config/d365_custom_rules.example.yaml). Empty = only CIA's built-in rules. Check a file with `cia check-rules`.
    custom_rules_file: str = ""
    # Organisation business-process catalog: a YAML file that adds processes, adds names to built-in processes and
    # names the organisation's own elements (see docs/D365_FO.md and config/d365_processes.example.yaml).
    # Empty = only the built-in process list. Check a file with `cia check-processes`.
    process_catalog_file: str = ""
    # Data-driven Segregation of Duties (see docs/D365_FO.md and config/d365_sod_rules.example.yaml):
    #   sod_rules_file               a business SoD matrix (pairs of conflicting duty/privilege name patterns);
    #                                enables role-level SoD conflicts (SEC-D365-006).
    #   user_role_assignments_file   a user->role CSV export (e.g. SysUserRole); adds user-level conflicts (SEC-D365-007).
    # Empty by default: only the name-based SoD candidate (SEC-D365-003) runs.
    sod_rules_file: str = ""
    user_role_assignments_file: str = ""
    # Languages every D365 label file must provide, e.g. ["ar"] (any Arabic variant) or ["ar-EG"] (exactly ar-EG).
    # Empty by default: then only gaps between languages that a label file already has are reported (MD-LBL-002).
    required_label_languages: list[str] = Field(default_factory=list)
    standard_publishers: list[str] = Field(default_factory=lambda: ["Microsoft Corporation", "Microsoft"])
    standard_packages: list[str] = Field(
        default_factory=lambda: [
            "ApplicationPlatform", "ApplicationFoundation", "ApplicationSuite", "ApplicationCommon", "Directory",
            "Ledger", "Currency", "Calendar", "ContactPerson", "Dimensions", "SourceDocumentation", "Tax",
            "GeneralLedger", "Retail", "Personnel", "Project", "FiscalBooks", "SourceDocumentationTypes",
            "UnitOfMeasure", "Measurement", "PersonnelCore", "Subledger", "TestEssentials", "Electronic Reporting",
            "ElectronicReporting", "DataImportExportFramework", "BusinessEvents",
        ]
    )


class ReportSettings(BaseModel):
    formats: list[str] = Field(default_factory=lambda: ["pdf", "docx", "xlsx", "html", "json", "sbom"])
    max_excel_rows: int = 1_000_000
    max_html_findings: int = 20_000
    max_docx_findings_per_project: int = 60
    organization_name: str = ""


class CIASettings(BaseModel):
    home: str = ""
    server: ServerSettings = Field(default_factory=ServerSettings)
    paths: PathSettings = Field(default_factory=PathSettings)
    limits: ArchiveLimits = Field(default_factory=ArchiveLimits)
    analysis: AnalysisSettings = Field(default_factory=AnalysisSettings)
    tools: ExternalToolSettings = Field(default_factory=ExternalToolSettings)
    ai: AISettings = Field(default_factory=AISettings)
    reports: ReportSettings = Field(default_factory=ReportSettings)
    d365: D365Settings = Field(default_factory=D365Settings)

    # ----- resolved paths -------------------------------------------------
    def resolve(self, value: str) -> Path:
        p = Path(value)
        if not p.is_absolute():
            p = Path(self.home) / p
        return p

    @property
    def home_path(self) -> Path:
        return Path(self.home)

    @property
    def data_dir(self) -> Path:
        return self.resolve(self.paths.data_dir)

    @property
    def database_path(self) -> Path:
        return self.resolve(self.paths.database)

    @property
    def workspace_dir(self) -> Path:
        return self.resolve(self.paths.workspace_dir)

    @property
    def uploads_dir(self) -> Path:
        return self.resolve(self.paths.uploads_dir)

    @property
    def reports_dir(self) -> Path:
        return self.resolve(self.paths.reports_dir)

    @property
    def logs_dir(self) -> Path:
        return self.resolve(self.paths.logs_dir)

    @property
    def backups_dir(self) -> Path:
        return self.resolve(self.paths.backups_dir)

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.workspace_dir, self.uploads_dir, self.reports_dir, self.logs_dir, self.backups_dir):
            p.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)

    def snapshot(self) -> dict[str, Any]:
        """Configuration as recorded in reports (contains no secrets)."""
        data = self.model_dump()
        return data


def default_home() -> Path:
    env = os.environ.get("CIA_HOME")
    if env:
        return Path(env).expanduser().resolve()
    # Running from a source checkout: <home>/cia/core/config.py
    source_home = Path(__file__).resolve().parents[2]
    if (source_home / "pyproject.toml").exists() and (source_home / "cia").is_dir():
        return source_home
    return Path.cwd().resolve()


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _coerce_env_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        low = raw.strip().lower()
        if low in {"true", "yes", "on"}:
            return True
        if low in {"false", "no", "off"}:
            return False
        return raw


def _env_overrides(environ: dict[str, str] | None = None) -> dict[str, Any]:
    environ = dict(os.environ if environ is None else environ)
    out: dict[str, Any] = {}
    for key, raw in environ.items():
        if not key.startswith("CIA_") or key == "CIA_HOME" or "__" not in key:
            continue
        parts = [p.lower() for p in key[4:].split("__") if p]
        if len(parts) < 2:
            continue
        cur = out
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
        cur[parts[-1]] = _coerce_env_value(raw)
    return out


def load_settings(
    config_path: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
    home: str | Path | None = None,
    environ: dict[str, str] | None = None,
) -> CIASettings:
    home_path = Path(home).resolve() if home else default_home()
    data: dict[str, Any] = {}
    cfg_file = Path(config_path) if config_path else home_path / "config" / "cia.yaml"
    if cfg_file.exists():
        with cfg_file.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Configuration file {cfg_file} must contain a mapping")
        data = _deep_merge(data, loaded)
    data = _deep_merge(data, _env_overrides(environ))
    if overrides:
        data = _deep_merge(data, overrides)
    data["home"] = str(home_path)
    settings = CIASettings.model_validate(data)
    if not settings.server.allow_remote and settings.server.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError(
            "server.host is not a loopback address; set server.allow_remote: true to expose CIA on the network"
        )
    return settings


def write_default_config(path: Path) -> None:
    """Write a commented default configuration file (does not overwrite)."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    defaults = CIASettings().model_dump(exclude={"home"})
    header = (
        "# CIA configuration. Remove a key to fall back to its built-in default.\n"
        "# Environment variables override this file: CIA_<SECTION>__<KEY>, e.g. CIA_ANALYSIS__WORKERS=3\n"
        "# See docs/CONFIGURATION.md for every option.\n"
    )
    path.write_text(header + yaml.safe_dump(defaults, sort_keys=False, allow_unicode=True), encoding="utf-8")
