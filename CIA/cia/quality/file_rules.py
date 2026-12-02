"""File-level quality rules applied to every analysed file (inside the worker processes).

Thresholds come from ``settings.analysis`` (documented in docs/ANALYSIS_METHODOLOGY.md).
``basis`` is "measured" when the metric comes from a real parser (Python AST, McCabe) or from exact
counting (lines, parameters), and "heuristic" when it is an estimate (keyword-based complexity,
brace-based nesting) or a judgement (naming consistency, comment density).
"""

from __future__ import annotations

from typing import Any

from cia.analyzers.base import FileTask, LanguageResult, QualityRec

RULES_VERSION = "1.0"
MAX_RECORDS_PER_FILE = 200
CODE_TYPES = {"source", "script", "database", "markup", "notebook"}
FUNCTION_KINDS = {"function", "method", "procedure"}


def _sev_scale(value: float, threshold: float, high_factor: float = 2.0) -> str:
    return "high" if value >= threshold * high_factor else "medium"


def evaluate(task: FileTask, lang: LanguageResult, line_stats: dict[str, Any], settings: Any) -> list[QualityRec]:
    a = settings.analysis
    out: list[QualityRec] = []
    is_code = (task.file_type or "") in CODE_TYPES
    m = lang.metrics or {}
    for s in lang.symbols:
        if s.kind not in FUNCTION_KINDS:
            continue
        cm = (s.metadata or {}).get("complexity_method", "")
        parsed = cm == "mccabe_ast"
        qn = s.qualified_name or s.name
        if s.length is not None and s.line_end is not None and s.length > a.long_function_lines:
            out.append(QualityRec(rule_id="QLT-LONG-FUNCTION", category="size", severity=_sev_scale(s.length, a.long_function_lines),
                                  message=f"{s.kind} '{qn}' is {s.length} lines long (threshold {a.long_function_lines})", line=s.line_start,
                                  symbol=qn, metric_name="function_lines", metric_value=float(s.length), threshold=float(a.long_function_lines),
                                  basis="measured"))
        if s.complexity is not None:
            if s.complexity > a.very_high_complexity:
                out.append(QualityRec(rule_id="QLT-VERY-HIGH-COMPLEXITY", category="complexity", severity="high",
                                      message=f"cyclomatic complexity {s.complexity} of '{qn}' exceeds {a.very_high_complexity}"
                                              + ("" if parsed else " (keyword estimate)"),
                                      line=s.line_start, symbol=qn, metric_name="cyclomatic_complexity", metric_value=float(s.complexity),
                                      threshold=float(a.very_high_complexity), basis="measured" if parsed else "heuristic"))
            elif s.complexity > a.high_complexity:
                out.append(QualityRec(rule_id="QLT-HIGH-COMPLEXITY", category="complexity", severity="medium",
                                      message=f"cyclomatic complexity {s.complexity} of '{qn}' exceeds {a.high_complexity}"
                                              + ("" if parsed else " (keyword estimate)"),
                                      line=s.line_start, symbol=qn, metric_name="cyclomatic_complexity", metric_value=float(s.complexity),
                                      threshold=float(a.high_complexity), basis="measured" if parsed else "heuristic"))
        if s.nesting is not None and s.nesting > a.deep_nesting:
            out.append(QualityRec(rule_id="QLT-DEEP-NESTING", category="nesting", severity=_sev_scale(s.nesting, a.deep_nesting, 1.6),
                                  message=f"'{qn}' nests control structures {s.nesting} levels deep (threshold {a.deep_nesting})",
                                  line=s.line_start, symbol=qn, metric_name="max_nesting", metric_value=float(s.nesting),
                                  threshold=float(a.deep_nesting), basis="measured" if parsed else "heuristic"))
        if s.params is not None and s.params > a.max_function_params:
            out.append(QualityRec(rule_id="QLT-TOO-MANY-PARAMETERS", category="maintainability", severity="low",
                                  message=f"'{qn}' takes {s.params} parameters (threshold {a.max_function_params})", line=s.line_start,
                                  symbol=qn, metric_name="parameters", metric_value=float(s.params), threshold=float(a.max_function_params),
                                  basis="measured"))
    total = int(line_stats.get("total") or 0)
    code = int(line_stats.get("code") or 0)
    comment = int(line_stats.get("comment") or 0)
    if is_code and total > a.long_file_lines:
        out.append(QualityRec(rule_id="QLT-LONG-FILE", category="size", severity="medium" if total > 3 * a.long_file_lines else "low",
                              message=f"file has {total} lines (threshold {a.long_file_lines})", line=1, metric_name="file_lines",
                              metric_value=float(total), threshold=float(a.long_file_lines), basis="measured"))
    todos = int(m.get("todo_count") or 0)
    if is_code and todos and (todos >= 10 or (code >= 50 and todos / max(code, 1) > 0.02)):
        out.append(QualityRec(rule_id="QLT-TODO-DENSITY", category="maintainability", severity="info",
                              message=f"{todos} TODO/FIXME/HACK markers in {code} code lines", line=None, metric_name="todo_count",
                              metric_value=float(todos), threshold=10.0, basis="measured"))
    naming = m.get("naming") or {}
    if isinstance(naming, dict):
        styles = {k: v for k, v in naming.items() if k in ("snake_case", "camelCase", "PascalCase") and v >= 3}
        total_named = sum(styles.values())
        if len(styles) >= 2 and total_named >= 8:
            minority = min(styles.values())
            if minority / total_named >= 0.25:
                out.append(QualityRec(rule_id="QLT-NAMING-INCONSISTENT", category="naming", severity="low",
                                      message="function names mix naming styles: " + ", ".join(f"{k}={v}" for k, v in sorted(styles.items())),
                                      line=None, metric_name="minority_style_share", metric_value=round(minority / total_named, 2),
                                      threshold=0.25, basis="heuristic"))
    broad = int(m.get("broad_except") or 0)
    if broad >= 3:
        out.append(QualityRec(rule_id="QLT-BROAD-EXCEPTION-HANDLING", category="error_handling", severity="low",
                              message=f"{broad} handlers catch the generic Exception/Throwable type", line=None, metric_name="broad_except",
                              metric_value=float(broad), threshold=3.0, basis="heuristic"))
    swallowed = int(m.get("swallowed_exceptions") or 0)
    already = sum(1 for q in lang.quality if q.category == "error_handling")
    if swallowed and not already:
        out.append(QualityRec(rule_id="QLT-SWALLOWED-ERRORS", category="error_handling", severity="medium",
                              message=f"{swallowed} error handler(s) ignore the caught error", line=None, metric_name="swallowed_exceptions",
                              metric_value=float(swallowed), threshold=0.0, basis="heuristic"))
    if is_code and code > 300 and comment / max(code + comment, 1) < 0.02 and task.language not in ("SQL", "HTML", "CSS", "JSON"):
        out.append(QualityRec(rule_id="QLT-LOW-COMMENT-DENSITY", category="documentation", severity="info",
                              message=f"{comment} comment lines for {code} code lines", line=None, metric_name="comment_ratio",
                              metric_value=round(comment / max(code + comment, 1), 4), threshold=0.02, basis="heuristic"))
    prints = int(m.get("print_calls") or m.get("console_calls") or m.get("console_writes") or m.get("stdout_prints") or 0)
    logs = int(m.get("log_calls") or 0)
    if is_code and not task.is_test and prints >= 15 and logs == 0:
        out.append(QualityRec(rule_id="QLT-PRINT-INSTEAD-OF-LOGGING", category="logging", severity="low",
                              message=f"{prints} print/console calls and no logging framework calls", line=None, metric_name="print_calls",
                              metric_value=float(prints), threshold=15.0, basis="heuristic"))
    if m.get("python2_print_statements"):
        out.append(QualityRec(rule_id="QLT-PYTHON2-SYNTAX", category="maintainability", severity="medium",
                              message="Python 2 syntax detected (print statements); file does not parse as Python 3", line=None,
                              metric_name="python2_print_statements", metric_value=float(m["python2_print_statements"]), basis="measured"))
    if is_code and int(m.get("max_line_length") or 0) > 1000:
        out.append(QualityRec(rule_id="QLT-VERY-LONG-LINES", category="maintainability", severity="info",
                              message=f"longest line has {m['max_line_length']} characters (generated or minified code?)", line=None,
                              metric_name="max_line_length", metric_value=float(m["max_line_length"]), threshold=1000.0, basis="measured"))
    if m.get("maintainability_index") is not None and float(m["maintainability_index"]) < 20 and code > 50:
        out.append(QualityRec(rule_id="QLT-LOW-MAINTAINABILITY-INDEX", category="maintainability", severity="medium",
                              message=f"maintainability index {m['maintainability_index']} (radon scale 0-100; < 20 is low)", line=None,
                              metric_name="maintainability_index", metric_value=float(m["maintainability_index"]), threshold=20.0,
                              basis="measured", tool="radon"))
    return out[:MAX_RECORDS_PER_FILE]
