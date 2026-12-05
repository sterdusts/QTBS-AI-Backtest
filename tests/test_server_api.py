"""
新界面后端（server/）测试：访问控制、留档列表/会话/详情、稳健性视图、后台任务流水线。

任务流水线用合成 K 线替换数据加载，真实跑引擎 + 稳健性分析，不打网络、不调 AI。
"""

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from module.modules import run_history
from module.Strategy.behavior_check import build_synthetic_kline
from server import jobs as jobs_mod
from server import records, robustness_view
from server.app import create_app

EMA_CODE = '''
import pandas as pd
import numpy as np

CONTRACT_VERSION = 1


def generate_signals(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    fast = df["close"].ewm(span=12, adjust=False).mean()
    slow = df["close"].ewm(span=26, adjust=False).mean()
    df["target_position"] = np.where(fast > slow, 1, 0)
    df["target_position"] = df["target_position"].astype(int)
    return df
'''


@pytest.fixture()
def runs_dir(tmp_path, monkeypatch):
    d = tmp_path / "runs"
    d.mkdir()
    monkeypatch.setattr(run_history, "RUN_HISTORY_DIR", str(d))
    records._SUMMARY_CACHE.clear()
    records.INFLIGHT.clear()
    return d


@pytest.fixture()
def client(runs_dir):
    app = create_app(start_background=False)
    return TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})


def _write_record(runs_dir, name, **over):
    rec = run_history.build_run_record(
        prompt=over.pop("prompt", "均线策略"), strategy_code=EMA_CODE, market="crypto",
        params={"symbol": "BTCUSDT", "route_symbols": ["BTCUSDT"], "contract_version": 1, "timeframe": "4h",
                "actual_start": "2023-01-01 00:00:00", "actual_end": "2023-06-01 00:00:00", "kline_count": 900,
                "initial_cash": 1000, "leverage": 1},
        metrics={"total_return_pct": 12.5, "max_drawdown_pct": -8.0, "trade_count": 7},
        chart_file=None, timestamp_utc=over.pop("timestamp_utc", "2026-12-01 10:00:00 UTC"),
        equity=[1000, 1010, 1125], extra=over.pop("extra", None), **over)
    path = runs_dir / f"run_{name}.json"
    path.write_text(json.dumps(run_history._json_safe(rec), ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 访问控制

def test_rejects_foreign_host(client):
    assert client.get("/api/runs", headers={"host": "evil.example"}).status_code == 403


def test_write_requires_custom_header(runs_dir):
    c = TestClient(create_app(start_background=False), headers={"host": "127.0.0.1"})
    assert c.post("/api/data/update").status_code == 403
    assert c.get("/api/runs").status_code == 200


def test_run_id_cannot_traverse(client):
    assert client.get("/api/runs/..%2F..%2Fsecret").status_code == 404
    assert client.get("/api/runs/x").status_code == 404


# ---------------------------------------------------------------- 留档 → 列表 / 会话

def test_threads_group_by_thread_id_then_prompt(client, runs_dir):
    _write_record(runs_dir, "2026-12-01_10-00-00_UTC_aaaaaaaa", prompt="旧描述")
    _write_record(runs_dir, "2026-12-01_10-00-01_UTC_bbbbbbbb", prompt="旧描述", timestamp_utc="2026-12-01 10:00:01 UTC")
    _write_record(runs_dir, "2026-12-01_10-00-02_UTC_cccccccc", prompt="新描述",
                  extra={"thread_id": "tabcdef123", "thread_title": "均线金叉", "turn_text": "做个金叉"},
                  timestamp_utc="2026-12-01 10:00:02 UTC")
    threads = client.get("/api/threads").json()["threads"]
    assert [t["title"] for t in threads] == ["均线金叉", "旧描述"]
    old = threads[1]
    assert [r["version"] for r in old["runs"]] == [1, 2]
    detail = client.get(f"/api/threads/{threads[0]['id']}").json()
    assert detail["runs"][0]["turn_text"] == "做个金叉"
    assert detail["runs"][0]["prompt"] == "新描述"


def test_pending_robustness_without_live_job_is_reported_as_interrupted(client, runs_dir):
    _write_record(runs_dir, "2026-12-01_10-00-00_UTC_dddddddd", extra={"robustness_pending": True})
    run = client.get("/api/runs/2026-12-01_10-00-00_UTC_dddddddd").json()
    assert run["robustness_pending"] is False
    assert run["robustness"]["available"] is False
    records.INFLIGHT["2026-12-01_10-00-00_UTC_dddddddd"] = {"done": 3, "total": 10}
    records._SUMMARY_CACHE.clear()
    assert client.get("/api/runs/2026-12-01_10-00-00_UTC_dddddddd").json()["robustness_pending"] is True


def test_summary_cache_sees_same_second_rewrite(runs_dir):
    path = _write_record(runs_dir, "2026-12-01_10-00-00_UTC_eeeeeeee", extra={"robustness_pending": True})
    records.INFLIGHT["2026-12-01_10-00-00_UTC_eeeeeeee"] = {"done": 0, "total": None}
    assert records.list_summaries()[0]["robustness_pending"] is True
    rec = run_history.load_run_record(str(path))
    rec["robustness_pending"] = False
    rec["robustness"] = "稳健性分析不可用：测试"
    st = os.stat(path)
    run_history.save_run_record(rec, file_path=str(path))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))   # 模拟秒级 mtime：时间不变、只有大小变
    assert records.list_summaries()[0]["robustness_pending"] is False


