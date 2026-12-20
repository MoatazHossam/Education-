# Security-detection benchmark

CIA must never claim an accuracy number it can't back up. This benchmark exists so that any precision/recall
figure CIA quotes is **measured, reproducible and scoped** — "P/R on *this* corpus, *this* version, *this*
date", never a blanket "X% accurate".

## What it measures

The harness runs CIA's **real** per-file security scan (`cia.security.scanner.scan_text` — the same pattern
rules, secret detection and Python taint the analysis worker uses) over a corpus of files whose vulnerabilities
are labelled, matches the findings to the labels, and computes, per category and overall:

- **Precision** = TP / (TP + FP) — of the things flagged, how many were real. Measured on *safe look-alike* cases.
- **Recall** = TP / (TP + FN) — of the real vulnerabilities, how many were caught. Measured on *vulnerable* cases.
- **F1** = harmonic mean of the two.

Scoring model (the standard SAST-benchmark approach, e.g. the OWASP Benchmark):

- a **vuln** case is a *true positive* if CIA reports that category within a small line window, else a *false negative*;
- a **safe** case is a *false positive* if CIA reports that category there, else a *true negative*.

## Ground truth: inline markers

Labels live **in the corpus files themselves**, so line numbers never drift:

```python
cur.execute(f"SELECT * FROM users WHERE name = '{name}'")  # BENCH-VULN: sql_injection cwe=CWE-89
cur.execute("SELECT * FROM users WHERE name = %s", (name,))  # BENCH-SAFE: sql_injection
```

- `BENCH-VULN: <category>[ cwe=CWE-nn]` — this line holds a real vulnerability of `<category>`.
- `BENCH-SAFE: <category>[ cwe=CWE-nn]` — this line is a benign look-alike that must **not** be flagged.

`<category>` is CIA's own category id (`sql_injection`, `command_injection`, `code_injection`,
`deserialization`, `insecure_crypto`, `xss`, …). A file may carry many markers. A finding matches a marker when
it is the same file, the same category (or the same CWE) and within the line tolerance (default ±2).

## Running it

```bash
cia benchmark                      # run the shipped corpus, print a per-category table
cia benchmark --json out.json      # also write the full JSON report
cia benchmark --md report.md       # also write the Markdown report
cia benchmark --corpus path/to/dir # run your own labelled corpus
```

## Adding cases

Drop a source file under `cia/benchmark/corpus/<language>/`, write normal code, and annotate the vulnerable and
the safe lines with the markers above. Prefer realistic code (e.g. SQL that actually contains quotes), and always
pair each vulnerable pattern with a safe look-alike so the number reflects both recall *and* precision. Keep the
corpus honest: never tune a case just to make the score look better.

## Scope and honesty (read before quoting a number)

- The result describes **only this corpus**, for **only the categories it labels**, with a specific CIA version
  on a specific date. Benchmark performance is **not** a guarantee for any particular real-world codebase.
- Only the **per-file static detectors** are measured here (pattern rules + secrets + Python taint). Live SCA,
  external tools (Semgrep/Trivy/…), filename and IaC checks are out of this harness's scope and are evaluated
  separately.
- **Absence of findings is never evidence of security**, on the benchmark or on real code.
- A high benchmark score is a floor, not a ceiling: real code has constructs the corpus doesn't.

## Current results (seed corpus)

On the current corpus (47 labelled cases across 17 files; 8 categories; Python, JavaScript, PHP, Java, C#) CIA
scores **precision 100%, recall ~96%** (F1 ~98%).

The benchmark has already earned its place twice:

1. The very first run scored recall ~77% and surfaced a concrete gap — CIA's **Python SQL-injection pattern
   rules missed queries whose SQL string contained a quote** (recall 25% for `sql_injection`), because the
   regexes stopped at the first quote. The rules were fixed to match a full string literal first; re-running
   confirmed `sql_injection` recall rose to 100% with precision unchanged.
2. Growing the corpus to more languages surfaced a second, smaller gap: the **C# SQL-injection rule matches
   `new SqlCommand(...)` but not a namespace-qualified `new System.Data.SqlClient.SqlCommand(...)`**, so that one
   realistic case is a false negative (overall recall ~96%). Tracked on the [security roadmap](SECURITY_ROADMAP.md).

That find → fix → re-measure loop is exactly what this harness is for.

**Keep this in proportion:** ~96% here means "~96% on these 47 labelled cases", not "96% on real code". The
number is only meaningful as the corpus keeps growing to cover more languages, patterns and tricky look-alikes —
so the right use is to **grow the corpus and watch precision/recall over time**, re-running `cia benchmark` after
any detector change.
