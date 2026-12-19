"""Shared vocabulary: phases, statuses and classification values used across CIA."""

from __future__ import annotations

# Pipeline phases, in execution order. Labels are shown in the dashboard.
PHASES: list[tuple[str, str]] = [
    ("validation", "Archive validation"),
    ("extraction", "Extraction"),
    ("inventory", "Inventory"),
    ("discovery", "Project discovery"),
    ("static_analysis", "Static analysis"),
    ("d365", "Dynamics 365 F&O analysis"),
    ("dependencies", "Dependency analysis"),
    ("security_scan", "Security scanning"),
    ("quality", "Quality analysis"),
    ("architecture", "Architecture analysis"),
    ("cross_project", "Cross-project intelligence"),
    ("ai_analysis", "AI analysis packets"),
    ("reporting", "Report generation"),
]
PHASE_NAMES = [p for p, _ in PHASES]
PHASE_LABELS = dict(PHASES)


class RunStatus:
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # process died / stopped; resumable
    DELETING = "deleting"  # soft-deleted: hidden from listings while its rows + files are removed in the background

    ACTIVE = {QUEUED, RUNNING}
    RESUMABLE = {FAILED, CANCELLED, INTERRUPTED}


class PhaseState:
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class ExtractionStatus:
    PENDING = "pending"
    EXTRACTED = "extracted"
    BLOCKED = "blocked"  # refused by a safety rule (path traversal, symlink, limits...)
    ENCRYPTED = "encrypted"
    FAILED = "failed"  # corrupt entry, CRC mismatch, I/O error
    DUPLICATE_PATH = "duplicate_path"  # same name appears twice; hashed but not written
    NOT_APPLICABLE = "not_applicable"  # directory input (nothing to extract)


class InventoryStatus:
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class AnalysisStatus:
    """Per-file analysis status. These map 1:1 to the coverage categories in reports."""

    PENDING = "pending"
    ANALYZED = "analyzed"  # fully analysed
    PARTIAL = "partial"  # analysed with a fallback / truncated / some analyzers failed
    METADATA_ONLY = "metadata_only"  # no content analyser applies (binary, unknown type, encrypted)
    EXCLUDED = "excluded"  # excluded by policy (vendor dir, size limit, generated, blocked)
    FAILED = "failed"

    ALL = [PENDING, ANALYZED, PARTIAL, METADATA_ONLY, EXCLUDED, FAILED]
    LABELS = {
        PENDING: "Pending",
        ANALYZED: "Fully analyzed",
        PARTIAL: "Partially analyzed",
        METADATA_ONLY: "Metadata only",
        EXCLUDED: "Excluded by policy",
        FAILED: "Failed",
    }


class Eligibility:
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"


class Severity:
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

    ORDER = [CRITICAL, HIGH, MEDIUM, LOW, INFO]
    LABELS = {CRITICAL: "Critical", HIGH: "High", MEDIUM: "Medium", LOW: "Low", INFO: "Informational"}
    RANK = {CRITICAL: 0, HIGH: 1, MEDIUM: 2, LOW: 3, INFO: 4}


class Confidence:
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    ORDER = [HIGH, MEDIUM, LOW]


class Verification:
    """How certain a security finding is. CIA never claims exploitability."""

    CONFIRMED = "confirmed_issue"  # deterministic fact (e.g. private key material present, DEBUG=True set)
    POTENTIAL = "potential_vulnerability"  # strong pattern / known-vulnerable version range
    HEURISTIC = "heuristic_warning"  # weak signal that needs human review

    LABELS = {
        CONFIRMED: "Confirmed issue (deterministic match)",
        POTENTIAL: "Potential vulnerability",
        HEURISTIC: "Heuristic warning",
    }


class Basis:
    """Epistemic basis of a statement in reports."""

    OBSERVED = "observed"  # directly observed fact (file exists, manifest says X)
    STATIC = "static_analysis"  # result of a parser / pattern analyser
    AI = "ai_interpretation"
    HYPOTHESIS = "hypothesis"  # inferred, needs confirmation
    RECOMMENDATION = "recommendation"
    DECLARED = "declared"  # stated by the organisation in a configuration file (e.g. d365.process_catalog_file)

    LABELS = {
        OBSERVED: "Observed fact",
        STATIC: "Static analysis result",
        AI: "AI interpretation",
        HYPOTHESIS: "Hypothesis (inferred)",
        RECOMMENDATION: "Recommendation",
        DECLARED: "Declared by the organisation",
    }


class Method:
    PARSER = "parser"
    PATTERN = "pattern"
    MIXED = "mixed"
    CONFIG = "config"
    AI = "ai"
    NONE = "none"
