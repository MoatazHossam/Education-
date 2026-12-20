# SARIF export — GitHub code-scanning and IDEs

[SARIF](https://sarifweb.azurewebsites.net/) (Static Analysis Results Interchange Format, OASIS 2.1.0) is the
format GitHub **code-scanning** ingests and most editors read. Exporting it lets CIA's security findings show
up as code-scanning alerts in the Security tab and as inline markers in VS Code / JetBrains — with no custom
glue.

## Two ways to produce it

**1. Triage-aware, for CI (recommended)** — `cia findings --format sarif` runs the same triage pipeline as the
table/JSON output, so suppression and baseline apply. This is what you want in CI: upload only the findings a
PR *added*, not the whole backlog.

```bash
cia findings --format sarif > cia.sarif                        # every current finding
cia findings --format sarif --baseline main.json > cia.sarif   # only findings new since the baseline
cia findings --format sarif --ciaignore .ciaignore > cia.sarif # minus known false positives
```

`--fail-on` still applies alongside `--format sarif`, so one command can both emit the SARIF *and* set the
step's exit code.

**2. Full-run report artifact** — add `sarif` to the report formats to drop a `CIA_Findings_<run>.sarif`
next to the other reports (it is **not** in the default set, so existing output is unchanged):

```bash
cia report <run-id> --formats sarif        # just the SARIF
# or in config: reports.formats = [..., "sarif"]
```

## Uploading to GitHub code-scanning

```yaml
# .github/workflows/cia.yml
      - name: CIA security scan
        run: |
          cia analyze path/to/archive.zip
          cia findings --format sarif --baseline main.json > cia.sarif
      - name: Upload SARIF
        uses: github/codeql-action/upload-sarif@v3
        with:
          sarif_file: cia.sarif
```

The alerts then appear under **Security → Code scanning**, annotated on the PR diff.

## How findings map to SARIF

| CIA field | SARIF | Notes |
|---|---|---|
| `rule_id` | `result.ruleId` + a `tool.driver.rules[]` entry | rules are de-duplicated; `ruleIndex` links them |
| `severity` | `result.level` **and** `properties.security-severity` | see mapping below |
| `title` / `evidence` | `result.message.text` | evidence is the **masked** snippet (secret values never emitted) |
| `path` / `line` | `result.locations[].physicalLocation` | `startLine` ≥ 1 (defaults to 1 if unknown) |
| `cwe` | rule `helpUri` + tag `external/cwe/cwe-<n>` | GitHub links the CWE and groups by it |
| `description` | rule `fullDescription` | from the rule's own description |
| `remediation` | rule `help.text` | CIA's fix guidance, shown in the alert |
| stable fingerprint | `result.partialFingerprints["ciaStableFingerprint/v1"]` | lets code-scanning track the *same* alert across runs when lines move |

**Severity mapping** (nothing is inflated — `info` stays a note at 0.0):

| CIA severity | SARIF `level` | `security-severity` | GitHub bucket |
|---|---|---|---|
| critical | error | 9.5 | Critical |
| high | error | 8.0 | High |
| medium | warning | 5.0 | Medium |
| low | note | 3.0 | Low |
| info | note | 0.0 | — |

## The fingerprint tie-in

SARIF's `partialFingerprints` is how code-scanning decides whether an alert in a new run is the *same* alert as
before (so it doesn't close-and-reopen on every push). CIA fills it with the **same drift-resistant
fingerprint** the [triage baseline](TRIAGE.md) uses — keyed on the code, not the line number — so an alert
keeps its identity across unrelated edits.

## In the dashboard

The Reports screen offers **SARIF (code-scanning)** as an output format alongside PDF/DOCX/XLSX/HTML/JSON/SBOM;
generate it and download the `.sarif` from the Generated reports table.

## What it does not change

SARIF is an **output format only**. It runs *after* the scan, reports exactly the findings triage shows, and
makes no new detection and no accuracy claim. The severity it emits is CIA's own severity, mapped 1:1 — see
[LIMITATIONS](LIMITATIONS.md) for what those findings do and don't mean.
