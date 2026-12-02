"""Microsoft tooling integration: detection only by default, never executed without explicit authorisation."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cia.core.config import CIASettings
from cia.d365 import compiler


def _settings(**d365) -> CIASettings:
    s = CIASettings()
    for k, v in d365.items():
        setattr(s.d365, k, v)
    return s


def test_detect_absent_tooling():
    info = compiler.detect_d365_tooling(_settings(xppc_path=""))
    if any(Path(p).is_file() for p in compiler.COMMON_XPPC):  # pragma: no cover - only on a D365 dev VM
        pytest.skip("real D365 tooling present on this machine")
    assert info["xppc"] is None and "not found" in info["note"]


def test_detect_configured_but_not_authorised(tmp_path: Path):
    fake = tmp_path / "xppc.exe"
    fake.write_bytes(b"not a real compiler")
    info = compiler.detect_d365_tooling(_settings(xppc_path=str(fake)))
    assert info["xppc"] == str(fake) and info["allowed"] is False and "not authorised" in info["note"]


def test_run_compiler_refuses_without_authorisation(monkeypatch, tmp_path: Path):
    def boom(*a, **k):  # pragma: no cover - must never be called
        raise AssertionError("subprocess executed without authorisation")

    monkeypatch.setattr(subprocess, "run", boom)
    ctx = SimpleNamespace(settings=_settings(allow_compiler_runs=False), run_id="RUN-X", outputs_dir=tmp_path)
    res = compiler.run_compiler(ctx, {"xppc": str(tmp_path / "xppc.exe")}, [{"package": "CIAXCore"}])
    assert res["status"] == "skipped" and res["diagnostics"] == []


def test_build_command_never_contains_sync_or_deploy(tmp_path: Path):
    s = _settings(packages_dir=str(tmp_path / "pkgs"))
    cmd = compiler.build_command({"xppc": "xppc.exe", "packages_dir": str(tmp_path / "pkgs")}, "CIAXCore", tmp_path / "out", s)
    joined = " ".join(cmd).lower()
    assert "-modelmodule=ciaxcore" in joined and "-xmllog=" in joined
    assert not any(f in joined for f in ("sync", "deploy"))
    with pytest.raises(ValueError):
        compiler.build_command({"xppc": "xppc.exe", "packages_dir": "x"}, "CIAXDeploy", tmp_path / "o", s)


def test_authorised_run_parses_ms_diagnostics_with_source_labels(monkeypatch, tmp_path: Path):
    """Simulates the *output files* of an authorised run (the test itself executes nothing)."""
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = Path(kw["cwd"])
        (out / "CIAXCore.compile.xml").write_text(
            "<Diagnostics><Diagnostic><Severity>Error</Severity><Code>XPP0001</Code><Message>Synthetic error</Message>"
            "<Path>AxClass/CIAXA</Path><Line>12</Line></Diagnostic><Diagnostic><Severity>Warning</Severity><Code>BPErrorX</Code>"
            "<DiagnosticType>BestPractice</DiagnosticType><Message>Synthetic BP</Message></Diagnostic></Diagnostics>", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(compiler.subprocess, "run", fake_run)
    ctx = SimpleNamespace(settings=_settings(allow_compiler_runs=True, packages_dir=str(tmp_path)), run_id="RUN-X", outputs_dir=tmp_path)
    res = compiler.run_compiler(ctx, {"xppc": "xppc.exe", "packages_dir": str(tmp_path)}, [{"package": "CIAXCore"}])
    assert len(calls) == 1 and res["status"] == "ok"
    src = {d["rule_id"]: d["source"] for d in res["diagnostics"]}
    assert src == {"XPP0001": "ms_compiler", "BPErrorX": "ms_best_practice"}
    err = next(d for d in res["diagnostics"] if d["rule_id"] == "XPP0001")
    assert err["line"] == 12 and err["severity"] == "high"


def test_parse_text_log():
    rows = compiler.parse_compiler_log("R", "AxClass/CIAXA.xpp(10,5): error XPP1234: Synthetic message\nnoise\n"
                                            "AxTable/CIAXT.xml(3): warning BPCheckX: Synthetic bp\n", "CIAXCore")
    assert [(r["rule_id"], r["source"], r["line"]) for r in rows] == [("XPP1234", "ms_compiler", 10), ("BPCheckX", "ms_best_practice", 3)]
