"""Exception types."""


class CIAError(Exception):
    """Base error with a user-facing message."""


class ConfigurationError(CIAError):
    pass


class ArchiveValidationError(CIAError):
    """The archive cannot be processed safely (limits exceeded, not a zip, unreadable)."""


class AnalysisCancelled(CIAError):
    """Raised inside the pipeline when the user requested cancellation."""


class ExtractionTimeout(CIAError):
    pass
