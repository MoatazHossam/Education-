# Run CIA in GitHub Actions (code scanning)

Add CIA to a repository's CI in about ten minutes: it scans every push and pull request, publishes
findings to the GitHub **code-scanning** interface (the *Security* tab and inline PR annotations) as
SARIF, and can **fail the build** when a finding at or above a severity you choose is present.

> Honest scope: CIA is static analysis — pattern rules plus data-flow (taint) for Python, JS/TS and
> Java. A clean run is **not** proof the code is secure, and each finding is a high-signal *candidate*,
> not a confirmed vulnerability. Use it as one layer alongside review and other tools, and see
> [LIMITATIONS.md](LIMITATIONS.md) and [OWASP_BENCHMARK.md](OWASP_BENCHMARK.md) for what it does and
> does not catch.

## Quick start

1. Copy [`examples/github/cia-code-scan.yml`](../examples/github/cia-code-scan.yml) into your
   repository at `.github/workflows/cia-code-scan.yml`.
2. Commit it to your default branch.
3. Open a pull request — the **CIA scan** check runs, findings appear under *Security → Code scanning*,
   and new ones are annotated on the PR diff.

That's the whole setup. The sections below are the knobs.

## What the workflow does

| Step | Command | Why |
|------|---------|-----|
| Analyse | `cia analyze . --skip-phase reporting` | Runs the pipeline over the checkout (skips PDF/HTML report generation, which CI does not need). |
| Export | `cia findings --format sarif --output cia.sarif` | Writes SARIF 2.1.0 for the most recent run. `--output` keeps stdout clean. |
| Upload | `github/codeql-action/upload-sarif` | Publishes to code scanning (needs `security-events: write`). Runs even if the gate fails, so alerts are always visible. |
| Gate | `cia findings --fail-on high` | Exits non-zero if any shown finding is at or above the threshold. |

## Knobs

- **Severity gate** — set `CIA_FAIL_ON` in the workflow `env` to `info` / `low` / `medium` / `high` /
  `critical`, or to an empty string to **report only** (never fail the build). Default `high`.
- **Speed** — add more `--skip-phase` flags to `cia analyze` (`quality`, `architecture`) if you only
  want security findings; the SARIF export reads security findings only.
- **Suppressions** — commit a [`.ciaignore`](TRIAGE.md) file; `cia findings` applies it automatically,
  so accepted findings stop failing the build and stop being re-uploaded.
- **Install source** — `CIA_INSTALL` defaults to a `git+` install of this repository's `CIA/`
  subdirectory. When CIA is published to an index, point it at `codebase-intelligence-auditor==<version>`.

## Only fail on *new* findings (baseline)

Code scanning already flags which alerts are **new on a pull request**, so the default workflow is
usually enough. If you also want the **build gate** to ignore pre-existing findings, snapshot a
baseline from your default branch and diff against it:

```bash
# once, on main — commit the result (or cache/store it)
cia analyze . --skip-phase reporting
cia baseline --out cia-baseline.json

# in CI, gate on new findings only
cia findings --baseline cia-baseline.json --fail-on high
cia findings --baseline cia-baseline.json --format sarif --output cia.sarif
```

`--baseline` implies `--new-only`: findings whose stable fingerprint is in the baseline are dropped
from both the gate and the SARIF. See [TRIAGE.md](TRIAGE.md) and [BASELINE](TRIAGE.md) for the
fingerprint model.

## Permissions

The workflow needs exactly:

```yaml
permissions:
  contents: read          # check out the code
  security-events: write  # upload SARIF to code scanning
```

On a fork pull request GitHub withholds `security-events: write`, so the upload step is skipped by
GitHub; the gate step still runs. This is expected and not a CIA error.

## Hardening

The starter file pins actions to a floating major tag for readability. For a locked-down pipeline,
pin each `uses:` to a full commit SHA with the version in a comment and let Dependabot propose
updates — the CIA repository's own CI (`.github/workflows/cia-ci.yml`) is pinned this way.
