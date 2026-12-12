"""Schema of the Microsoft Dynamics 365 Finance & Operations specialised module.

Kept in its own module so the D365 engine stays independently testable; the tables share the
declarative Base (created by ``init_db``) and are deleted with their run (ON DELETE CASCADE).
"""

from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from cia.database.models import Base


class D365Model(Base):
    """A model descriptor (Descriptor/<Model>.xml) inside an application package."""

    __tablename__ = "d365_models"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer)
    package_name: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(Text)
    layer: Mapped[str | None] = mapped_column(String(32))
    version: Mapped[str | None] = mapped_column(String(64))
    model_guid: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    descriptor_path: Mapped[str | None] = mapped_column(Text)
    descriptor_file_id: Mapped[int | None] = mapped_column(Integer)
    module_references_json: Mapped[str | None] = mapped_column(Text)  # referenced packages
    is_customization: Mapped[bool | None] = mapped_column(Boolean)
    element_count: Mapped[int] = mapped_column(Integer, default=0)
    metadata_json: Mapped[str | None] = mapped_column(Text)


class D365Element(Base):
    """One metadata element (AxClass, AxTable, AxForm, extensions, security objects, ...)."""

    __tablename__ = "d365_elements"
    __table_args__ = (Index("ix_d365el_run_type", "run_id", "element_type"), Index("ix_d365el_run_name", "run_id", "name"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    model_id: Mapped[int | None] = mapped_column(Integer)
    package_name: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(Text)
    element_type: Mapped[str] = mapped_column(String(48))
    name: Mapped[str] = mapped_column(Text)
    is_extension: Mapped[bool] = mapped_column(Boolean, default=False)
    extends_target: Mapped[str | None] = mapped_column(Text)
    file_id: Mapped[int | None] = mapped_column(Integer)
    path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    code_lines: Mapped[int | None] = mapped_column(Integer)
    method_count: Mapped[int | None] = mapped_column(Integer)
    parse_status: Mapped[str] = mapped_column(String(16), default="parsed")  # parsed|partial|failed
    properties_json: Mapped[str | None] = mapped_column(Text)


class D365Reference(Base):
    """Cross-reference graph edge between D365 artifacts (incl. role->duty->privilege->entry point)."""

    __tablename__ = "d365_references"
    __table_args__ = (Index("ix_d365ref_run_kind", "run_id", "kind"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    source_type: Mapped[str] = mapped_column(String(48))
    source_name: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str] = mapped_column(String(48))
    target_name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(48))
    basis: Mapped[str] = mapped_column(String(24), default="observed")
    confidence: Mapped[str] = mapped_column(String(16), default="high")
    path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    metadata_json: Mapped[str | None] = mapped_column(Text)


class D365Diagnostic(Base):
    """D365 diagnostic with full provenance.

    source: ms_compiler | ms_best_practice | cia_static | org_rule | ai
    classification: confirmed_metadata_issue | static_risk_indicator | runtime_verification_required | observation
    """

    __tablename__ = "d365_diagnostics"
    __table_args__ = (Index("ix_d365diag_run_cat", "run_id", "category"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str | None] = mapped_column(String(24))
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(Integer)
    package_name: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(Text)
    artifact_type: Mapped[str | None] = mapped_column(String(48))
    artifact_name: Mapped[str | None] = mapped_column(Text)
    path: Mapped[str | None] = mapped_column(Text)
    line: Mapped[int | None] = mapped_column(Integer)
    rule_id: Mapped[str] = mapped_column(String(96))
    category: Mapped[str] = mapped_column(String(48))
    severity: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(24))
    classification: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    evidence: Mapped[str | None] = mapped_column(Text)
    remediation: Mapped[str | None] = mapped_column(Text)
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[str | None] = mapped_column(Text)


class D365Integration(Base):
    """Integration catalog entry (OData entity, custom service, DMF, business event, ...)."""

    __tablename__ = "d365_integrations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(48))
    source_component: Mapped[str | None] = mapped_column(Text)
    destination: Mapped[str | None] = mapped_column(Text)
    protocol: Mapped[str | None] = mapped_column(String(48))
    authentication: Mapped[str | None] = mapped_column(Text)
    direction: Mapped[str | None] = mapped_column(String(24))  # inbound|outbound|bidirectional|unknown
    dependencies_json: Mapped[str | None] = mapped_column(Text)
    error_handling: Mapped[str | None] = mapped_column(Text)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(16), default="medium")
    basis: Mapped[str] = mapped_column(String(24), default="static_analysis")


class D365BusinessProcess(Base):
    """Mapping of code/metadata components to ERP business processes (evidence required)."""

    __tablename__ = "d365_business_processes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("analysis_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer)
    process: Mapped[str] = mapped_column(String(64))
    component_type: Mapped[str] = mapped_column(String(48))
    component_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str | None] = mapped_column(String(48))  # posting|validation|document|workflow|business_event|entity|report|...
    evidence_json: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(16), default="medium")
    basis: Mapped[str] = mapped_column(String(24), default="static_analysis")


D365_TABLES = [D365BusinessProcess, D365Integration, D365Diagnostic, D365Reference, D365Element, D365Model]
