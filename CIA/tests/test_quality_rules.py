"""File-level quality rules (thresholds, severities, measured vs heuristic basis)."""

from __future__ import annotations

from cia.analyzers.base import FileTask, LanguageResult, QualityRec, SymbolRec
from cia.core.config import CIASettings
from cia.quality.file_rules import RULES_VERSION, evaluate

S = CIASettings()


def task(lang: str = "Python", ftype: str = "source", is_test: bool = False) -> FileTask:
    return FileTask(1, "/x", "a/b.py", "b.py", lang, ftype, 1, "0" * 64, "utf-8", None, is_test)


def fn(name: str, length: int = 10, cx: int = 1, nesting: int = 0, params: int = 1, method: str = "mccabe_ast") -> SymbolRec:
    return SymbolRec(kind="function", name=name, qualified_name=name, line_start=5, line_end=5 + length - 1, length=length,
                     complexity=cx, nesting=nesting, params=params, metadata={"complexity_method": method})


def ids(recs: list[QualityRec]) -> dict[str, QualityRec]:
    return {r.rule_id: r for r in recs}


def test_version_constant():
    assert RULES_VERSION


def test_function_thresholds_and_severity():
    a = S.analysis
    lr = LanguageResult(symbols=[fn("ok"), fn("long", length=a.long_function_lines + 1), fn("huge", length=a.long_function_lines * 2 + 5),
                                 fn("cx", cx=a.high_complexity + 1), fn("vcx", cx=a.very_high_complexity + 1),
                                 fn("deep", nesting=a.deep_nesting + 1), fn("params", params=a.max_function_params + 1)])
    recs = evaluate(task(), lr, {"total": 100, "code": 80, "comment": 10}, S)
    by_sym = {(r.rule_id, r.symbol): r for r in recs}
    assert ("QLT-LONG-FUNCTION", "ok") not in by_sym
    assert by_sym[("QLT-LONG-FUNCTION", "long")].severity == "medium"
    assert by_sym[("QLT-LONG-FUNCTION", "huge")].severity == "high"
    assert by_sym[("QLT-HIGH-COMPLEXITY", "cx")].severity == "medium" and by_sym[("QLT-HIGH-COMPLEXITY", "cx")].basis == "measured"
    assert by_sym[("QLT-VERY-HIGH-COMPLEXITY", "vcx")].severity == "high"
    assert ("QLT-HIGH-COMPLEXITY", "vcx") not in by_sym  # only the stronger rule fires
    assert ("QLT-DEEP-NESTING", "deep") in by_sym and ("QLT-TOO-MANY-PARAMETERS", "params") in by_sym
    assert by_sym[("QLT-LONG-FUNCTION", "long")].line == 5


def test_keyword_estimates_are_heuristic():
    lr = LanguageResult(symbols=[fn("x", cx=S.analysis.high_complexity + 3, method="keyword_estimate")])
    r = ids(evaluate(task("JavaScript"), lr, {"total": 10, "code": 10, "comment": 0}, S))["QLT-HIGH-COMPLEXITY"]
    assert r.basis == "heuristic" and "keyword estimate" in r.message


def test_file_level_rules():
    a = S.analysis
    lr = LanguageResult(metrics={"todo_count": 12, "naming": {"snake_case": 6, "camelCase": 4}, "broad_except": 3, "swallowed_exceptions": 2,
                                 "print_calls": 20, "log_calls": 0, "maintainability_index": 10.0, "max_line_length": 5000})
    recs = ids(evaluate(task(), lr, {"total": a.long_file_lines * 4, "code": 400, "comment": 2}, S))
    assert recs["QLT-LONG-FILE"].severity == "medium"
    for rid in ("QLT-TODO-DENSITY", "QLT-NAMING-INCONSISTENT", "QLT-BROAD-EXCEPTION-HANDLING", "QLT-SWALLOWED-ERRORS",
                "QLT-PRINT-INSTEAD-OF-LOGGING", "QLT-LOW-MAINTAINABILITY-INDEX", "QLT-VERY-LONG-LINES", "QLT-LOW-COMMENT-DENSITY"):
        assert rid in recs, rid
    assert recs["QLT-NAMING-INCONSISTENT"].basis == "heuristic" and recs["QLT-LOW-MAINTAINABILITY-INDEX"].tool == "radon"


def test_no_size_rules_for_config_or_tests_prints():
    lr = LanguageResult(metrics={"print_calls": 50, "log_calls": 0})
    assert not evaluate(task("JSON", "config"), lr, {"total": 50_000, "code": 50_000, "comment": 0}, S)
    assert "QLT-PRINT-INSTEAD-OF-LOGGING" not in ids(evaluate(task(is_test=True), lr, {"total": 10, "code": 10, "comment": 0}, S))


def test_swallowed_not_double_reported():
    lr = LanguageResult(metrics={"swallowed_exceptions": 1},
                        quality=[QualityRec(rule_id="PY-SWALLOWED-EXCEPTION", category="error_handling", severity="medium", message="x")])
    assert "QLT-SWALLOWED-ERRORS" not in ids(evaluate(task(), lr, {"total": 1, "code": 1, "comment": 0}, S))
