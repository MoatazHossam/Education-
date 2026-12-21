# CIA vs the OWASP Benchmark (external, independent)

CIA's own [`cia benchmark`](BENCHMARK.md) measures a curated in-repo corpus, which is honest but written by
CIA's authors. This page records CIA measured against the **OWASP Benchmark v1.2** — 2 740 labelled Java test
cases authored by the OWASP project — so the number comes from a dataset we did not write. We publish it **even
though it is low**, because an honest external figure is worth more than a flattering internal one.

## Result (CIA 1.0.0, 2026-12-21) — with same-file Java data-flow

| OWASP category | CIA targets? | Precision | Recall | TP | FP | FN | TN |
|---|:--:|--:|--:|--:|--:|--:|--:|
| cmdi | yes | 55.6% | 19.8% | 25 | 20 | 101 | 105 |
| crypto | yes | 55.0% | 25.4% | 33 | 27 | 97 | 89 |
| hash | yes | — | 0.0% | 0 | 0 | 129 | 107 |
| pathtraver | yes | 49.2% | 21.8% | 29 | 30 | 104 | 105 |
| sqli | yes | 55.1% | 21.7% | 59 | 48 | 213 | 184 |
| weakrand | yes | — | 0.0% | 0 | 0 | 218 | 275 |
| xss | yes | 60.6% | 25.6% | 63 | 41 | 183 | 168 |
| ldapi | no | — | 0.0% | 0 | 0 | 27 | 32 |
| securecookie | no | — | 0.0% | 0 | 0 | 36 | 31 |
| trustbound | no | — | 0.0% | 0 | 0 | 83 | 43 |
| xpathi | no | — | 0.0% | 0 | 0 | 15 | 20 |
| **overall** |  | **55.7%** | **14.8%** | 209 | 166 | 1206 | 1159 |

**OWASP Benchmark score (Youden's J = TPR − FPR): 2.2%** (TPR 14.8%, FPR 12.5%).

### Before vs after Java data-flow

| | Recall | Precision | Benchmark score |
|---|--:|--:|--:|
| Pattern rules only (first measurement) | 2.3% | 55.0% | 0.3% |
| **+ same-file data-flow ([`taint_java`](../cia/security/taint_java.py))** | **14.8%** | **55.7%** | **2.2%** |

The four injection categories went from **0% recall to ~20–26%** (sqli 0→21.7%, cmdi 0→19.8%, pathtraver
0→21.8%, xss 0→25.6%) while precision held, exactly as the roadmap predicted: the OWASP Benchmark is a
*data-flow* benchmark, so data-flow is what moves it.

## What this means (honestly)

The OWASP Benchmark reaches sinks through variables built earlier — e.g.:

```java
String sql = "... " + param;              // built here
CallableStatement st = conn.prepareCall(sql);
st.executeQuery();                         // bare variable at the sink
```

CIA's Java *pattern* rules only fire when the injection is visible on the sink line, so they can't reach this
shape. CIA's new **same-file data-flow** ([`taint_java`](../cia/security/taint_java.py)) follows the value from
the request source through the variable (and across helper methods in the same file) to the sink, which is why
recall jumped. It is still a first slice, honestly bounded:

- **Same-file only.** Many OWASP tests route the value through another *file*; cross-file Java data-flow (like
  Python's [`interproc`](../cia/security/interproc.py)) is the next step and should raise recall further.
- **Precision ~56% / FPR 12.5%.** The benign ("safe") OWASP variants sanitise with validators CIA doesn't model
  yet, so they read as tainted. Better sanitiser modelling is the lever for precision.
- **`weakrand` and `hash` stay 0** — CIA has no weak-random / weak-hash *detector* for Java (a pattern gap, not
  a data-flow one). The four categories CIA doesn't target (LDAP/XPath injection, trust boundary, secure
  cookie) are recall 0 by design.

This benchmark is the yardstick for the roadmap's depth work; re-run it as cross-file Java data-flow and
sanitiser modelling land, and report the delta.

## Reproduce

The OWASP Benchmark sources are GPL-licensed and large, so they are not vendored here. Fetch them once (no auth),
then run the scorer:

```bash
BASE=https://raw.githubusercontent.com/OWASP-Benchmark/BenchmarkJava/master
mkdir -p /tmp/owasp/testcode
curl -sS "$BASE/expectedresults-1.2.csv" -o /tmp/owasp/expectedresults-1.2.csv
tail -n +2 /tmp/owasp/expectedresults-1.2.csv | cut -d, -f1 | tr -d ' ' | \
  xargs -P24 -I{} sh -c 'curl -sS "$0/src/main/java/org/owasp/benchmark/testcode/{}.java" \
    -o /tmp/owasp/testcode/{}.java' "$BASE"

python scripts/owasp_benchmark.py --testcode /tmp/owasp/testcode --csv /tmp/owasp/expectedresults-1.2.csv
```

Scoring follows the OWASP convention: one test file = one case; a vulnerable case is a true positive when CIA
reports the mapped category in that file, else a false negative; a non-vulnerable case is a false positive when
CIA reports that category, else a true negative. The headline "Benchmark score" is Youden's J (TPR − FPR).
Numbers describe this dataset and this CIA version on the date above — never a guarantee for other code.
