"""Detecting a D365 FO *deployable package* (a compiled build/deployment artifact) and
warning the user to point CIA at model source instead. See cia/d365/phase.py."""

from __future__ import annotations

import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.phase import _deployable_package_signal, _dp_model_name
from cia.d365.sample import write_synthetic_d365_repo
from cia.database.models import RunEvent
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]


def _deployable_zip(tmp_path: Path) -> Path:
    """A minimal stand-in for an AXDeployablePackage_*.zip: the deployment installer and
    topology data, a Scripts runbook, and a (compiled) custom model package — no X++ source."""
    z = tmp_path / "AXDeployablePackage_20261222.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AXUpdateInstaller.exe", b"MZ\x00\x00 not a real binary")
        zf.writestr("DefaultTopologyData.xml", "<Topology/>")
        zf.writestr("HotfixInstallationInfo.xml", "<HotfixInstallationInfo/>")
        zf.writestr("AOSService/Scripts/AdjustSQLSequences.sql", "SELECT 1;")
        zf.writestr("AOSService/Scripts/AosServiceConfiguration.ps1", "Write-Host 'deploy'")
        zf.writestr("AOSService/Packages/files/dynamicsax-paradisepolicy.7.0.7521.60.nupkg", b"PK\x03\x04 compiled model")
        zf.writestr("AOSService/Packages/files/dynamicsax-paradisepayroll.7.0.7521.60.nupkg", b"PK\x03\x04 compiled model")
    return z


def _source_zip(tmp_path: Path) -> Path:
    """A genuine D365 model-source tree (Descriptor/AxClass/... metadata XML)."""
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    z = tmp_path / "source.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def test_dp_model_name_strips_version_and_extension():
    assert _dp_model_name("dynamicsax-paradisepolicy.7.0.7521.60.zip") == "dynamicsax-paradisepolicy"
    assert _dp_model_name("dynamicsax-ApplicationSuite.nupkg") == "dynamicsax-ApplicationSuite"


def test_deployable_package_is_detected_and_warns(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_deployable_zip(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        events = s.execute(select(RunEvent).where(RunEvent.run_id == run_id)).scalars().all()
    warn = [e for e in events if e.code == "d365_deployable_package"]
    assert len(warn) == 1, {e.code for e in events}
    msg = warn[0].message
    assert warn[0].level == "warning"
    # It names the compiled custom models and points at model source as the fix.
    assert "dynamicsax-paradisepolicy" in msg and "dynamicsax-paradisepayroll" in msg
    assert "model SOURCE" in msg and "PackagesLocalDirectory" in msg


def test_genuine_model_source_does_not_warn(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_source_zip(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        codes = {e.code for e in s.execute(select(RunEvent).where(RunEvent.run_id == run_id)).scalars()}
    assert "d365_deployable_package" not in codes


def test_signal_reports_markers_and_models(cia_home, run_pipeline_for, tmp_path):
    """_deployable_package_signal names which markers fired and the compiled models."""
    run_id = run_pipeline_for(_deployable_zip(tmp_path), phases=["validation", "extraction", "inventory", "discovery"])

    class _Ctx:  # minimal stand-in for PipelineContext (only .run_id and .session() are used)
        def __init__(self, rid):
            self.run_id = rid

        def session(self):
            return session_scope(cia_home.database_path)

    signal = _deployable_package_signal(_Ctx(run_id))
    assert signal is not None
    assert {"topology", "model_packages"} <= set(signal["markers"])
    assert "dynamicsax-paradisepolicy" in signal["models"]
