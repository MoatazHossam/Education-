# Suggested fixes

Every security finding comes with a **suggested fix**: a concrete, category-specific "do this instead", with a
short illustrative before/after example. It turns a finding from "here's a problem" into "here's the move".

## Guidance, not an applied patch

CIA never rewrites your code. A real security fix is a judgement about intent and context that a static
pattern cannot make safely — auto-editing a line risks changing behaviour or introducing a subtler bug, and
that would betray CIA's core promise of honesty. So a suggested fix is **advice**, and the examples are
illustrations of the safe pattern, *not* a mechanical transform of your exact line. You stay in control of the
change.

(The one place a fix becomes one-click is your own tooling: when CIA's [SARIF](SARIF.md) is uploaded to GitHub
code-scanning or opened in an IDE, the suggestion rides along in the rule help — and *you* click apply.)

## Where you see it

- **`cia fix [RUN]`** — suggested fixes grouped by weakness class, worst first, with the affected locations:

  ```bash
  cia fix                              # most recent run
  cia fix --new-only --baseline main.json   # only what a PR added
  cia fix --ciaignore .ciaignore       # minus known false positives
  cia fix --format json                # machine-readable, grouped
  ```

  Suppression and baseline apply exactly as in [`cia findings`](TRIAGE.md), so `cia fix` in CI explains only the
  findings that matter for this change.

- **`cia findings --format json`** — each finding carries a one-line `suggested_fix`.

- **SARIF** — the curated guidance becomes the rule `help` (shown on the GitHub code-scanning alert and in IDE
  quick-info), and the one-line summary becomes `result.properties.suggestedFix`.

## How a suggestion is chosen

Most frequently resolved first:

1. the exact `rule_id`,
2. the rule KIND (the `CIA-SEC-<KIND>-…` segment — e.g. `SSRF`, `SQLI`),
3. the finding's `category`,
4. the finding's `cwe`.

If nothing curated matches, the finding's own stored `remediation` is wrapped as the guidance — so **every**
finding is actionable, never blank.

## Coverage

Curated suggestions exist for every weakness class CIA's pattern rules emit — SQL injection, command
injection, SSRF, XSS, path traversal, insecure deserialization, code injection, XXE, weak crypto, insecure
transport, debug exposure, weak authentication, weak authorization, privilege management, insecure
permissions, format string, dangerous C functions and container hardening — plus hard-coded secrets
(CWE-798) and vulnerable dependencies. A test (`tests/test_fixes.py`) fails the build if a rule category ever
ships without one.

## In the dashboard

The Findings screen shows each finding's **suggested fix** inline — a summary plus an expandable before/after
example — the same guidance `cia fix` prints.

## What it does not change

Suggested fixes are **advice layered on top of findings** — they add no detection, change no severity, and make
no accuracy claim. A suggestion being shown does not mean the finding is confirmed real; see
[LIMITATIONS](LIMITATIONS.md). The fix still has to be made, and verified, by a person.
