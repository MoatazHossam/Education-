# Capabilities & graceful degradation

CIA runs its **own** analysis — comment/string-aware pattern rules plus data-flow (taint) for Python,
JS/TS and Java — with no external dependencies. It can *also* use a handful of optional third-party
scanners when they happen to be on `PATH`. CIA never downloads or installs them.

The point of this page (and the `cia capabilities` command): a missing optional scanner is an
**explained, bounded reduction**, never a silent gap. You always know exactly what a tool would have
added and what CIA does without it.

```bash
cia capabilities
```

prints each optional scanner, whether it is installed, and — when it is not — the precise fallback.
The same one-line banner appears at the end of every `cia analyze` run when scanners are missing.

## The optional scanners

| Scanner | Adds | Without it, CIA falls back to |
|---------|------|-------------------------------|
| `osv-scanner` | dependency vulnerabilities against the live **OSV.dev** database (offline-DB mode) | the embedded curated advisory list — a best-effort snapshot, **not** a live vulnerability database |
| `trivy` | dependency CVEs against a live, dated vulnerability database (+ extra secret rules) | no live DB unless `osv-scanner` is present; otherwise the embedded curated list |
| `semgrep` | the bundled ruleset (`config/semgrep/cia-rules.yml`) on top of CIA's own rules | CIA's own pattern + data-flow rules only (still the core of the scan) |
| `gitleaks` | broad secret detection (entropy + a large community rule pack) | CIA's built-in secret shapes and offline verifiers only |
| `checkov` | deep infrastructure-as-code misconfiguration scan (Dockerfile / Compose / K8s / Terraform / …) | CIA's built-in Dockerfile/Compose checks only |
| `syft` | a standalone CycloneDX / SPDX SBOM of detected components | CIA's own dependency inventory only |

The honest bottom line, printed by the command: **CIA's core scan always runs**, and a clean result is
never proof of security (see [LIMITATIONS.md](LIMITATIONS.md)).

## Installing a scanner

Put the tool on `PATH` (or set its path under `[tools]` in the config — see
[CONFIGURATION.md](CONFIGURATION.md)) and re-run. `cia tools` shows what CIA found and the version;
`cia doctor` includes it in the environment check. CIA calls each tool offline and configured so it
never executes code from the analysed project (see [SECURITY.md](SECURITY.md)).

## In CI

The [GitHub Actions starter workflow](../examples/github/cia-code-scan.yml) runs CIA with its core
scan only by default (no extra installs), so it works out of the box; add an install step for any
scanner above to widen coverage. See [GITHUB_ACTION.md](GITHUB_ACTION.md).
