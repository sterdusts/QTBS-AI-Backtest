"""防回测结果错位：截断探针（未来函数）、二次审核（独立重算 + 对账）、任务拦截、旧记录补核。"""

import copy
import json
import time

import pytest
from fastapi.testclient import TestClient

from module.analysis import result_audit
from module.modules import run_history
from module.Strategy.behavior_check import build_synthetic_kline, lookahead_probe, run_behavior_check
from module.Strategy.backtest_runner import run_prepared
from module.Strategy.strategy_loader import load_strategy_func_from_code
from server import jobs as jobs_mod
from server import records
from server.app import create_app

GOOD = '''
import pandas as pd
import numpy as np
CONTRACT_VERSION = 1


def generate_signals(df):
    df = df.copy()
    fast = df["close"].ewm(span=12, adjust=False).mean()
    slow = df["close"].ewm(span=26, adjust=False).mean()
    df["target_position"] = np.where(fast > slow, 1, -1).astype(int)
    hi = df["close"].rolling(20, min_periods=1).max()
    lo = df["close"].rolling(20, min_periods=1).min()
    df["stop_loss_price"] = np.where(df["target_position"] == 1, hi * 0.9, lo * 1.1)
    return df
'''
# 全样本标准化：每一根都用到了之后的数据
FUTURE_NORM = GOOD.replace(
    'df["target_position"] = np.where(fast > slow, 1, -1).astype(int)',
    'z = (df["close"] - df["close"].mean()) / df["close"].std()\n'
    '    df["target_position"] = np.where(z > 0, 1, -1).astype(int)')
# 止损价用未来最高点（倒序累计最大值）
FUTURE_STOP = GOOD.replace('hi * 0.9', 'df["close"][::-1].cummax()[::-1] * 0.5')


def _prepared(code, periods=600):
    return {"route_version": 1, "route_symbols": ["BTCUSDT"], "strategy_code": code, "timeframe": "4h",
            "data": None, "df": build_synthetic_kline(periods=periods), "display_symbol": "BTCUSDT",
            "price_market": "spot"}


ENGINE = dict(initial_cash=1000.0, fee_rate=0.0005, slippage=0.0003, leverage=1, position_size=1.0)


# ---------------------------------------------------------------- 截断探针
def test_probe_passes_clean_code_and_catches_future_data():
    df = build_synthetic_kline()
    assert lookahead_probe(load_strategy_func_from_code(GOOD), df)["ok"] is True
    bad = lookahead_probe(load_strategy_func_from_code(FUTURE_NORM), df)
    assert bad["ok"] is False and bad["issues"][0]["column"] == "target_position"
    stop = lookahead_probe(load_strategy_func_from_code(FUTURE_STOP), df)
    assert stop["ok"] is False and stop["issues"][0]["column"] == "stop_loss_price"
    # 行为检查把探针结果带出来
    assert run_behavior_check(GOOD)["lookahead"]["ok"] is True
    assert run_behavior_check(FUTURE_NORM)["lookahead"]["ok"] is False


# ---------------------------------------------------------------- 二次审核
def test_audit_passes_honest_result_and_catches_tampering():
    prepared = _prepared(GOOD)
    run = run_prepared(prepared, ENGINE, min_klines=100)
    audit = result_audit.audit_backtest(prepared, run, ENGINE, strategy_code=GOOD)
    status = {c["key"]: c["status"] for c in audit["checks"]}
    assert audit["status"] == "passed", audit
    assert status == {"lookahead": "passed", "coverage": "passed", "engine_match": "passed", "stop_side": "passed",
                      "ledger": "passed", "fills": "passed"}

    # 篡改一笔成交的离场价：独立引擎对不上、成交价也不在 K 线里
    forged = copy.deepcopy(run)
    trade = forged["result"]["trades"][1]
    trade["exit_price"] = trade["exit_raw_price"] = trade["exit_price"] * 1.5
    audit = result_audit.audit_backtest(prepared, forged, ENGINE, strategy_code=GOOD)
    status = {c["key"]: c["status"] for c in audit["checks"]}
    assert audit["status"] == "failed" and status["engine_match"] == "failed" and status["fills"] == "failed"

    # 篡改期末权益：账目对不上
    forged = copy.deepcopy(run)
    forged["result"]["metrics"]["final_equity"] *= 1.01
    audit = result_audit.audit_backtest(prepared, forged, ENGINE, strategy_code=GOOD)
    ledger = next(c for c in audit["checks"] if c["key"] == "ledger")
    assert ledger["status"] == "failed" and "curve_end" in ledger["params"]["problems"]

    # 用到未来数据的策略：截断探针在真实（这里是合成）数据上也会失败
    prepared = _prepared(FUTURE_NORM)
    run = run_prepared(prepared, ENGINE, min_klines=100)
    audit = result_audit.audit_backtest(prepared, run, ENGINE, strategy_code=FUTURE_NORM)
    assert next(c for c in audit["checks"] if c["key"] == "lookahead")["status"] == "failed"


