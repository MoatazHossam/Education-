"""Masking of sensitive values.

Rules:
* A secret value is never stored, logged or rendered. Only a masked form is kept.
* Known token prefixes (``AKIA``, ``ghp_``, ``xoxb-``, ``sk_live_`` ...) may be shown because they
  identify the credential type, not the credential.
* Correlation of the same secret across files uses an HMAC keyed with a per-installation random key
  (``data/.cia_mask_key``), so the fingerprint cannot be brute-forced offline from a report.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path

KNOWN_PREFIXES = (
    "AKIA",
    "ASIA",
    "AIza",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "glpat-",
    "xoxb-",
    "xoxp-",
    "xoxa-",
    "xapp-",
    "sk_live_",
    "sk_test_",
    "rk_live_",
    "pk_live_",
    "sk-ant-",
    "sk-proj-",
    "sk-",
    "SG.",
    "npm_",
    "pypi-",
    "dop_v1_",
    "shpat_",
    "eyJ",
)

_MASK_KEY: bytes | None = None


def _key_path() -> Path:
    from cia.core.config import default_home

    data_dir = os.environ.get("CIA_MASK_KEY_DIR") or str(default_home() / "data")
    return Path(data_dir) / ".cia_mask_key"


def get_mask_key() -> bytes:
    global _MASK_KEY
    if _MASK_KEY is not None:
        return _MASK_KEY
    path = _key_path()
    try:
        if path.exists():
            _MASK_KEY = bytes.fromhex(path.read_text(encoding="ascii").strip())
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            key = secrets.token_bytes(32)
            path.write_text(key.hex(), encoding="ascii")
            _MASK_KEY = key
    except (OSError, ValueError):
        # Fall back to an ephemeral key: fingerprints then only correlate within one process.
        _MASK_KEY = secrets.token_bytes(32)
    return _MASK_KEY


def secret_fingerprint(value: str) -> str:
    """Keyed, non-reversible fingerprint (12 hex chars) used to correlate identical secrets."""
    digest = hmac.new(get_mask_key(), value.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()
    return digest[:12]


def mask_value(value: str, kind: str = "secret") -> str:
    """Return a display-safe representation of ``value``.

    >>> mask_value("AKIAABCDEFGHIJKLMNOP", "aws_access_key")
    'AKIA****************'
    """
    if value is None:
        return ""
    n = len(value)
    for prefix in KNOWN_PREFIXES:
        if value.startswith(prefix) and n > len(prefix) + 4:
            return prefix + "*" * min(n - len(prefix), 16)
    return f"[REDACTED {kind}, {n} chars]"


def mask_in_text(text: str, value: str, kind: str = "secret") -> str:
    """Replace every occurrence of ``value`` in ``text`` with its masked form."""
    if not value:
        return text
    return text.replace(value, mask_value(value, kind))


# Generic assignment masking used for evidence snippets and the evidence viewer. It hides the value
# of anything that looks like key=value where key suggests a credential.
_ASSIGN_RE = re.compile(
    r"""(?ix)
    (?P<key>[\w.\-]*(?:pass(?:word|wd)?|pwd|secret|token|api[_\-]?key|apikey|access[_\-]?key|
        private[_\-]?key|client[_\-]?secret|auth|credential|conn(?:ection)?[_\-]?str(?:ing)?|dsn)[\w.\-]*)
    (?P<sep>\s*["']?\s*[:=]>?\s*|\s+)
    (?P<q>["'`]?)
    (?P<val>[^"'`\s,;)}<>]{3,})
    """
)
_URL_CRED_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^:/\s@]+):([^@/\s]+)@")
_PEM_RE = re.compile(r"-----BEGIN ([A-Z0-9 ]*)PRIVATE KEY-----.*?(-----END \1PRIVATE KEY-----|$)", re.S)


def redact_line(line: str) -> str:
    """Best-effort redaction of credential-looking values in a single line of text."""
    if not line:
        return line
    line = _PEM_RE.sub(lambda m: f"-----BEGIN {m.group(1)}PRIVATE KEY----- [REDACTED]", line)
    line = _URL_CRED_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}:[REDACTED]@", line)

    def _sub(m: re.Match[str]) -> str:
        val = m.group("val")
        if val.startswith("[REDACTED") or set(val) <= {"*"}:
            return m.group(0)  # already masked: redaction must be idempotent
        if val.lower() in {"none", "null", "true", "false", "undefined", "required", "optional"}:
            return m.group(0)
        if val.startswith(("${", "$(", "%", "{{", "process.env", "os.environ", "env(", "getenv")):
            return m.group(0)
        return f"{m.group('key')}{m.group('sep')}{m.group('q')}{mask_value(val, 'value')}"

    line = _ASSIGN_RE.sub(_sub, line)
    for prefix in ("AKIA", "ghp_", "github_pat_", "glpat-", "xoxb-", "xoxp-", "sk_live_", "sk-ant-", "AIza"):
        idx = line.find(prefix)
        while idx != -1:
            end = idx
            while end < len(line) and (line[end].isalnum() or line[end] in "_-"):
                end += 1
            token = line[idx:end]
            if len(token) > len(prefix) + 8:
                line = line[:idx] + mask_value(token) + line[end:]
                idx = line.find(prefix, idx + len(prefix) + 1)
            else:
                idx = line.find(prefix, end)
    return line


def redact_text(text: str) -> tuple[str, int]:
    """Redact a multi-line text. Returns (redacted_text, number_of_changed_lines)."""
    out = []
    changed = 0
    in_pem = False
    for line in text.splitlines(keepends=True):
        if "PRIVATE KEY-----" in line and "BEGIN" in line:
            in_pem = "END" not in line.split("BEGIN", 1)[1]
            out.append(redact_line(line))
            changed += 1
            continue
        if in_pem:
            if "PRIVATE KEY-----" in line and "END" in line:
                in_pem = False
                out.append(line)
            else:
                out.append("[REDACTED key material]\n" if line.endswith("\n") else "[REDACTED key material]")
                changed += 1
            continue
        red = redact_line(line)
        if red != line:
            changed += 1
        out.append(red)
    return "".join(out), changed
