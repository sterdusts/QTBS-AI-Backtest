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