def test_display_check_compares_record_to_full_result():
    prepared = _prepared(GOOD)
    result = run_prepared(prepared, ENGINE, min_klines=100)["result"]
    from module.modules.backtest_metrics import drawdown_trace

    values = result_audit._curve_series(result["equity_curve"])
    dd = drawdown_trace(result["equity_curve"])[-1]
    record = run_history.build_run_record(
        prompt="", strategy_code=GOOD, market="crypto", params={}, metrics=copy.deepcopy(result["metrics"]),
        chart_file=None, timestamp_utc="", trades=copy.deepcopy(result["trades"]),
        equity=[row[1] for row in values], extra={
            "equity_series": values, "series_original_count": len(values),
            "drawdown_series": [[row[0], float(dd[i] * 100)] for i, row in enumerate(values)],
        },
    )
    assert result_audit.check_display(record, result)["status"] == "passed"
    forged = copy.deepcopy(record)
    forged["equity_series"][30][1] *= 0.9
    forged["trades"][-1]["exit_price"] *= 1.1
    forged["metrics"]["annual_return_pct"] += 99
    forged["drawdown_series"][12][1] -= 40
    assert set(result_audit.check_display(forged, result)["params"]["problems"]) == {
        "equity_series", "trades", "metrics", "drawdown_series",
    }
    assert result_audit.overall([
        {"key": "engine_match", "status": "skipped"}, {"key": "ledger", "status": "passed"},
    ]) == "warning"


# ---------------------------------------------------------------- 任务：拦截与留档
@pytest.fixture()
def runs_dir(tmp_path, monkeypatch):
    d = tmp_path / "runs"
    d.mkdir()
    monkeypatch.setattr(run_history, "RUN_HISTORY_DIR", str(d))
    records._SUMMARY_CACHE.clear()
    records.INFLIGHT.clear()
    return d


@pytest.fixture()
def client(runs_dir, tmp_path, monkeypatch):
    df = build_synthetic_kline(periods=900)

    def fake_load(code, symbol, timeframe, start, end, **_):
        return {"route_version": 1, "route_symbols": ["BTCUSDT"], "strategy_code": code, "timeframe": timeframe,
                "data": None, "df": df, "display_symbol": "BTCUSDT", "price_market": "spot"}

    monkeypatch.setattr(jobs_mod, "load_for_backtest", fake_load)
    monkeypatch.setattr(jobs_mod, "save_strategy_code_audit", lambda code: None)
    monkeypatch.setattr("module.analysis.robustness.load_for_backtest", fake_load)
    monkeypatch.setattr("server.run_audit.load_for_backtest", fake_load)
    app = create_app(start_background=False, library_path=tmp_path / "strategy_library.json",
                     data_root=tmp_path / "data_library")
    return TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})