# ---------------------------------------------------------------- run_history 扩展

def test_build_run_record_extra_is_whitelisted_and_downsampled():
    series = [[i, float(i)] for i in range(10_000)]
    rec = run_history.build_run_record(
        prompt="p", strategy_code="c", market="crypto", params={}, metrics={}, chart_file=None,
        timestamp_utc="t", extra={"thread_id": "t1", "equity_series": series, "evil": 1, "review": None})
    assert rec["thread_id"] == "t1"
    assert "evil" not in rec and "review" not in rec
    assert len(rec["equity_series"]) == run_history._MAX_STORED_EQUITY_SERIES
    assert rec["equity_series"][-1] == [9999, 9999.0]
    assert rec["record_version"] == "run_v3"


def test_save_run_record_rewrites_in_place(tmp_path):
    path = run_history.save_run_record({"a": 1}, output_dir=str(tmp_path))
    again = run_history.save_run_record({"a": 2}, file_path=path)
    assert again == path
    assert run_history.load_run_record(path) == {"a": 2}
    assert not [p for p in os.listdir(tmp_path) if p.endswith(".tmp")]


# ---------------------------------------------------------------- 稳健性视图

def test_robustness_text_roundtrip():
    report = {
        "available": True,
        "meta": {"display_symbol": "BTCUSDT", "timeframe": "4h", "actual_start": "a", "actual_end": "b", "kline_count": 100},
        "in_out": {"split_ratio": 0.7, "boundary_time": "2023-03-01 00:00:00",
                   "degradation": {"available": True, "overfit_flags": ["OOS 夏普不足 IS 的 50%（过拟合嫌疑）"],
                                   "metrics": {"annual_return_pct": {"in": 40.0, "out": 10.0, "out_over_in": 0.25},
                                               "sharpe_ratio": {"in": 2.0, "out": 0.5, "out_over_in": 0.25}}}},
        "walk_forward": {"optimized": False, "windows": [
            {"index": 0, "train": {"start": "a", "end": "b"}, "test": {"start": "c", "end": "d", "empty": False,
                                                                     "metrics": {"total_return_pct": 3.0, "sharpe_ratio": 1.1, "max_drawdown_pct": -2.0, "trade_count": 4}}}],
            "aggregate": {"total_windows": 1, "valid_windows": 1, "positive_window_ratio": 1.0, "mean_out_return": 3.0}},
        "param_scan": {"metric": "sharpe_ratio", "x_param": "fast", "x_values": [5, 10], "y_param": None, "y_values": None,
                       "matrix": [[0.5, 1.5]], "cells": [{"params": {"fast": 5}, "metrics": {"sharpe_ratio": 0.5}},
                                                         {"params": {"fast": 10}, "metrics": {"sharpe_ratio": 1.5}}]},
    }
    view = robustness_view.from_report(report)
    assert view["red_flags"] == ["OOS 夏普不足 IS 的 50%（过拟合嫌疑）"]
    assert view["wfo_windows"][0]["ret"] == 3.0
    assert view["heatmap"]["best"] == {"fast": 10} and view["heatmap"]["value"] == 1.5

    parsed = robustness_view.from_text(robustness_view.to_text(report))
    ann = next(r for r in parsed["is_oos"] if r["name"] == "年化收益")
    assert (ann["is"], ann["oos"], ann["ratio"]) == (40.0, 10.0, 0.25)
    assert parsed["red_flags"] == view["red_flags"]
    assert parsed["heatmap"]["best"] == {"fast": 10}


def test_robustness_failure_text_is_unavailable():
    assert robustness_view.from_text("稳健性分析失败：boom")["available"] is False


def test_summary_hides_oos_ratio_when_in_sample_not_positive():
    # 两段都亏时外/内比值是正数（−26.6 / −18.7 = 1.42），会被读成「没有衰减」；
    # 摘要只在样本内为正时给比值，判读一律用原值
    row = {"name": "年化收益", "key": "annual_return_pct", "is": -18.7, "oos": -26.6, "ratio": 1.4225}
    rec = {"params": {"symbol": "BTCUSDT"}, "metrics": {},
           "robustness_report": {"available": True, "red_flags": [], "is_oos": [row]}}
    s = records.summarize(rec, "run_x")
    assert s["oos_annual_ratio"] is None
    assert (s["oos_annual_is"], s["oos_annual_oos"]) == (-18.7, -26.6)

    row.update({"is": 20.0, "oos": 10.0, "ratio": 0.5})
    s = records.summarize(rec, "run_x")
    assert s["oos_annual_ratio"] == 0.5
    assert (s["oos_annual_is"], s["oos_annual_oos"]) == (20.0, 10.0)


