# Triage: baseline / diff and `.ciaignore`

A scanner that re-reports the same findings on every run is noise, and noise gets ignored. Triage makes CIA
usable **repeatedly** and **in CI**: show only what is *new* since a known-good point, and permanently silence
the false positives a team has already judged — without ever pretending a finding went away.

Two independent mechanisms, composable:

| Mechanism | Answers | File |
|---|---|---|
| **Baseline / diff** | "What did this run find that wasn't there before?" | `cia-baseline.json` |
| **Suppression** | "Which findings has the team decided to ignore, forever?" | `.ciaignore` |

Both are **honest by construction**: nothing is deleted from the database, and every run still reports the
*total*. Triage only decides what to *show* — the counts line always prints `shown · suppressed · baselined ·
total`, so a suppressed or baselined finding is accounted for, never hidden.

## Stable fingerprints

The pivot of both mechanisms is a **stable fingerprint** that survives the churn that defeats naive diffs. A
line number drifts the moment someone adds an import above the code; a fingerprint keyed on the line would mark
every downstream finding "new" after a one-line edit. So the fingerprint is:

```
sha256( "<rule_id>|<repo-relative-path>|<whitespace-normalised-evidence>" )[:32]
```

- **rule_id + path** tie the finding to a place and a weakness.
- **evidence** (the offending snippet, whitespace-collapsed) distinguishes two findings of the same rule in the
  same file, and tracks the *code*, not its position — move it down ten lines and the fingerprint is unchanged.
- The line number is used **only as a fallback** (`<rule>|<path>|L<line>`) when a finding carries no evidence,
  which is rare.

The evidence CIA stores is already masked (secret values are never recorded), so the fingerprint carries no
secret material.

## Baseline / diff

Snapshot the findings of a run you accept as the starting point:

```bash
cia baseline                      # snapshot the most recent run -> cia-baseline.json
cia baseline RUN-20261220-...     # snapshot a specific run
cia baseline --out main.json      # write somewhere else
```

The baseline file is a small JSON set of fingerprints (schema `cia-baseline/1`) plus the CIA version and run id
that produced it. Commit it, or have CI regenerate it from your main branch.

Then diff a later run against it:

```bash
cia findings --baseline cia-baseline.json
```

`--baseline` implies `--new-only`: only findings whose fingerprint is **not** in the baseline are shown.
Everything in the baseline is counted under `baselined`. This is the CI gate you want — a PR fails on the
weaknesses *it* introduces, not on the backlog it inherited:

```bash
cia findings --baseline main.json --fail-on high   # exit 1 if the PR adds a new high/critical
```

`--fail-on <severity>` exits `1` when any *shown* finding is at or above that severity, and `0` otherwise, so it
drops straight into a CI step. Without a baseline, `--fail-on` gates on *all* findings at that severity.

## Suppression — `.ciaignore`

Some findings are genuinely not worth acting on: a false positive the team has reviewed, a rule that is noise in
generated or vendored code. Record that decision in a `.ciaignore` file (auto-detected in the working directory,
or passed with `--ciaignore`):

```
# one rule, everywhere
CIA-SEC-SSRF-PY

# one rule, only under a path glob
CIA-SEC-XSS-PHP-ECHO  legacy/**

# every rule under a path (generated / vendored code)
path: third_party/**
path: **/*.min.js

# one exact finding, by its stable fingerprint
fp: 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d
```

- `#` starts a comment; blank lines are ignored.
- A bare **`RULE_ID`** suppresses that rule everywhere; **`RULE_ID glob`** only under paths matching the glob.
- **`path: glob`** suppresses *every* rule under matching paths.
- **`fp: <hex>`** suppresses one exact finding (case-insensitive) — the surgical option, from
  `cia findings --format json`, that silences a single occurrence without widening to a whole rule or path.
- Globs match the repo-relative path with `fnmatch`: `*` does **not** stop at `/`, so `src/**` and `*.min.js`
  both work as you'd expect.

Suppressing with a fingerprint is deliberately **narrow**: it stops matching the day the code changes, so a
silenced snippet that is later edited re-surfaces for a fresh look, instead of staying muted forever.

## Listing findings

`cia findings` is the one command that reads a run and applies triage:

```bash
cia findings                                   # most recent run, honouring ./.ciaignore if present
cia findings RUN-20261220-...                  # a specific run
cia findings --severity high                   # only high/critical
cia findings --new-only --baseline main.json   # only what this run added
cia findings --format json                     # machine-readable (includes each fingerprint)
cia findings --fail-on critical                # CI gate
```

Order of operations (buckets never overlap, so the counts always add up to `total`):

1. **severity floor** (`--severity`) — anything below is excluded outright (not counted in any bucket);
2. **suppression** (`.ciaignore`) — matched findings go to `suppressed`;
3. **baseline** (`--new-only`) — findings already in the baseline go to `baselined`;
4. whatever remains is **shown**.

The JSON form emits `{run_id, counts, findings[]}` with each finding's `fingerprint`, so you can pipe it into a
PR comment or copy a fingerprint straight into `.ciaignore`.

## In the dashboard

The Findings screen has a **Triage (security)** panel: pick a **baseline run** to show only findings this run
added, tick **New only**, and paste `.ciaignore` rules to suppress known false positives. A counts line reports
`shown · suppressed · baselined · total`, mirroring the CLI.

## What triage does *not* do

- It **does not delete or alter** findings in the database — `baseline` and `findings` are read-only over a
  completed run; the full result is always still there.
- It **does not change detection** — suppression and baselining are presentation only, applied *after* the scan.
  Adding a `.ciaignore` entry never makes CIA scan less.
- A baseline is **a point in time and a version** — it records which CIA version produced it. Regenerate it when
  you upgrade CIA or change rules, or a genuinely new finding from a new rule will read as pre-existing.
- It makes **no accuracy claim**. Triage decides what to show; it says nothing about whether a shown finding is
  real. That is what the [benchmark](BENCHMARK.md) measures and what [LIMITATIONS](LIMITATIONS.md) bounds.
