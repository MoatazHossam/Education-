"""Finding triage: stable fingerprints, suppression (`.ciaignore`) and baseline diff.

These let CIA be run repeatedly (and in CI) without drowning the user in noise:

- **Stable fingerprint** — identifies a finding by *what* it is (rule + path + the matched evidence),
  not *where* (line numbers drift as code moves), so the same issue keeps the same id across scans.
- **Suppression** — a `.ciaignore` file marks known / accepted findings so they stop showing.
- **Baseline** — a snapshot of fingerprints from an earlier scan; "new-only" mode then shows only what
  appeared since, which is how you gate a pull request without failing on pre-existing debt.

This package is pure (no DB, no I/O beyond reading the files it is handed), so it is fully unit-tested and
reused by the CLI.
"""

from cia.triage.baseline import Baseline, make_baseline
from cia.triage.core import Finding, TriageResult, apply_triage, stable_fingerprint
from cia.triage.suppress import Suppression

__all__ = [
    "Finding",
    "TriageResult",
    "stable_fingerprint",
    "apply_triage",
    "Suppression",
    "Baseline",
    "make_baseline",
]