# ---------------------------------------------------------------- 后台任务（真实引擎 + 合成数据）

def test_rerun_job_pipeline_end_to_end(client, runs_dir, monkeypatch):
    df = build_synthetic_kline(periods=1200)

    def fake_load(code, symbol, timeframe, start, end, **_):
        return {"route_version": 1, "route_symbols": ["BTCUSDT"], "strategy_code": code, "timeframe": timeframe,
                "data": None, "df": df, "display_symbol": "BTCUSDT", "price_market": "spot"}

    monkeypatch.setattr(jobs_mod, "load_for_backtest", fake_load)
    monkeypatch.setattr(jobs_mod, "save_strategy_code_audit", lambda code: None)
    monkeypatch.setattr("module.analysis.robustness.load_for_backtest", fake_load)

    r = client.post("/api/jobs", json={
        "kind": "rerun", "code": EMA_CODE, "description": "EMA 金叉", "thread_id": "tjobtest01",
        "thread_title": "测试", "turn_text": "直接回测", "cfg": {"start": "2023-01-01", "leverage": 1}})
    assert r.status_code == 200, r.text
    job_id = r.json()["id"]
    deadline = time.time() + 120
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    assert job["status"] == "done", job
    assert [s["status"] for s in job["steps"]] == ["done", "done", "done"]

    run = client.get(f"/api/runs/{job['run_id']}").json()
    assert run["thread"] == "tjobtest01" and run["turn_text"] == "直接回测"
    assert run["robustness_pending"] is False and run["robustness"]["available"] is True
    assert run["review"]["behavior"]["ok"] is True
    assert len(run["equity_series"]) > 100
    assert run["bh_return_pct"] is not None
    assert not [p for p in os.listdir(runs_dir) if p.endswith(".tmp")]


def test_job_rejects_bad_config(client):
    r = client.post("/api/jobs", json={"kind": "rerun", "code": EMA_CODE, "cfg": {"start": "2016-05-01"}})
    assert r.status_code == 400 and "2017-01-01" in r.json()["detail"]
    r = client.post("/api/jobs", json={"kind": "rerun", "code": EMA_CODE, "cfg": {"leverage": 1.5}})
    assert r.status_code == 400
    r = client.post("/api/jobs", json={"kind": "full", "description": " ", "cfg": {}})
    assert r.status_code == 400


# ---------------------------------------------------------------- 多语言 / 任务恢复 / 停止稳健性

def test_errors_follow_request_language(client):
    r = client.post("/api/jobs", json={"kind": "rerun", "code": EMA_CODE, "cfg": {"start": "2016-05-01"}},
                    headers={"x-qtbs-lang": "en"})
    assert r.status_code == 400 and r.json()["detail"] == "Start date can't be before 2017-01-01"
    r = client.get("/api/runs/2026-01-01_00-00-00_UTC_ffffffff", headers={"x-qtbs-lang": "ja"})
    assert r.status_code == 404 and "見つかりません" in r.json()["detail"]
    r = client.post("/api/interpret", json={"message": "  "}, headers={"x-qtbs-lang": "ar"})
    assert r.status_code == 400 and r.json()["detail"] == "اكتب شيئًا أولًا"


def test_every_server_message_has_all_languages():
    from server.i18n import LANGS, MESSAGES
    for key, table in MESSAGES.items():
        assert set(table) == set(LANGS), key


