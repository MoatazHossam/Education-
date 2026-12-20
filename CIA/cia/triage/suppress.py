"""`.ciaignore` parsing and matching.

Format (one rule per line; ``#`` starts a comment; blank lines ignored):

    # a whole rule, everywhere
    CIA-SEC-SSRF-PY

    # a rule, only under a path glob
    CIA-SEC-XSS-PHP-ECHO  legacy/**

    # every rule under a path (e.g. generated or vendored code)
    path: third_party/**

    # one exact finding, by its stable fingerprint
    fp: 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d

Globs are matched against the finding's repo-relative path with ``fnmatch`` (``*`` does not stop at ``/``;
use it freely, e.g. ``src/**`` or ``*.min.js``).
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field


@dataclass(frozen=True)
class _Entry:
    rule: str | None          # rule id, "*" for any, or None when this is a path-only / fp entry
    glob: str | None          # path glob, or None for "any path"
    fingerprint: str | None   # exact fingerprint, or None


@dataclass
class Suppression:
    entries: list[_Entry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "Suppression":
        sup = cls()
        for i, raw in enumerate((text or "").splitlines(), start=1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith("fp:"):
                fp = line[3:].strip().lower()
                if fp:
                    sup.entries.append(_Entry(rule=None, glob=None, fingerprint=fp))
                else:
                    sup.errors.append(f"line {i}: empty fp:")
            elif low.startswith("path:"):
                glob = line[5:].strip()
                if glob:
                    sup.entries.append(_Entry(rule="*", glob=glob, fingerprint=None))
                else:
                    sup.errors.append(f"line {i}: empty path:")
            else:
                parts = line.split()
                rule = parts[0]
                glob = parts[1] if len(parts) > 1 else None
                sup.entries.append(_Entry(rule=rule, glob=glob, fingerprint=None))
        return sup

    @classmethod
    def load(cls, path) -> "Suppression":
        from pathlib import Path
        p = Path(path)
        if not p.is_file():
            return cls()
        return cls.parse(p.read_text(encoding="utf-8", errors="replace"))

    def matches(self, rule_id: str, path: str | None, fingerprint: str | None) -> bool:
        path = path or ""
        for e in self.entries:
            if e.fingerprint is not None:
                if fingerprint and e.fingerprint == fingerprint.lower():
                    return True
                continue
            if e.rule not in ("*", rule_id):
                continue
            if e.glob is None or fnmatch.fnmatch(path, e.glob):
                return True
        return False

    def __bool__(self) -> bool:
        return bool(self.entries)
