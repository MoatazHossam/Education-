"""Small helpers shared by the report writers (text cleaning, formatting, safe file names)."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from cia.core.masking import redact_line

# XML 1.0 forbids most C0 control characters (python-docx / openpyxl refuse them).
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def clean(value: Any, limit: int | None = None) -> str:
    """Text safe for XML-based formats (DOCX/XLSX/HTML). ``None`` becomes ''."""
    if value is None:
        return ""
    s = value if isinstance(value, str) else str(value)
    s = _XML_ILLEGAL.sub("", s)
    if limit is not None and len(s) > limit:
        s = s[: max(0, limit - 1)] + "…"
    return s


_MASKED_SEGMENT = re.compile(r"(\[REDACTED[^\]]*\])")


def _redact_unmasked(line: str) -> str:
    # Already-masked segments are kept as they are; everything else is redacted again.
    parts = _MASKED_SEGMENT.split(line)
    return "".join(p if i % 2 else redact_line(p) for i, p in enumerate(parts))


def safe_evidence(value: Any, limit: int = 600) -> str:
    """Evidence snippets are stored masked; redact again as defence in depth before rendering."""
    if not value:
        return ""
    lines = clean(value).splitlines()
    return clean("\n".join(_redact_unmasked(ln) for ln in lines), limit)


def ref(path: str | None, line: int | None = None) -> str:
    """Evidence reference ``path:line``."""
    if not path:
        return ""
    return f"{path}:{line}" if line else str(path)


def fmt_int(n: Any) -> str:
    try:
        return f"{int(n):,}"
    except (TypeError, ValueError):
        return "-" if n is None else str(n)


def fmt_pct(v: Any) -> str:
    if v is None:
        return "n/a"
    try:
        return f"{float(v):.2f}%"
    except (TypeError, ValueError):
        return str(v)


def fmt_bytes(n: Any) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def fmt_dt(v: Any) -> str:
    if v is None or v == "":
        return "-"
    if isinstance(v, datetime):
        return v.replace(microsecond=0).isoformat(sep=" ") + " UTC"
    return str(v)


def safe_filename(name: str) -> str:
    """Windows-safe file name component."""
    s = _SAFE_NAME.sub("_", name).strip("._") or "report"
    return s[:120]


def excel_safe(value: Any) -> Any:
    """Prevent formula/CSV injection: text starting with = + - @ is stored as literal text."""
    if value is None:
        return None
    if isinstance(value, (int, float, bool, datetime)):
        return value
    s = clean(value, 32000)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def basis_label(basis: str | None) -> str:
    from cia.core.constants import Basis

    return Basis.LABELS.get(basis or "", basis or "Unspecified")


def severity_label(sev: str | None) -> str:
    from cia.core.constants import Severity

    return Severity.LABELS.get(sev or "", sev or "-")


def verification_label(v: str | None) -> str:
    from cia.core.constants import Verification

    return Verification.LABELS.get(v or "", v or "-")