def test_active_jobs_and_stop_robustness(client, runs_dir, monkeypatch):
    df = build_synthetic_kline(periods=1200)

    def fake_load(code, symbol, timeframe, start, end, **_):
        return {"route_version": 1, "route_symbols": ["BTCUSDT"], "strategy_code": code, "timeframe": timeframe,
                "data": None, "df": df, "display_symbol": "BTCUSDT", "price_market": "spot"}

    monkeypatch.setattr(jobs_mod, "load_for_backtest", fake_load)
    monkeypatch.setattr(jobs_mod, "save_strategy_code_audit", lambda code: None)
    # 让稳健性一直「在算」，直到被要求停止
    import module.analysis.robustness as rb

    def slow_analysis(*a, should_stop=None, progress=None, **k):
        for i in range(400):
            if should_stop():
                raise rb.RobustnessCancelled()
            progress(i, 400)
            time.sleep(0.02)
        raise AssertionError("没有被停下")

    monkeypatch.setattr(jobs_mod, "run_full_analysis", slow_analysis)
    r = client.post("/api/jobs", json={"kind": "rerun", "code": EMA_CODE, "thread_id": "tstop0001", "turn_text": "hi", "cfg": {}})
    job_id = r.json()["id"]
    deadline = time.time() + 30
    run_id = None
    while time.time() < deadline and not run_id:
        run_id = client.get(f"/api/jobs/{job_id}").json()["run_id"]
        time.sleep(0.05)
    assert run_id
    active = client.get("/api/jobs").json()["jobs"]
    assert any(j["id"] == job_id and j["thread_id"] == "tstop0001" and j["turn_text"] == "hi" for j in active)
    time.sleep(0.2)
    assert client.get(f"/api/runs/{run_id}").json()["robustness_progress"]["total"] == 400
    assert client.post(f"/api/runs/{run_id}/robustness/stop").json()["stopped"] is True
    while time.time() < deadline and client.get(f"/api/jobs/{job_id}").json()["status"] != "done":
        time.sleep(0.05)
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["robustness_pending"] is False
    assert run["robustness"]["available"] is False and run["robustness"]["reason_key"] == "stopped"
    assert client.get("/api/jobs").json()["jobs"] == []


# ---------------------------------------------------------------- 策略库 / 文件引用

def test_import_report_outside_library_and_relink(client, tmp_path):
    from pathlib import Path

    external = tmp_path / "外部引擎"
    external.mkdir()
    equity = external / "curve.csv"
    equity.write_text("timestamp,equity\n1704067200000,100\n1704153600000,107\n", encoding="utf-8")
    report = external / "结果.json"
    report.write_text(json.dumps({
        "record_version": "qtbs-report-v1", "title": "外部回测", "params": {"initial_cash": 100},
        "metrics": {"total_return_pct": 7}, "artifacts": {"equity": "curve.csv", "secret": "../outside.txt"},
    }), encoding="utf-8")
    (tmp_path / "outside.txt").write_text("not a report artifact", encoding="utf-8")

    body = {"kind": "file", "path": str(report)}
    source_id = client.post("/api/library/sources", json=body).json()["id"]
    assert client.post("/api/library/sources", json=body).json()["id"] == source_id
    source = f"/api/library/sources/{source_id}"
    assert client.get(source).json()["reports"][0]["id"] == "file"
    route = source + "/reports/file"
    result = client.get(route).json()
    assert result["title"] == "外部回测"
    assert result["equity_series"] == [[1704067200, 100], [1704153600, 107]]
    assert client.get(route + "/files/equity").content == equity.read_bytes()
    assert client.get(route + "/files/secret").status_code == 404

    manifest = json.loads(report.read_text(encoding="utf-8"))
    manifest["metrics"]["final_equity"] = 175
    manifest["audit"] = {"version": 2, "status": "passed"}
    report.write_text(json.dumps(manifest), encoding="utf-8")
    conflict = client.get(route).json()
    assert not conflict["equity_series"] and conflict["import_issues"]
    assert conflict["audit"] is None
    assert client.get(route + "/files/equity").content == equity.read_bytes()

    moved = external / "移动后的结果.json"
    report.rename(moved)
    assert client.get("/api/library/sources").json()["sources"][0]["missing"] is True
    assert client.put(source, json={"path": str(moved)}).json()["id"] == source_id
    assert Path(client.get(route).json()["source_path"]) == moved
    manifest["report_type"] = "evidence"
    moved.write_text(json.dumps(manifest), encoding="utf-8")
    evidence = client.get(route).json()
    assert evidence["kind"] == "evidence" and evidence.get("total_return_pct") is None
    assert not evidence["equity_series"]
    assert client.delete(source).json()["removed"]
    assert moved.is_file() and equity.is_file()


def test_research_folder_preserves_ledger_and_evidence(client, tmp_path):
    research = tmp_path / "第一次研究"
    a04 = research / "alphas" / "A04_对冲"
    evidence = research / "alphas" / "A63_赎回" / "M03_父块"
    a04.mkdir(parents=True)
    evidence.mkdir(parents=True)
    (research / "registry.json").write_text("{}", encoding="utf-8")
    (a04 / "results.json").write_text(json.dumps({
        "id": "A04", "name": "对冲", "cycle": {"net_return": .12, "final_equity": 112000, "funding_paid": -267},
    }, ensure_ascii=False), encoding="utf-8")
    (a04 / "cycle_equity.csv").write_text("timestamp,equity\n1609459200000,100000\n1609462800000,112000\n", encoding="utf-8")
    (a04 / "cycle_transactions.csv").write_text("time,notional\n2021-01-01T00:00:00Z,50000\n", encoding="utf-8")
    (evidence / "研究记录.md").write_text("# 父块篮子\n历史收益未知。", encoding="utf-8")
    source_id = client.post("/api/library/sources", json={"kind": "folder", "path": str(research)}).json()["id"]
    source = f"/api/library/sources/{source_id}"
    entries = client.get(source).json()["reports"]
    cycle = next(item for item in entries if item["kind"] == "study")
    proof = next(item for item in entries if item["kind"] == "evidence")
    result = client.get(source + "/reports/" + cycle["id"]).json()
    assert result["params"]["initial_cash"] == 100000
    assert result["research_metrics"]["funding_paid"] == -267
    assert {file["key"] for file in result["artifacts"]} == {"record", "equity", "ledger"}
    proof = client.get(source + "/reports/" + proof["id"]).json()
    assert "父块篮子" in proof["notes"] and proof["metrics"] == {}


