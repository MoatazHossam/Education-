# CIA vs the OWASP Benchmark (external, independent)

CIA's own [`cia benchmark`](BENCHMARK.md) measures a curated in-repo corpus, which is honest but written by
CIA's authors. This page records CIA measured against the **OWASP Benchmark v1.2** — 2 740 labelled Java test
cases authored by the OWASP project — so the number comes from a dataset we did not write. We publish it **even
though it is low**, because an honest external figure is worth more than a flattering internal one.

## Result (CIA 1.0.0, 2026-12-21) — with Java data-flow + multi-line + cross-file + category sanitizers

| OWASP category | CIA targets? | Precision | Recall | TP | FP | FN | TN |
|---|:--:|--:|--:|--:|--:|--:|--:|
| cmdi | yes | 66.7% | 28.6% | 36 | 18 | 90 | 107 |
| crypto | yes | 55.0% | 25.4% | 33 | 27 | 97 | 89 |
| hash | yes | — | 0.0% | 0 | 0 | 129 | 107 |
| pathtraver | yes | 51.6% | 24.1% | 32 | 30 | 101 | 105 |
| sqli | yes | 58.4% | 38.2% | 104 | 74 | 168 | 158 |
| weakrand | yes | — | 0.0% | 0 | 0 | 218 | 275 |
| xss | yes | 65.7% | 26.4% | 65 | 34 | 181 | 175 |
| ldapi | no | — | 0.0% | 0 | 0 | 27 | 32 |
| securecookie | no | — | 0.0% | 0 | 0 | 36 | 31 |
| trustbound | no | — | 0.0% | 0 | 0 | 83 | 43 |
| xpathi | no | — | 0.0% | 0 | 0 | 15 | 20 |
| **overall** |  | **59.6%** | **19.1%** | 270 | 183 | 1145 | 1142 |

**OWASP Benchmark score (Youden's J = TPR − FPR): 5.3%** (TPR 19.1%, FPR 13.8%).

### The journey (each step measured on this external set)

| Step | Recall | Precision | Benchmark score |
|---|--:|--:|--:|
| Pattern rules only | 2.3% | 55.0% | 0.3% |
| + same-file data-flow ([`taint_java`](../cia/security/taint_java.py)) | 14.8% | 55.7% | 2.2% |
| + multi-line statements, more sinks, cross-file engine | 19.1% | 58.7% | 4.7% |
| **+ category-specific sanitizer modelling** | **19.1%** | **59.6%** | **5.3%** |

Overall recall is now **8.3×** the pattern-only baseline, at *higher* precision. sqli 2.3→38.2%, cmdi 0→28.6%,
pathtraver 0→24.1%, xss 0→26.4%.

## What moved the number — and what didn't (honestly)

- **Multi-line statement handling was the big lever.** The OWASP sinks are in the test file but written across
  several physical lines, e.g. `conn.prepareStatement(\n sql, TYPE_FORWARD_ONLY, ...)`. The engines now work on
  *logical* statements (joining physical lines, keeping array/object initializers intact), so these are seen.
- **More sink coverage helped** — Spring `JdbcTemplate.queryForObject`/… and `Runtime.exec(cmd[], env[])`
  (all-argument) forms.
- **Cross-file taint ([`taint_project`](../cia/security/taint_project.py)) is wired but added 0 here** — a fully
  honest result. The OWASP flows that *look* cross-file (`DatabaseHelper.printResults(statement, sql, ...)`)
  actually have the real sink (`prepareStatement(sql)`) in the test file; the helper only prints. Cross-file
  taint is a genuine capability for real codebases (where the sink lives in another file); this benchmark just
  doesn't exercise it.
- **Category-specific sanitiser modelling raised XSS precision (61.3→65.7%), recall unchanged.** CIA now treats
  HTML/output encoders (`ESAPI.encoder().encodeForHTML`, `HtmlUtils.htmlEscape`, `StringEscapeUtils.escapeHtml4`,
  …) as sanitisers for the **XSS sink only** — a benign case that HTML-encodes before writing output is no longer
  flagged. Crucially these are *not* blanked for SQL/command/path sinks: an encoder doesn't neutralise those, and
  many *vulnerable* SQLi/CMDi cases HTML-encode an unrelated error message — blanking it globally would have
  turned true positives into false negatives. That is why recall held exactly and only XSS precision moved.

What we **deliberately did not do** (it would be benchmark-gaming): the dominant remaining SQLi/CMDi/path/XSS
false positives are OWASP's *opaque-predicate dead-branch* cases — `if ((7*42)-num > 200) bar = "const"; else
bar = param;` or the ternary form. There the tainted value genuinely *can* reach the sink; OWASP labels them
safe only because the branch is unreachable in practice. CIA reports them because flow-insensitively the taint
is real — suppressing this pattern would raise the benchmark number while introducing real-world false negatives
(`bar = cond ? userInput : "default"` is exploitable in real code). We keep CIA honest over the score.

Still honestly bounded: **precision ~60% / FPR 14%**, mostly those dead-branch cases above. **`weakrand`/`hash`
stay 0** — no Java weak-random/weak-hash *detector* (a pattern gap, not data-flow). LDAP/XPath injection, trust
boundary and secure cookie are not targeted.

## Reproduce

The OWASP Benchmark sources are GPL-licensed and large, so they are not vendored here. Fetch them once (no auth),
then run the scorer:

```bash
BASE=https://raw.githubusercontent.com/OWASP-Benchmark/BenchmarkJava/master
SRC=$BASE/src/main/java/org/owasp/benchmark
mkdir -p /tmp/owasp/testcode /tmp/owasp/helpers
curl -sS "$BASE/expectedresults-1.2.csv" -o /tmp/owasp/expectedresults-1.2.csv
tail -n +2 /tmp/owasp/expectedresults-1.2.csv | cut -d, -f1 | tr -d ' ' | \
  xargs -P24 -I{} sh -c 'curl -sS "$0/testcode/{}.java" -o /tmp/owasp/testcode/{}.java' "$SRC"
for h in Utils DatabaseHelper SeparateClassRequest ThingInterface ThingFactory LDAPManager; do
  curl -sS "$SRC/helpers/$h.java" -o /tmp/owasp/helpers/$h.java; done

# --helpers enables the cross-file pass (same as the pipeline); omit it for per-file only.
python scripts/owasp_benchmark.py --testcode /tmp/owasp/testcode --csv /tmp/owasp/expectedresults-1.2.csv \
  --helpers /tmp/owasp/helpers
```

Scoring follows the OWASP convention: one test file = one case; a vulnerable case is a true positive when CIA
reports the mapped category in that file, else a false negative; a non-vulnerable case is a false positive when
CIA reports that category, else a true negative. The headline "Benchmark score" is Youden's J (TPR − FPR).
Numbers describe this dataset and this CIA version on the date above — never a guarantee for other code.
