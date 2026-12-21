# CIA vs the OWASP Benchmark (external, independent)

CIA's own [`cia benchmark`](BENCHMARK.md) measures a curated in-repo corpus, which is honest but written by
CIA's authors. This page records CIA measured against the **OWASP Benchmark v1.2** — 2 740 labelled Java test
cases authored by the OWASP project — so the number comes from a dataset we did not write. We publish it **even
though it is low**, because an honest external figure is worth more than a flattering internal one.

## Result (CIA 1.0.0, 2026-12-21)

| OWASP category | CIA targets? | Precision | Recall | TP | FP | FN | TN |
|---|:--:|--:|--:|--:|--:|--:|--:|
| cmdi | yes | — | 0.0% | 0 | 0 | 126 | 125 |
| crypto | yes | 55.0% | 25.4% | 33 | 27 | 97 | 89 |
| hash | yes | — | 0.0% | 0 | 0 | 129 | 107 |
| pathtraver | yes | — | 0.0% | 0 | 0 | 133 | 135 |
| sqli | yes | — | 0.0% | 0 | 0 | 272 | 232 |
| weakrand | yes | — | 0.0% | 0 | 0 | 218 | 275 |
| xss | yes | — | 0.0% | 0 | 0 | 246 | 209 |
| ldapi | no | — | 0.0% | 0 | 0 | 27 | 32 |
| securecookie | no | — | 0.0% | 0 | 0 | 36 | 31 |
| trustbound | no | — | 0.0% | 0 | 0 | 83 | 43 |
| xpathi | no | — | 0.0% | 0 | 0 | 15 | 20 |
| **overall** |  | **55.0%** | **2.3%** | 33 | 27 | 1382 | 1298 |

**OWASP Benchmark score (Youden's J = TPR − FPR): 0.3%** (TPR 2.3%, FPR 2.0%).

## What this means (honestly)

This measures CIA's **static pattern** detection on **Java**, for which **CIA has no data-flow analysis yet**.
The OWASP Benchmark is, in effect, a *data-flow* benchmark: almost every test reads input in one place, carries
it through variables and helper methods, and reaches the sink as a **bare variable** — e.g.:

```java
String sql = "... " + param;              // built here
CallableStatement st = conn.prepareCall(sql);
st.executeQuery();                         // bare variable at the sink
```

CIA's Java pattern rules only fire when the injection is **visible on the sink line** (a concatenation or
interpolation in the call itself), which they do correctly — a direct `executeQuery("..." + name)` is caught.
They cannot reach a value built earlier, so on this benchmark they score near zero. The one category that scores
(`crypto`, weak ciphers like DES) is detectable without data-flow because the weakness *is* on the line. Weak
**hash** (MD5/SHA-1, CWE-328) is currently not a CIA rule, hence 0 there; the four categories CIA does not
target at all (LDAP/XPath injection, trust boundary, secure cookie) are recall 0 by design.

**This is the strongest possible argument for the [roadmap](ROADMAP.md)'s depth investment.** CIA already has
cross-function data-flow for Python ([`interproc`](../cia/security/interproc.py)) and now for JS/TS
([`taint_js`](../cia/security/taint_js.py)); bringing the same analysis to **Java** is what would move this
number, and this benchmark is how we will measure that progress. We expect, and will report, the delta as Java
data-flow lands.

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