def _wait(client, job_id):
    deadline = time.time() + 120
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_job_blocks_future_data_and_audits_clean_runs(client):
    r = client.post("/api/jobs", json={"kind": "rerun", "code": FUTURE_NORM, "thread_id": "taudit01",
                                       "thread_title": "未来函数", "cfg": {"start": "2023-01-01"}})
    job = _wait(client, r.json()["id"])
    assert job["status"] == "error" and "未来数据" in job["error"] and job["run_id"] is None
    assert [s["status"] for s in job["steps"]][-2:] == ["skipped", "skipped"]

    r = client.post("/api/jobs", json={"kind": "rerun", "code": GOOD, "thread_id": "taudit01",
                                       "thread_title": "干净", "cfg": {"start": "2023-01-01"}})
    job = _wait(client, r.json()["id"])
    assert job["status"] == "done", job
    run = client.get(f"/api/runs/{job['run_id']}").json()
    assert run["params"]["trigger_timing"] == result_audit.TRIGGER_TIMING
    assert run["audit"]["status"] == "passed"
    assert {c["key"] for c in run["audit"]["checks"]} >= {"lookahead", "engine_match", "ledger", "fills", "display"}
    assert run["audit_status"] == "passed"


def test_reaudit_marks_legacy_trigger_records(client, runs_dir):
    rec = run_history.build_run_record(
        prompt="旧口径止损", strategy_code=GOOD, market="crypto",
        params={"symbol": "BTCUSDT", "route_symbols": ["BTCUSDT"], "timeframe": "4h", "requested_start": "2023-01-01",
                "requested_end": "2023-06-01", "actual_start": "2024-01-01 00:00:00", "actual_end": "2024-05-20 00:00:00",
                "initial_cash": 1000, "leverage": 1, "position_size_percent": 100, "fee_rate_percent": 0.05,
                "slippage_percent": 0.03},
        metrics={"total_return_pct": 99.0, "final_equity": 1990.0, "trade_count": 3},
        chart_file=None, timestamp_utc="2026-12-01 10:00:00 UTC", equity=[1000, 1990])
    path = runs_dir / "run_2026-12-01_10-00-00_UTC_legacy01.json"
    path.write_text(json.dumps(run_history._json_safe(rec), ensure_ascii=False), encoding="utf-8")

    r = client.post("/api/runs/2026-12-01_10-00-00_UTC_legacy01/audit")
    assert r.status_code == 200, r.text
    audit = r.json()["audit"]
    status = {c["key"]: c["status"] for c in audit["checks"]}
    assert audit["status"] == "failed" and status["legacy_trigger_timing"] == "failed"
    assert status["reproduce"] == "warning" and status["engine_match"] == "passed"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["audit"]["status"] == "failed" and saved["prompt"] == "旧口径止损"
    assert client.get("/api/runs").json()["runs"][0]["audit_status"] == "failed"
    assert client.post("/api/runs/2026-01-01_00-00-00_UTC_missing0/audit").status_code == 404


def test_new_runs_carry_drawdown_window_and_reaudit_backfills_it(client, runs_dir):
    r = client.post("/api/jobs", json={"kind": "rerun", "code": GOOD, "thread_id": "tddwin01",
                                       "thread_title": "回撤区间", "cfg": {"start": "2023-01-01"}})
    job = _wait(client, r.json()["id"])
    assert job["status"] == "done", job
    m = client.get(f"/api/runs/{job['run_id']}").json()["metrics"]
    assert m["max_drawdown_peak_time"] < m["max_drawdown_trough_time"]
    assert m["max_drawdown_trough_equity"] < m["max_drawdown_peak_equity"]
    assert m["max_drawdown_trough_equity"] / m["max_drawdown_peak_equity"] - 1 == pytest.approx(m["max_drawdown_pct"] / 100)

    # 旧留档没有这些字段：补核重跑逐笔一致时补上，其他指标不动
    path = next(runs_dir.glob(f"run_{job['run_id']}.json"))
    rec = json.loads(path.read_text(encoding="utf-8"))
    for k in [k for k in rec["metrics"] if k.startswith("max_drawdown_") and k != "max_drawdown_pct"]:
        del rec["metrics"][k]
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    audit = client.post(f"/api/runs/{job['run_id']}/audit").json()["audit"]
    assert next(c for c in audit["checks"] if c["key"] == "reproduce")["status"] == "passed"
    again = client.get(f"/api/runs/{job['run_id']}").json()["metrics"]
    assert {k: again[k] for k in m} == m


