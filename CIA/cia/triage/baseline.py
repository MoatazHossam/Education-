"""Baseline snapshot: a set of stable fingerprints from an earlier scan, for new-only diffing."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class Baseline:
    fingerprints: set[str] = field(default_factory=set)
    generated_at: str = ""
    cia_version: str = ""
    run_id: str = ""

    def to_json(self, indent: int = 2) -> str:
        return json.dumps({
            "schema": "cia-baseline/1",
            "generated_at": self.generated_at,
            "cia_version": self.cia_version,
            "run_id": self.run_id,
            "count": len(self.fingerprints),
            "fingerprints": sorted(self.fingerprints),
        }, indent=indent)

    @classmethod
    def from_json(cls, text: str) -> "Baseline":
        data = json.loads(text)
        if not isinstance(data, dict) or "fingerprints" not in data:
            raise ValueError("not a CIA baseline file (missing 'fingerprints')")
        return cls(
            fingerprints=set(data.get("fingerprints") or []),
            generated_at=str(data.get("generated_at", "")),
            cia_version=str(data.get("cia_version", "")),
            run_id=str(data.get("run_id", "")),
        )

    @classmethod
    def load(cls, path) -> "Baseline":
        from pathlib import Path
        return cls.from_json(Path(path).read_text(encoding="utf-8"))


def make_baseline(findings, *, cia_version: str = "", run_id: str = "") -> Baseline:
    """Build a baseline from an iterable of Finding (uses their stable fingerprints)."""
    return Baseline(
        fingerprints={f.fingerprint for f in findings},
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        cia_version=cia_version,
        run_id=run_id,
    )
