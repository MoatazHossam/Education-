"""Multi-run portfolio risk board: GET /api/runs/<run>/risk-trend. See cia/api/routes_data.risk_trend."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from cia.api.app import create_app
from cia.core.constants import RunStatus
from cia.database.models import AnalysisRun
from cia.database.session import session_scope
from tests.test_reporting import build_populated_run


@pytest.fixture
def client(cia_home):
    return TestClient(create_app(cia_home), base_url="http://127.0.0.1")


def _complete(cia_home, run_id: str, when: datetime) -> None:
    with session_scope(cia_home.database_path) as s:
        s.execute(update(AnalysisRun).where(AnalysisRun.id == run_id).values(status=RunStatus.COMPLETED, created_at=when))


def test_risk_trend_groups_completed_runs_of_the_same_portfolio(client, cia_home, tmp_path):
    t0 = datetime(2026, 1, 1, 12, 0, 0)
    run_a = build_populated_run(cia_home, tmp_path / "a", name="app.zip")
    run_b = build_populated_run(cia_home, tmp_path / "b", name="app.zip", variant=1)
    _complete(cia_home, run_a, t0)
    _complete(cia_home, run_b, t0 + timedelta(days=7))

    d = client.get(f"/api/runs/{run_b}/risk-trend").json()
    assert d["group_by"] == "source_filename" and d["source_filename"] == "app.zip"
    assert [p["run_id"] for p in d["series"]] == [run_a, run_b]       # oldest-first
    assert d["series"][-1]["is_current"] is True and d["series"][0]["is_current"] is False
    for p in d["series"]:
        assert 0 <= p["portfolio_risk_index"] <= 100 and p["band"] in ("low", "medium", "high", "critical")
        assert p["total_findings"] >= 1  # the fixture seeds a critical + a low finding
    assert "absence of findings" in d["note"].lower()


def test_risk_trend_other_portfolios_are_not_mixed_in(client, cia_home, tmp_path):
    run_a = build_populated_run(cia_home, tmp_path / "a", name="app.zip")
    other = build_populated_run(cia_home, tmp_path / "o", name="other.zip")
    _complete(cia_home, run_a, datetime(2026, 2, 1))
    _complete(cia_home, other, datetime(2026, 2, 2))
    ids = [p["run_id"] for p in client.get(f"/api/runs/{run_a}/risk-trend").json()["series"]]
    assert ids == [run_a] and other not in ids


def test_risk_trend_includes_current_run_even_if_not_completed(client, cia_home, tmp_path):
    run = build_populated_run(cia_home, tmp_path / "a", name="wip.zip")  # left not-completed
    d = client.get(f"/api/runs/{run}/risk-trend").json()
    assert d["count"] == 1 and d["series"][0]["run_id"] == run and d["series"][0]["is_current"] is True