def test_new_runs_carry_benchmark_series_and_reaudit_backfills_it(client, runs_dir):
    r = client.post("/api/jobs", json={"kind": "rerun", "code": GOOD, "thread_id": "tdbench1",
                                       "thread_title": "持有线", "cfg": {"start": "2023-01-01"}})
    job = _wait(client, r.json()["id"])
    assert job["status"] == "done", job
    run = client.get(f"/api/runs/{job['run_id']}").json()
    bench, equity = run["benchmark_series"], run["equity_series"]
    cash = run["params"]["initial_cash"]
    # 与权益序列逐点对齐；起点 = 初始资金 × 首根收盘 / 首根开盘，末点 = 初始资金 × (1 + 买入持有收益)
    assert [t for t, _ in bench] == [t for t, _ in equity]
    assert all(v is not None and v > 0 for _, v in bench)
    assert bench[-1][1] == pytest.approx(cash * (1 + run["bh_return_pct"] / 100), rel=1e-9)

    # 旧留档没有这条序列：补核重跑逐笔一致时用同一份 K 线补上，结果和新回测存的一样
    path = next(runs_dir.glob(f"run_{job['run_id']}.json"))
    rec = json.loads(path.read_text(encoding="utf-8"))
    del rec["benchmark_series"]
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    assert client.get(f"/api/runs/{job['run_id']}").json()["benchmark_series"] is None
    audit = client.post(f"/api/runs/{job['run_id']}/audit").json()["audit"]
    assert next(c for c in audit["checks"] if c["key"] == "reproduce")["status"] == "passed"
    again = client.get(f"/api/runs/{job['run_id']}").json()["benchmark_series"]
    assert [t for t, _ in again] == [t for t, _ in bench]
    assert [v for _, v in again] == pytest.approx([v for _, v in bench], rel=1e-12)


def test_failed_display_audit_never_publishes_run(client, runs_dir, monkeypatch):
    monkeypatch.setattr(result_audit, "check_display",
                       lambda *_: {"key": "display", "status": "failed", "params": {"problems": ["trades"]}})
    response = client.post("/api/jobs", json={"kind": "rerun", "code": GOOD})
    job = _wait(client, response.json()["id"])
    assert job["status"] == "error" and job["run_id"] is None
    assert "display" in job["error"]
    assert not list(runs_dir.iterdir())


def test_corrected_run_uses_saved_intraday_window_and_config(client, runs_dir):
    bars = build_synthetic_kline(periods=900).index
    start, end = bars[1], bars[201]  # Last bar is before the end of its UTC day.
    record = run_history.build_run_record(
        prompt="Original", strategy_code=GOOD, market="crypto", chart_file=None, timestamp_utc="",
        params={"symbol": "BTCUSDT", "timeframe": "4h", "actual_start": str(start), "actual_end": str(end),
                "kline_count": 201, "initial_cash": 1234, "fee_rate_percent": 0.05},
        metrics={})
    path = runs_dir / "run_2026-12-01_10-00-00_UTC_original.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    lineage = {"reason": "trigger_timing_v2.3", "parent": {"ref": {"run_id": records.run_id_of(path)}}}
    response = client.post("/api/jobs", json={"kind": "rerun", "code": GOOD, "lineage": lineage,
                                               "cfg": {"start": "2023-01-01", "initial_cash": 9999}})
    assert response.status_code == 200, response.text
    job = _wait(client, response.json()["id"])
    assert job["status"] == "done", job
    result = client.get(f"/api/runs/{job['run_id']}").json()
    assert result["params"]["input_kline_count"] == 201
    assert result["params"]["input_end"] == str(end)
    assert result["params"]["initial_cash"] == 1234


