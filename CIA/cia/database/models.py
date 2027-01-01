"""SQLite schema (SQLAlchemy 2.x ORM).

Every analysis row carries ``run_id`` so runs are independent, comparable and deletable.
Content-addressed caches (``analysis_cache``, ``content_signatures``) are shared across runs and make
re-analysis of unchanged files cheap (incremental analysis).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from cia.core.timeutil import utcnow

SCHEMA_VERSION = 1


class Base(DeclarativeBase):
    pass


class SchemaMeta(Base):
    __tablename__ = "schema_meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Archive(Base):
    __tablename__ = "archives"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    parent_archive_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("archives.id", ondelete="CASCADE"), index=True)
    container_file_id: Mapped[int | None] = mapped_column(Integer)
    nested_depth: Mapped[int] = mapped_column(Integer, default=0)
    path: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64))
    mtime: Mapped[datetime | None] = mapped_column(DateTime)
    entry_count: Mapped[int] = mapped_column(Integer, default=0)
    file_entry_count: Mapped[int] = mapped_column(Integer, default=0)
    dir_entry_count: Mapped[int] = mapped_column(Integer, default=0)
    declared_uncompressed_bytes: Mapped[int] = mapped_column(Integer, default=0)
    is_zip64: Mapped[bool] = mapped_column(Boolean, default=False)
    validation_status: Mapped[str] = mapped_column(String(32), default="pending")
    validation_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str | None] = mapped_column(Text)
    source_path: Mapped[str] = mapped_column(Text)
    source_kind: Mapped[str] = mapped_column(String(16))  # zip | directory
    source_filename: Mapped[str | None] = mapped_column(Text)
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    source_size_bytes: Mapped[int | None] = mapped_column(Integer)
    workspace_path: Mapped[str] = mapped_column(Text)
    extraction_path: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    current_phase: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    config_json: Mapped[str | None] = mapped_column(Text)
    tool_versions_json: Mapped[str | None] = mapped_column(Text)
    coverage_json: Mapped[str | None] = mapped_column(Text)
    summary_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    worker_pid: Mapped[int | None] = mapped_column(Integer)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    parent_run_id: Mapped[str | None] = mapped_column(String(64))
    expected_projects_json: Mapped[str | None] = mapped_column(Text)
    cia_version: Mapped[str | None] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, default=0)

    phases: Mapped[list["PhaseStatus"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True, order_by="PhaseStatus.order"
    )


class PhaseStatus(Base):
    __tablename__ = "phase_status"
    __table_args__ = (UniqueConstraint("run_id", "phase"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    phase: Mapped[str] = mapped_column(String(32))
    order: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    items_total: Mapped[int | None] = mapped_column(Integer)
    items_done: Mapped[int] = mapped_column(Integer, default=0)
    bytes_total: Mapped[int | None] = mapped_column(Integer)
    bytes_done: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)

    run: Mapped[AnalysisRun] = relationship(back_populates="phases")


class FileRecord(Base):
    __tablename__ = "files"
    __table_args__ = (
        Index("ix_files_run_status", "run_id", "analysis_status"),
        Index("ix_files_run_path", "run_id", "rel_path"),
        Index("ix_files_run_sha", "run_id", "sha256"),
        Index("ix_files_run_project", "run_id", "project_id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    archive_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("archives.id", ondelete="CASCADE"), index=True)
    container_file_id: Mapped[int | None] = mapped_column(Integer)
    entry_index: Mapped[int | None] = mapped_column(Integer)
    rel_path: Mapped[str] = mapped_column(Text)
    archive_path: Mapped[str | None] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    extension: Mapped[str] = mapped_column(String(64), default="")
    file_type: Mapped[str | None] = mapped_column(String(32))
    language: Mapped[str | None] = mapped_column(String(48), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    compressed_size: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64))
    crc32: Mapped[int | None] = mapped_column(Integer)
    mtime: Mapped[datetime | None] = mapped_column(DateTime)
    git_status: Mapped[str | None] = mapped_column(String(24))
    git_repo_root: Mapped[str | None] = mapped_column(Text)
    is_binary: Mapped[bool | None] = mapped_column(Boolean)
    encoding: Mapped[str | None] = mapped_column(String(32))
    line_count: Mapped[int | None] = mapped_column(Integer)
    code_lines: Mapped[int | None] = mapped_column(Integer)
    comment_lines: Mapped[int | None] = mapped_column(Integer)
    blank_lines: Mapped[int | None] = mapped_column(Integer)
    is_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    is_vendor: Mapped[bool] = mapped_column(Boolean, default=False)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    nested_depth: Mapped[int] = mapped_column(Integer, default=0)
    extraction_status: Mapped[str] = mapped_column(String(24), default="pending")
    extraction_reason: Mapped[str | None] = mapped_column(Text)
    inventory_status: Mapped[str] = mapped_column(String(16), default="pending")
    analysis_eligibility: Mapped[str | None] = mapped_column(String(16))
    analysis_status: Mapped[str] = mapped_column(String(16), default="pending")
    exclusion_reason: Mapped[str | None] = mapped_column(Text)
    analysis_method: Mapped[str | None] = mapped_column(String(16))
    analyzer: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    flags_json: Mapped[str | None] = mapped_column(Text)
    metrics_json: Mapped[str | None] = mapped_column(Text)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("run_id", "uid"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    uid: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(Text)
    root_path: Mapped[str] = mapped_column(Text)  # relative to extraction root ("" = root)
    parent_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(32))
    relationship_note: Mapped[str | None] = mapped_column(Text)
    markers_json: Mapped[str | None] = mapped_column(Text)
    ecosystems_json: Mapped[str | None] = mapped_column(Text)
    frameworks_json: Mapped[str | None] = mapped_column(Text)
    primary_language: Mapped[str | None] = mapped_column(String(48))
    is_git_repo: Mapped[bool] = mapped_column(Boolean, default=False)
    git_json: Mapped[str | None] = mapped_column(Text)
    readme_path: Mapped[str | None] = mapped_column(Text)
    stated_description: Mapped[str | None] = mapped_column(Text)
    description_source: Mapped[str | None] = mapped_column(Text)
    manifest_name: Mapped[str | None] = mapped_column(Text)
    manifest_version: Mapped[str | None] = mapped_column(String(64))
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    source_file_count: Mapped[int] = mapped_column(Integer, default=0)
    test_file_count: Mapped[int] = mapped_column(Integer, default=0)
    total_lines: Mapped[int] = mapped_column(Integer, default=0)
    code_lines: Mapped[int] = mapped_column(Integer, default=0)
    total_bytes: Mapped[int] = mapped_column(Integer, default=0)
    entry_points_json: Mapped[str | None] = mapped_column(Text)
    architecture_json: Mapped[str | None] = mapped_column(Text)
    quality_json: Mapped[str | None] = mapped_column(Text)
    risk_json: Mapped[str | None] = mapped_column(Text)
    last_activity: Mapped[datetime | None] = mapped_column(DateTime)
    last_activity_source: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(16), default="high")
    status: Mapped[str] = mapped_column(String(24), default="discovered")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ProjectLanguage(Base):
    __tablename__ = "languages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    language: Mapped[str] = mapped_column(String(48))
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    line_count: Mapped[int] = mapped_column(Integer, default=0)
    code_lines: Mapped[int] = mapped_column(Integer, default=0)
    bytes: Mapped[int] = mapped_column(Integer, default=0)


class Symbol(Base):
    __tablename__ = "symbols"
    __table_args__ = (Index("ix_symbols_run_project", "run_id", "project_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    file_id: Mapped[int] = mapped_column(Integer, ForeignKey("files.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # class|function|method|interface|namespace|module|struct|enum|trait
    name: Mapped[str] = mapped_column(Text)
    qualified_name: Mapped[str | None] = mapped_column(Text)
    parent_name: Mapped[str | None] = mapped_column(Text)
    line_start: Mapped[int | None] = mapped_column(Integer)
    line_end: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str | None] = mapped_column(String(48))
    complexity: Mapped[int | None] = mapped_column(Integer)
    length: Mapped[int | None] = mapped_column(Integer)
    nesting: Mapped[int | None] = mapped_column(Integer)
    params: Mapped[int | None] = mapped_column(Integer)
    method: Mapped[str | None] = mapped_column(String(16))
    metadata_json: Mapped[str | None] = mapped_column(Text)


class ImportRecord(Base):
    __tablename__ = "imports"
    __table_args__ = (Index("ix_imports_run_project", "run_id", "project_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    file_id: Mapped[int] = mapped_column(Integer, ForeignKey("files.id", ondelete="CASCADE"), index=True)
    module: Mapped[str] = mapped_column(Text)
    names_json: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str | None] = mapped_column(String(24))
    is_relative: Mapped[bool] = mapped_column(Boolean, default=False)
    resolved_file_id: Mapped[int | None] = mapped_column(Integer)
    is_external: Mapped[bool | None] = mapped_column(Boolean)


class Component(Base):
    """Architecture-level element found in code or configuration (with file/line evidence)."""

    __tablename__ = "components"
    __table_args__ = (Index("ix_components_run_project_kind", "run_id", "project_id", "kind"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    file_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("files.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str | None] = mapped_column(String(48))
    method: Mapped[str | None] = mapped_column(String(16))
    confidence: Mapped[str] = mapped_column(String(16), default="medium")
    metadata_json: Mapped[str | None] = mapped_column(Text)


class Relationship(Base):
    """Edge for architecture diagrams. ``basis`` distinguishes observed from inferred edges."""

    __tablename__ = "relationships"
    __table_args__ = (Index("ix_rel_run_project", "run_id", "project_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    source_kind: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(Text)
    target_kind: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(32))
    basis: Mapped[str] = mapped_column(String(24), default="observed")
    confidence: Mapped[str] = mapped_column(String(16), default="high")
    weight: Mapped[int] = mapped_column(Integer, default=1)
    evidence_path: Mapped[str | None] = mapped_column(Text)
    evidence_line: Mapped[int | None] = mapped_column(Integer)
    metadata_json: Mapped[str | None] = mapped_column(Text)


class Dependency(Base):
    __tablename__ = "dependencies"
    __table_args__ = (Index("ix_deps_run_project", "run_id", "project_id"), Index("ix_deps_run_name", "run_id", "ecosystem", "name"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    manifest_file_id: Mapped[int | None] = mapped_column(Integer)
    manifest_path: Mapped[str | None] = mapped_column(Text)
    ecosystem: Mapped[str] = mapped_column(String(24))  # pypi|npm|maven|nuget|composer|go|cargo|gem|other
    name: Mapped[str] = mapped_column(Text)
    version_spec: Mapped[str | None] = mapped_column(Text)
    resolved_version: Mapped[str | None] = mapped_column(String(128))
    is_direct: Mapped[bool] = mapped_column(Boolean, default=True)
    is_dev: Mapped[bool] = mapped_column(Boolean, default=False)
    scope: Mapped[str | None] = mapped_column(String(32))
    is_pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    license: Mapped[str | None] = mapped_column(Text)
    license_source: Mapped[str | None] = mapped_column(Text)
    purl: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(24), default="manifest")  # manifest|lockfile|tool
    parent: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[str | None] = mapped_column(Text)


class SecurityFinding(Base):
    __tablename__ = "security_findings"
    __table_args__ = (Index("ix_sec_run_project", "run_id", "project_id"), Index("ix_sec_run_sev", "run_id", "severity"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str | None] = mapped_column(String(24))
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    file_id: Mapped[int | None] = mapped_column(Integer)
    path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    rule_id: Mapped[str] = mapped_column(String(96))
    category: Mapped[str] = mapped_column(String(48))
    finding_class: Mapped[str] = mapped_column(String(24))  # secret|vulnerability|misconfiguration|weakness|dependency
    severity: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[str] = mapped_column(String(16))
    verification_status: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[str | None] = mapped_column(Text)  # masked snippet only
    remediation: Mapped[str | None] = mapped_column(Text)
    scanner: Mapped[str] = mapped_column(String(48))
    cwe: Mapped[str | None] = mapped_column(String(32))
    fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    secret_fingerprint: Mapped[str | None] = mapped_column(String(32))
    metadata_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class QualityFinding(Base):
    __tablename__ = "quality_findings"
    __table_args__ = (Index("ix_q_run_project", "run_id", "project_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str | None] = mapped_column(String(24))
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    file_id: Mapped[int | None] = mapped_column(Integer)
    path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    rule_id: Mapped[str] = mapped_column(String(96))
    category: Mapped[str] = mapped_column(String(48))
    severity: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    symbol: Mapped[str | None] = mapped_column(Text)
    metric_name: Mapped[str | None] = mapped_column(String(48))
    metric_value: Mapped[float | None] = mapped_column(Float)
    threshold: Mapped[float | None] = mapped_column(Float)
    basis: Mapped[str] = mapped_column(String(16), default="measured")  # measured|heuristic
    tool: Mapped[str] = mapped_column(String(48), default="cia")
    fingerprint: Mapped[str | None] = mapped_column(String(64))


class DuplicateCandidate(Base):
    __tablename__ = "duplicate_candidates"
    __table_args__ = (Index("ix_dup_run_kind", "run_id", "kind"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))  # exact_file_group|similar_file|shared_component|repeated_schema|repeated_api|similar_config
    group_key: Mapped[str | None] = mapped_column(String(128))
    left_ref: Mapped[str | None] = mapped_column(Text)
    right_ref: Mapped[str | None] = mapped_column(Text)
    left_project_id: Mapped[int | None] = mapped_column(Integer)
    right_project_id: Mapped[int | None] = mapped_column(Integer)
    member_count: Mapped[int] = mapped_column(Integer, default=2)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    similarity: Mapped[float | None] = mapped_column(Float)
    method: Mapped[str | None] = mapped_column(String(48))
    classification: Mapped[str | None] = mapped_column(String(48))
    confidence: Mapped[str] = mapped_column(String(16), default="medium")
    evidence_json: Mapped[str | None] = mapped_column(Text)


class ProjectSimilarity(Base):
    __tablename__ = "project_similarity"
    __table_args__ = (Index("ix_psim_run", "run_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_a_id: Mapped[int] = mapped_column(Integer)
    project_b_id: Mapped[int] = mapped_column(Integer)
    content_jaccard: Mapped[float] = mapped_column(Float, default=0.0)
    containment_a_in_b: Mapped[float] = mapped_column(Float, default=0.0)
    containment_b_in_a: Mapped[float] = mapped_column(Float, default=0.0)
    structure_jaccard: Mapped[float] = mapped_column(Float, default=0.0)
    dependency_jaccard: Mapped[float] = mapped_column(Float, default=0.0)
    similar_file_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    name_similarity: Mapped[float] = mapped_column(Float, default=0.0)
    combined: Mapped[float] = mapped_column(Float, default=0.0)
    classification: Mapped[str | None] = mapped_column(String(48))
    confidence: Mapped[str] = mapped_column(String(16), default="medium")
    evidence_json: Mapped[str | None] = mapped_column(Text)


class Insight(Base):
    """A statement about a project or the portfolio with its epistemic basis and evidence."""

    __tablename__ = "project_insights"
    __table_args__ = (Index("ix_ins_run_project", "run_id", "project_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(48))
    statement: Mapped[str] = mapped_column(Text)
    basis: Mapped[str] = mapped_column(String(24))
    confidence: Mapped[str] = mapped_column(String(16), default="medium")
    evidence_json: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(48), default="cia")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Recommendation(Base):
    __tablename__ = "recommendations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer)
    priority: Mapped[int] = mapped_column(Integer, default=3)  # 1 = highest
    category: Mapped[str] = mapped_column(String(48))
    title: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    effort: Mapped[str | None] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(48), default="cia-rules")


class AIAnalysis(Base):
    __tablename__ = "ai_analyses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))  # packet_ready|sent|completed|failed|refused
    packet_path: Mapped[str | None] = mapped_column(Text)
    files_sent_json: Mapped[str | None] = mapped_column(Text)
    chars_sent: Mapped[int] = mapped_column(Integer, default=0)
    estimated_tokens: Mapped[int] = mapped_column(Integer, default=0)
    redactions: Mapped[int] = mapped_column(Integer, default=0)
    user_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    request_sha256: Mapped[str | None] = mapped_column(String(64))
    response_path: Mapped[str | None] = mapped_column(Text)
    response_text: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # pdf|docx|xlsx|html|json|sbom|csv|compare|ai_guide
    path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="ok")
    error: Mapped[str | None] = mapped_column(Text)
    coverage_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RunEvent(Base):
    """Errors, warnings and notable info events of a run (shown in the dashboard and reports)."""

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_events_run_level", "run_id", "level"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    level: Mapped[str] = mapped_column(String(12))  # info|warning|error
    phase: Mapped[str | None] = mapped_column(String(32))
    code: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    path: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ToolRun(Base):
    __tablename__ = "tool_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    tool: Mapped[str] = mapped_column(String(48))
    version: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))  # ok|missing|disabled|failed|timeout|skipped
    project_id: Mapped[int | None] = mapped_column(Integer)
    command: Mapped[str | None] = mapped_column(Text)
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    findings_count: Mapped[int] = mapped_column(Integer, default=0)
    output_path: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    details_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AnalysisCache(Base):
    """Content-addressed per-file analysis results, shared by all runs (incremental analysis)."""

    __tablename__ = "analysis_cache"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    analyzer_version: Mapped[str] = mapped_column(String(64))
    payload: Mapped[bytes] = mapped_column(LargeBinary)  # zlib-compressed JSON
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    hits: Mapped[int] = mapped_column(Integer, default=0)


class ContentSignature(Base):
    """Similarity signature (one-permutation MinHash) per file content and run."""

    __tablename__ = "content_signatures"
    __table_args__ = (UniqueConstraint("run_id", "sha256"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    language: Mapped[str | None] = mapped_column(String(48))
    shingles: Mapped[int] = mapped_column(Integer, default=0)
    signature: Mapped[bytes] = mapped_column(LargeBinary)


ALL_RUN_TABLES = [
    PhaseStatus,
    RunEvent,
    ToolRun,
    Report,
    AIAnalysis,
    Recommendation,
    Insight,
    ProjectSimilarity,
    DuplicateCandidate,
    QualityFinding,
    SecurityFinding,
    Dependency,
    Relationship,
    Component,
    ImportRecord,
    Symbol,
    ProjectLanguage,
    ContentSignature,
    FileRecord,
    Project,
    Archive,
]
