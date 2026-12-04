"""Regression coverage for the report boundary used by independent agents."""
import json
import statistics

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.portfolio_report import summarize_portfolio


BASE = 1704067200
TIMES = [BASE + i * 3600 for i in range(5)]


def _portfolio():
    return {
        "version": "qtbs-portfolio-v1", "interval_seconds": 3600,
        "assets": {
            "BTCUSDT": {"close": list(map(list, zip(TIMES, [100, 105, 103, 107, 110]))),
                        "exposure_pct": [[TIMES[-1], 50.0]]},
            "ETHUSDT": {"close": list(map(list, zip(TIMES, [50, 51, 52, 49, 48]))),
                        "exposure_pct": [[TIMES[-1], -30.0]]},
        },
        "net_pnl": {"BTCUSDT": 25, "ETHUSDT": -5},
    }


def _manifest():
    return {
        "record_version": "qtbs-report-v1", "title": "Independent hedge",
        "params": {"initial_cash": 1000, "timeframe": "1h", "return_basis": "simple_no_flows",
                   "drawdown_basis": "close", "currency": "USDT"},
        "metrics": {"final_equity": 1020, "total_return_pct": 2, "max_drawdown_pct": 0},
        "equity_series": [[t, 1000 + i * 5] for i, t in enumerate(TIMES)],
        "artifacts": {"portfolio": "portfolio.json"},
        "audit": {"version": 2, "status": "passed"},
    }


@pytest.fixture
def api(tmp_path, monkeypatch):
    from module.modules import run_history
    monkeypatch.setattr(run_history, "RUN_HISTORY_DIR", str(tmp_path / "runs"))
    return TestClient(create_app(start_background=False, library_path=tmp_path / "library.json",
                                 data_root=tmp_path / "data"), headers={"x-qtbs": "1", "host": "127.0.0.1"})


def test_relationship_uses_previous_regular_observation_on_both_legs():
    data = _portfolio()
    valid = summarize_portfolio(data, _manifest()["equity_series"], _manifest()["params"])
    assert valid["relationships"][0][1]["n"] == 4
    returns = [[b[1] / a[1] - 1 for a, b in zip(asset["close"], asset["close"][1:])]
               for asset in data["assets"].values()]
    assert valid["relationships"][0][1]["r"] == pytest.approx(statistics.correlation(*returns))
    # The ETH series lacks t2, so two adjacent returns lose coverage. The gap
    # cannot be turned into a two-hour return or a zero return.
    del data["assets"]["ETHUSDT"]["close"][2]
    missing = summarize_portfolio(data, _manifest()["equity_series"], _manifest()["params"])
    assert missing["relationships"][0][1] == {"r": None, "n": 2}
    data["assets"]["ETHUSDT"]["close"].append(data["assets"]["ETHUSDT"]["close"][-1])
    with pytest.raises(ValueError, match="duplicate"):
        summarize_portfolio(data, _manifest()["equity_series"], _manifest()["params"])


def test_agent_publication_blocks_bad_metrics_and_invalidates_mutated_artifacts(api, tmp_path):
    path, asset = tmp_path / "record.json", tmp_path / "portfolio.json"
    data = _manifest()
    portfolio = _portfolio()
    asset.write_text(json.dumps(portfolio), encoding="utf-8")
    data["metrics"]["total_return_pct"] = 23
    path.write_text(json.dumps(data), encoding="utf-8")
    result = api.post("/api/agent/reports", json={"path": str(path)})
    assert result.status_code == 400 and "总收益" in result.json()["detail"]
    assert api.get("/api/library/sources").json()["sources"] == []

    data["metrics"]["total_return_pct"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    result = api.post("/api/agent/reports", json={"path": str(path)})
    assert result.status_code == 201, result.text
    report_route = result.json()["report_api_url"]
    assert result.json()["validation"]["published"]
    report = api.get(report_route).json()
    assert report["audit"] is None
    assert report["route_symbols"] == ["BTCUSDT", "ETHUSDT"]
    assert report["portfolio"]["assets"]["ETHUSDT"]["exposure_pct"][-1][1] == -30
    assert report["external_validation"]["status"] == "consistent"

    # Valid-looking replacement values with the same shape cannot silently
    # change a version already published to the UI.
    portfolio["assets"]["BTCUSDT"]["close"][1][1] = 106
    asset.write_text(json.dumps(portfolio), encoding="utf-8")
    report = api.get(report_route).json()
    assert report["external_validation"]["status"] == "failed"
    assert not report["metrics"] and not report["equity_series"] and "portfolio" not in report
    assert api.get("/api/library/reports").json()["runs"][0]["total_return_pct"] is None
    assert api.post("/api/agent/reports", json={"path": str(path)}).status_code == 400