def test_reaudit_rejects_curve_tampering_with_identical_terminal_values(client, runs_dir):
    response = client.post("/api/jobs", json={"kind": "rerun", "code": GOOD})
    job = _wait(client, response.json()["id"])
    assert job["status"] == "done", job
    path = next(runs_dir.glob(f"run_{job['run_id']}.json"))
    record = json.loads(path.read_text(encoding="utf-8"))
    record["audit"]["version"] = 1
    record["equity_series"][40][1] += 100
    path.write_text(json.dumps(record), encoding="utf-8")
    route = f"/api/runs/{job['run_id']}"
    assert client.get(route).json()["audit"]["status"] == "warning"
    audit = client.post(route + "/audit").json()["audit"]
    assert next(check for check in audit["checks"] if check["key"] == "reproduce")["status"] == "warning"


def test_input_gaps_and_volume_revisions_are_detected():
    from module.modules.market_data_validation import price_fingerprint

    prepared = _prepared(GOOD)
    frame = prepared["df"]
    edited = frame.copy()
    edited.loc[frame.index[12], "volume"] *= 2
    assert price_fingerprint(edited) != price_fingerprint(frame)
    prepared["df"] = frame.drop(frame.index[12])
    audit = result_audit.audit_backtest(prepared, run_prepared(prepared, ENGINE), ENGINE, strategy_code=GOOD)
    coverage = next(check for check in audit["checks"] if check["key"] == "coverage")
    assert coverage["status"] == "warning" and coverage["params"]["missing"] == 1
    assert audit["status"] == "warning"


def test_portfolio_reconciles_episodes_and_uses_fills_for_costs(runs_dir):
    code = """
import pandas as pd
CONTRACT_VERSION = 2
SYMBOLS = ["BTCUSDT", "ETHUSDT"]
def generate_signals(data):
    index = data["BTCUSDT"].index
    return pd.DataFrame({"BTCUSDT": 0.35, "ETHUSDT": -0.3}, index=index)
"""
    df = build_synthetic_kline(periods=200)
    other = df.copy()
    other[["open", "high", "low", "close"]] *= 0.8
    prepared = {"route_version": 2, "route_symbols": ["BTCUSDT", "ETHUSDT"],
                "display_symbol": "BTCUSDT + ETHUSDT", "strategy_code": code, "timeframe": "4h",
                "data": {"BTCUSDT": df, "ETHUSDT": other}, "price_market": "spot"}
    run = run_prepared(prepared, ENGINE)
    result = run["result"]
    assert result_audit.check_ledger(result, ENGINE["initial_cash"], 2)["status"] == "passed"
    match = lambda run: next(c for c in result_audit.audit_backtest(
        prepared, run, ENGINE, strategy_code=code)["checks"] if c["key"] == "engine_match")
    assert match(run)["status"] == "passed"
    mismatch = copy.deepcopy(run)
    mismatch["result"]["exposure_curve"][3]["ETHUSDT"] *= -1
    mismatch["result"]["fills"][-1]["fee"] += 1
    assert match(mismatch)["params"]["problems"] == ["fills", "exposure"]
    forged = copy.deepcopy(result)
    forged["trades"][0]["net_pnl"] += 10
    assert result_audit.check_ledger(forged, ENGINE["initial_cash"], 2)["params"]["problems"] == ["pnl_sum"]

    record = run_history.build_run_record(
        prompt="", strategy_code=code, market="crypto", params={"contract_version": 2},
        metrics=result["metrics"], chart_file=None, timestamp_utc="",
        trades=result["trades"])
    path = run_history.save_managed_run(record, runs_dir, equity=result["equity_curve"],
                                        trades=result["trades"], fills=result["fills"])
    costs = records.detail(records.run_id_of(path))["cost_totals"]
    assert costs["basis"] == "fills"
    assert costs["trades"] == len(result["fills"]) > len(result["trades"])
    assert costs["fee"] == pytest.approx(sum(f["fee"] for f in result["fills"]))
    assert costs["slippage"] == pytest.approx(sum(f["qty"] * abs(f["price"] - f["raw_price"]) for f in result["fills"]))
