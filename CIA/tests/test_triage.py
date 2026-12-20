"""Tests for finding triage: stable fingerprints, .ciaignore suppression, baseline diff (cia.triage)."""

from __future__ import annotations

from cia.triage import Baseline, Finding, Suppression, apply_triage, make_baseline, stable_fingerprint


def _f(rule="CIA-SEC-SSRF-PY", path="app/x.py", line=10, sev="high", cat="ssrf", evidence="requests.get(url)"):
    return Finding(rule_id=rule, path=path, line=line, severity=sev, category=cat, evidence=evidence)


# --- stable fingerprint -----------------------------------------------------


def test_fingerprint_survives_line_move():
    a = _f(line=10)
    b = _f(line=250)  # same rule/path/evidence, different line
    assert a.fingerprint == b.fingerprint


def test_fingerprint_ignores_whitespace_reformat():
    a = _f(evidence='requests.get("http://" + h)')
    b = _f(evidence='requests.get("http://"   +   h)')
    assert a.fingerprint == b.fingerprint


def test_fingerprint_distinguishes_rule_path_evidence():
    base = _f()
    assert base.fingerprint != _f(rule="CIA-SEC-XSS").fingerprint
    assert base.fingerprint != _f(path="app/y.py").fingerprint
    assert base.fingerprint != _f(evidence="other()").fingerprint


def test_fingerprint_falls_back_to_line_without_evidence():
    a = Finding("R", "p", 10, "high", "x", evidence="")
    b = Finding("R", "p", 11, "high", "x", evidence="")
    assert a.fingerprint != b.fingerprint  # no evidence -> line distinguishes
    assert stable_fingerprint("R", "p", "", 10) == a.fingerprint


# --- suppression (.ciaignore) -----------------------------------------------


def test_suppress_rule_everywhere():
    sup = Suppression.parse("CIA-SEC-SSRF-PY\n")
    assert sup.matches("CIA-SEC-SSRF-PY", "anywhere/x.py", "fp")
    assert not sup.matches("CIA-SEC-XSS", "anywhere/x.py", "fp")


def test_suppress_rule_under_glob_only():
    sup = Suppression.parse("CIA-SEC-XSS-PHP-ECHO legacy/**\n")
    assert sup.matches("CIA-SEC-XSS-PHP-ECHO", "legacy/p.php", "fp")
    assert not sup.matches("CIA-SEC-XSS-PHP-ECHO", "app/p.php", "fp")


def test_suppress_path_all_rules():
    sup = Suppression.parse("path: third_party/**\n")
    assert sup.matches("ANY-RULE", "third_party/lib.js", "fp")
    assert not sup.matches("ANY-RULE", "src/app.js", "fp")


def test_suppress_exact_fingerprint_case_insensitive():
    sup = Suppression.parse("fp: ABCDEF0123\n")
    assert sup.matches("R", "p", "abcdef0123")
    assert not sup.matches("R", "p", "deadbeef")


def test_suppress_comments_and_blanks_ignored():
    sup = Suppression.parse("# a comment\n\n   \nCIA-SEC-SSRF-PY  # trailing\n")
    assert len(sup.entries) == 1
    assert sup.matches("CIA-SEC-SSRF-PY", "x", "fp")


def test_suppress_empty_is_falsey_and_matches_nothing():
    sup = Suppression()
    assert not sup
    assert not sup.matches("R", "p", "fp")


# --- apply_triage -----------------------------------------------------------


def test_apply_suppression_moves_to_suppressed_bucket():
    sup = Suppression.parse("CIA-SEC-SSRF-PY\n")
    res = apply_triage([_f(), _f(rule="CIA-SEC-XSS")], sup)
    assert [x.rule_id for x in res.shown] == ["CIA-SEC-XSS"]
    assert [x.rule_id for x in res.suppressed] == ["CIA-SEC-SSRF-PY"]
    assert res.counts() == {"total": 2, "shown": 1, "suppressed": 1, "baselined": 0}


def test_apply_baseline_new_only():
    old = _f(path="a.py")
    new = _f(path="b.py", rule="CIA-SEC-XSS")
    bl = make_baseline([old])
    res = apply_triage([old, new], baseline_fingerprints=bl.fingerprints, new_only=True)
    assert [x.path for x in res.shown] == ["b.py"]
    assert [x.path for x in res.baselined] == ["a.py"]


def test_baseline_not_applied_without_new_only():
    old = _f()
    bl = make_baseline([old])
    res = apply_triage([old], baseline_fingerprints=bl.fingerprints, new_only=False)
    assert len(res.shown) == 1 and not res.baselined


def test_severity_floor_excludes_below_and_is_not_bucketed():
    res = apply_triage([_f(sev="low"), _f(sev="critical", rule="R2")], min_severity="high")
    assert [x.severity for x in res.shown] == ["critical"]
    # the low finding is filtered out entirely (not suppressed, not baselined)
    assert res.counts() == {"total": 2, "shown": 1, "suppressed": 0, "baselined": 0}


def test_order_suppression_before_baseline():
    # a finding both suppressed and in the baseline lands in 'suppressed' (suppression runs first)
    f = _f()
    sup = Suppression.parse("CIA-SEC-SSRF-PY\n")
    res = apply_triage([f], sup, make_baseline([f]).fingerprints, new_only=True)
    assert res.suppressed and not res.baselined


def test_worst_shown_rank():
    res = apply_triage([_f(sev="low"), _f(sev="medium", rule="R2")])
    assert res.worst_shown_rank() == 2  # medium
    assert apply_triage([]).worst_shown_rank() == -1


# --- baseline serialization -------------------------------------------------


def test_baseline_roundtrip():
    bl = make_baseline([_f(path="a.py"), _f(path="b.py", rule="R2")], cia_version="1.0.0", run_id="RUN-1")
    restored = Baseline.from_json(bl.to_json())
    assert restored.fingerprints == bl.fingerprints
    assert restored.cia_version == "1.0.0" and restored.run_id == "RUN-1"


def test_baseline_rejects_non_baseline_json():
    import pytest
    with pytest.raises(ValueError):
        Baseline.from_json('{"something": "else"}')