def test_managed_backtest_saves_to_chosen_folder_and_lists_history(client, runs_dir, tmp_path, monkeypatch):
    import gzip
    from pathlib import Path

    df = build_synthetic_kline(periods=1200)

    def fake_load(code, symbol, timeframe, start, end, **_):
        return {"route_version": 1, "route_symbols": ["BTCUSDT"], "strategy_code": code, "timeframe": timeframe,
                "data": None, "df": df, "display_symbol": "BTCUSDT", "price_market": "spot"}

    monkeypatch.setattr(jobs_mod, "load_for_backtest", fake_load)
    monkeypatch.setattr(jobs_mod, "save_strategy_code_audit", lambda code: None)
    monkeypatch.setattr("module.analysis.robustness.load_for_backtest", fake_load)
    legacy_id = "2026-12-01_10-00-00_UTC_aaaaaaaa"
    original = _write_record(runs_dir, legacy_id)
    original_bytes = original.read_bytes()
    parent = tmp_path / "独立策略目录"
    parent.mkdir()
    create = client.post("/api/library/strategies", json={"title": "文件夹测试", "parent": str(parent)})
    assert create.status_code == 201, create.text
    strategy = create.json()
    folder = Path(strategy["folder"])
    assert folder.parent == parent and folder.is_dir()
    assert client.get("/api/threads/" + strategy["id"]).json()["runs"] == []
    result = client.post("/api/jobs", json={
        "kind": "rerun", "code": EMA_CODE, "thread_id": strategy["id"], "thread_title": strategy["title"],
        "cfg": {"start": "2023-01-01", "leverage": 1},
    })
    assert result.status_code == 200, result.text
    job_id = result.json()["id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"done", "error"}:
            break
        time.sleep(.08)
    assert job["status"] == "done", job
    run_id = job["run_id"]
    result_url = f"/api/runs/{run_id}"
    detail = client.get(result_url).json()
    assert Path(detail["source_path"]).parent == folder
    assert detail["thread"] == strategy["id"]
    assert set(r["id"] for r in client.get("/api/runs").json()["runs"]) == {legacy_id, run_id}
    assert {entry["key"] for entry in detail["artifacts"]} == {"record", "equity", "trades"}
    points = json.loads(gzip.decompress(client.get(result_url + "/files/equity").content))
    assert len(points) == 1200 and len(points) > len(detail["equity"])
    assert original.read_bytes() == original_bytes

# ---------------------------------------------------------------- 成本合计


def test_cost_totals_sum_full_trades_file_when_record_is_capped(client, runs_dir):
    n = run_history._MAX_STORED_TRADES + 20
    trades = [{"entry_price": 101.0, "entry_raw_price": 100.0, "exit_price": 110.0, "exit_raw_price": 110.0,
               "entry_notional": 1010.0, "open_fee": 0.5, "close_fee": 0.25} for _ in range(n)]
    rec = run_history.build_run_record(
        prompt="成本合计", strategy_code=EMA_CODE, market="crypto",
        params={"symbol": "BTCUSDT", "route_symbols": ["BTCUSDT"], "contract_version": 1, "timeframe": "4h",
                "actual_start": "2023-01-01 00:00:00", "actual_end": "2023-06-01 00:00:00",
                "initial_cash": 1000, "leverage": 1, "fee_rate_percent": 0.05, "slippage_percent": 1},
        metrics={"total_return_pct": 1.0, "trade_count": n}, chart_file=None,
        timestamp_utc="2026-12-01 10:00:00 UTC", trades=trades)
    path = run_history.save_managed_run(rec, str(runs_dir), equity=[1000, 1010], trades=trades)
    run_id = os.path.basename(path)[len("run_"):-len(".json")]
    costs = client.get(f"/api/runs/{run_id}").json()["cost_totals"]
    # 记录里只存了 500 笔，合计改从完整成交文件算；按原始价平仓（止损）的一边没有滑点
    assert costs["trades"] == n
    assert costs["fee"] == pytest.approx(0.75 * n)
    assert costs["slippage"] == pytest.approx(10 * 1.0 * n)

    os.remove(path[:-len(".json")] + "_trades.json.gz")
    costs = client.get(f"/api/runs/{run_id}").json()["cost_totals"]
    assert costs == {"capped": True, "kept": run_history._MAX_STORED_TRADES, "trades": n}


def test_cost_totals_skip_unknown_legs():
    assert records.cost_totals([]) is None
    costs = records.cost_totals([{"open_fee": 1.0, "close_fee": 2.0, "entry_price": 10.0}])
    assert costs == {"fee": 3.0, "slippage": None, "trades": 1}


def test_research_primary_alias_reads_curve_and_keeps_control_out(client, tmp_path):
    import gzip

    root = tmp_path / "research"
    alpha = root / "alphas" / "A39_库存加速"
    alpha.mkdir(parents=True)
    (root / "registry.json").write_text("{}", encoding="utf-8")
    (alpha / "results.json").write_text(json.dumps({"id":"A39","results":{"cycle":{
        "initial_equity":100,"final_equity":85,"net_return":-0.15,"observed_hourly_drawdown":.31,
        "max_drawdown_bound":.33,
    }}}), encoding="utf-8")
    for name, end in (("M01_cycle_primary_equity.csv.gz",85),("M01_cycle_price_control_equity.csv.gz",130)):
        with gzip.open(alpha / name, "wt", encoding="utf-8") as stream:
            stream.write(f"timestamp,equity\n1609459200000,100\n1609462800000,{end}\n")
    (alpha / "研究记录.md").write_text(
        "## 结果\n\n| 期间 | 净收益 |\n| --- | --- |\n| 牛熊 | **-15%** |\n\n"
        "<script>example</script>\n\n![证明](https://example.com/image.png)\n"
        "[原文](https://example.com/report)\n", encoding="utf-8")
    added = client.post("/api/library/sources", json={"kind":"folder","path":str(root)}).json()
    source_path = f"/api/library/sources/{added['id']}"
    index = client.get(source_path).json()
    item = next(report for report in index["reports"] if report["kind"] == "study")
    path = source_path + "/reports/" + item["id"]
    report = client.get(path).json()
    assert report["equity_series"][-1][1] == 85.0
    assert report["metrics"]["max_drawdown_pct"] == -31.0
    assert report["research_metrics"]["max_drawdown_bound"] == .33
    assert "<table>" in report["notes_html"] and "<strong>-15%</strong>" in report["notes_html"]
    assert "<script>" not in report["notes_html"] and "<img" not in report["notes_html"]
    assert 'rel="noopener noreferrer"' in report["notes_html"]
    with gzip.open(alpha / "M01_cycle_primary_equity.csv.gz", "wt", encoding="utf-8") as stream:
        stream.write("timestamp,equity\n1609459200000,100\n1609462800000,86\n")
    mismatched = client.get(path).json()
    assert not mismatched["equity_series"] and "期末权益" in mismatched["import_issues"][0]


def test_cash_only_study_treats_verified_zero_as_result(client, tmp_path):
    import gzip

    root = tmp_path / "research"
    alpha = root / "alphas" / "A37_公告冲击"
    alpha.mkdir(parents=True)
    (root / "registry.json").write_text("{}", encoding="utf-8")
    cash = {"initial_equity":100000,"final_equity":100000,"net_return":0,"trades":0,"observed_hourly_drawdown":0}
    (alpha / "results.json").write_text(json.dumps({
        "id":"A37","financial_backtest":False,"financial_result_kind":"exact_cash_account_no_entries",
        "full":cash,"M02":{"results":{"cycle":cash,"full":cash}},
    }), encoding="utf-8")
    for phase in ("cycle","full"):
        with gzip.open(alpha / f"M02_M01_{phase}_cash_equity.csv.gz", "wt", encoding="utf-8") as stream:
            stream.write("timestamp,equity\n1609459200000,100000\n1609462800000,100000\n")
    source = client.post("/api/library/sources",json={"kind":"folder","path":str(root)}).json()
    source_path = f"/api/library/sources/{source['id']}"
    entries = client.get(source_path).json()["reports"]
    assert len(entries)==2
    for entry in entries:
        result = client.get(source_path + "/reports/" + entry["id"]).json()
        assert result["metrics"]["total_return_pct"] == 0 and result["metrics"]["trade_count"] == 0
        assert len(result["equity_series"]) == 2


def test_project_report_index_reuses_legacy_id_and_only_reads_project_relative_files(client, tmp_path):
    root = tmp_path / "project"
    alpha = root / "alphas" / "A39_库存"
    out = root / "qtbs_reports"
    alpha.mkdir(parents=True)
    out.mkdir()
    (root / "registry.json").write_text("{}", encoding="utf-8")
    legacy = alpha / "results.json"
    legacy.write_text('{"id":"A39","cycle":{"net_return":0.2,"final_equity":120}}', encoding="utf-8")
    ledger = alpha / "cycle_equity.csv"
    ledger.write_text("timestamp,equity\n1704067200000,100\n1704070800000,120\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("not a project artifact", encoding="utf-8")
    source_id = client.post("/api/library/sources", json={"kind":"folder","path":str(root)}).json()["id"]
    base = f"/api/library/sources/{source_id}"
    old_id = client.get(base).json()["reports"][0]["id"]
    (out / "cycle.json").write_text(json.dumps({
        "record_version":"qtbs-report-v1","report_type":"backtest","title":"A39 标准版",
        "metrics":{"total_return_pct":20,"final_equity":120},"research":{"result_kind":"historical_model"},
        "research_metrics":{"max_drawdown_bound":.2},
        "project_artifacts":{"equity":"alphas/A39_库存/cycle_equity.csv","escape":"../outside.txt"},
    }, ensure_ascii=False), encoding="utf-8")
    (out / "proof.json").write_text(json.dumps({
        "record_version":"qtbs-report-v1","report_type":"evidence","title":"证据",
    },ensure_ascii=False),encoding="utf-8")
    (root / "qtbs-report-index.json").write_text(json.dumps({"version":"qtbs-project-v1","reports":[
        {"id":old_id,"path":"qtbs_reports/cycle.json"},{"id":"A39-notes","path":"qtbs_reports/proof.json"},
    ]}),encoding="utf-8")
    listed = client.get(base).json()["reports"]
    assert [(item["id"], item["kind"]) for item in listed] == [(old_id,"report"),("A39-notes","evidence")]
    report_path = base + "/reports/" + old_id
    report = client.get(report_path).json()
    assert report["equity_series"][-1][1] == 120 and report["research_metrics"]["max_drawdown_bound"] == .2
    assert client.get(report_path + "/files/equity").content == ledger.read_bytes()
    assert client.get(report_path + "/files/escape").status_code == 404
    assert len(client.get("/api/library/reports").json()["runs"]) == 1


def test_on_demand_startup_and_explicit_auto_update(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("server.app._enqueue_update", lambda: calls.append("queued"))
    monkeypatch.setattr("server.app.fetch_queue.is_running", lambda: False)
    monkeypatch.setattr(records, "compute_missing_benchmarks", lambda: None)
    options = {"library_path": tmp_path / "library.json", "data_root": tmp_path / "catalog"}
    headers = {"host": "127.0.0.1", "x-qtbs": "1"}
    with TestClient(create_app(**options), headers=headers) as app:
        assert app.get("/api/config").json()["auto_update_on_start"] is False
        assert calls == []
    with TestClient(create_app(start_background=True, **options), headers=headers) as app:
        assert app.get("/api/config").json()["auto_update_on_start"] is True
        assert calls == ["queued"]


def test_publish_raw_research_reports_and_lock_each_phase(client, tmp_path):
    alpha = tmp_path / "A98_example"
    alpha.mkdir()
    source = alpha / "results.json"
    original = json.dumps({"id": "A98", "name": "Replay", "conditional": True, "qualified": False,
                           "rejection_reasons": ["conditional return gate failed"], "results": {
        "cycle": {"net_return": .04, "initial_equity": 1000, "final_equity": 1040,
                  "unknown_held_days": 1, "unfilled_targets_missing_data": 3, "return_gate_pass": False},
        "full": {"net_return": .07, "initial_equity": 1000, "final_equity": 1070,
                 "unknown_held_days": 1, "unfilled_targets_missing_data": 5},
    }}).encode()
    source.write_bytes(original)
    cycle = alpha / "cycle_equity.csv"
    cycle.write_text("timestamp,equity,held_unknown\n1704067200,1000,False\n1704153600,1040,True\n", encoding="utf-8")
    full = alpha / "full_equity.csv"
    full.write_text("timestamp,equity\n1704067200,1000\n1704240000,1070\n", encoding="utf-8")

    response = client.post("/api/agent/reports", json={"path": str(source)})
    assert response.status_code == 201, response.text
    published = response.json()
    assert published["report_id"] == "full" and len(published["reports"]) == 2
    assert client.post("/api/agent/reports", json={"path": str(source)}).json()["source_id"] == published["source_id"]
    phase_routes = {item["report_id"]: item["report_api_url"] for item in published["reports"]}
    detail = client.get(phase_routes["cycle"]).json()
    assert detail["research"]["result_kind"] == "conditional_replay"
    assert detail["research"]["qualified"] is False
    assert detail["research"]["rejection_reasons"] == ["conditional return gate failed"]
    assert detail["research_metrics"]["unfilled_targets_missing_data"] == 3
    assert detail["research_coverage"]["held_unknown_times"] == [1704153600]
    assert detail["total_return_pct"] == 4 and detail["equity_series"][-1][1] == 1040
    assert detail["external_validation"]["status"] == "consistent"
    assert source.read_bytes() == original

    cycle.write_text("timestamp,equity\n1704067200,1000\n1704153600,2000\n", encoding="utf-8")
    changed = client.get(phase_routes["cycle"]).json()
    assert changed["external_validation"]["status"] == "failed" and not changed["metrics"] and not changed["equity_series"]
    other = client.get(phase_routes["full"]).json()
    assert other["total_return_pct"] == pytest.approx(7)
    assert other["research_metrics"]["unfilled_targets_missing_data"] == 5
    assert other["research_metrics"]["unknown_held_days"] == 1
    assert "research_coverage" not in other


def test_publish_unknown_study_json_as_evidence_without_guessing_returns(client, tmp_path):
    path = tmp_path / "diagnostic.json"
    path.write_text(json.dumps({"name": "Event count only", "status": "Coverage unclear", "return": 82,
                                "annualized": 1.2, "record_version": "research-tool-v3"}), encoding="utf-8")
    response = client.post("/api/agent/reports", json={"path": str(path)})
    assert response.status_code == 201, response.text
    result = client.get(response.json()["report_api_url"]).json()
    assert result["kind"] == "evidence" and result["summary_text"] == "Coverage unclear"
    assert result["total_return_pct"] is None and not result["equity_series"]
    assert '"return": 82' in result["json_preview"]
    assert client.get(result["artifacts"][0]["url"]).content == path.read_bytes()


def test_publish_unversioned_structured_results_and_fill_only_account(client, tmp_path):
    path = tmp_path / "result.json"
    fills = tmp_path / "fills.json"
    fills.write_text(json.dumps([{"symbol": "BTCUSDT", "time": 1704067200, "side": "buy",
                                   "price": 100., "raw_price": 100., "qty": 1, "fee": .1}]), encoding="utf-8")
    payload = {"title": "External", "params": {"symbol": "BTCUSDT", "initial_cash": 100},
               "metrics": {"final_equity": 103, "total_return_pct": 3, "fill_count": 1},
               "equity_series": [[1704067200, 100], [1704067260, 103]], "artifacts": {"fills": "fills.json"}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    response = client.post("/api/agent/reports", json={"path": str(path)})
    assert response.status_code == 201, response.text
    result = client.get(response.json()["report_api_url"]).json()
    assert result["fills"][0]["qty"] == 1 and result["total_return_pct"] == 3
    assert not result["trades"] and result["cost_totals"]["basis"] == "fills"
    assert "record_version" not in json.loads(path.read_text(encoding="utf-8"))

    other = tmp_path / "contradiction.json"
    payload["metrics"]["final_equity"] = 200
    other.write_text(json.dumps(payload), encoding="utf-8")
    assert client.post("/api/agent/reports", json={"path": str(other)}).status_code == 400

def test_archived_research_only_enriches_from_matching_original_window(tmp_path):
    from server.record_import import ReportFile, report_detail

    original = tmp_path / "original.json"
    original.write_text(json.dumps({"id": "A98", "qualified": False, "rejection_reasons": ["insufficient"],
                                    "results": {
        "cycle": {"net_return": .04, "final_equity": 1040, "unfilled_targets_missing_data": 3},
        "full": {"net_return": .07, "final_equity": 1070, "unfilled_targets_missing_data": 5},
    }}), encoding="utf-8")
    equity = tmp_path / "equity.csv"
    equity.write_text("timestamp,equity,held_unknown\n1704067200,1000,True\n1704153600,1040,False\n",
                      encoding="utf-8")
    archive = tmp_path / "archive.json"
    manifest = {"record_version": "qtbs-report-v1", "title": "Phase",
                "params": {"initial_cash": 1000},
                "metrics": {"total_return_pct": 4, "final_equity": 1040},
                "research": {"mechanism_id": "A98", "phase": "cycle", "result_kind": "conditional_replay"},
                "research_metrics": {"unknown_held_days": 1},
                "project_artifacts": {"equity": equity.name, "original_result": original.name}}
    archive.write_text(json.dumps(manifest), encoding="utf-8")
    entry = ReportFile(archive, "Phase", "report", project_root=tmp_path)
    detail = report_detail(entry, "cycle")
    assert detail["research"]["qualified"] is False
    assert detail["research_metrics"]["unfilled_targets_missing_data"] == 3
    assert detail["research_coverage"]["held_unknown_times"] == [1704067200]

    manifest["research"]["phase"] = "full"
    manifest["research_metrics"]["unknown_held_days"] = 2
    archive.write_text(json.dumps(manifest), encoding="utf-8")
    detail = report_detail(entry, "cycle")
    assert "unfilled_targets_missing_data" not in detail["research_metrics"]
    assert "research_coverage" not in detail
    assert any("计数不一致" in item for item in detail["import_issues"])
