"""
稳健性分析提速：多进程并行必须与串行结果逐一相同；组合抽样可复现并如实标注；
进度回调计数准确；should_stop 能中途停下。合成数据、注入 prepared、funding_dir 指向空 tmp。
"""

import json

import pytest

from module.analysis import robustness
from tests.helpers import make_df

GRID_STRATEGY = (
    "import pandas as pd\nimport numpy as np\n\nCONTRACT_VERSION = 1\n"
    'PARAM_SPACE = {"fast": [2, 3, 4], "slow": [5, 6, 8]}\n\n'
    "def generate_signals(df, params=None):\n"
    "    p = params or {}\n"
    "    df = df.copy()\n"
    "    f = df['close'].rolling(p.get('fast', 3)).mean()\n"
    "    s = df['close'].rolling(p.get('slow', 6)).mean()\n"
    "    df['target_position'] = (f > s).astype(int)\n"
    "    return df\n"
)


def _prices(n=160):
    # 锯齿 + 趋势：不同参数会给出不同的交易
    return [100 + i * 0.4 + (6 if (i // 5) % 2 else -6) for i in range(n)]


def _prep(code=GRID_STRATEGY, n=160):
    return {"route_version": 1, "route_symbols": ["BTCUSDT"], "strategy_code": code,
            "timeframe": "4h", "data": None, "df": make_df(_prices(n)), "display_symbol": "BTCUSDT"}


def _full(tmp_path, **kw):
    return robustness.run_full_analysis(
        GRID_STRATEGY, "BTC", "4h", "s", "e", engine_params={"initial_cash": 1000.0},
        min_window_bars=10, prepared=_prep(), funding_dir=str(tmp_path), **kw)


def test_parallel_matches_serial_exactly(tmp_path):
    serial = _full(tmp_path)
    parallel = _full(tmp_path, workers=2)
    assert json.dumps(serial, sort_keys=True, allow_nan=False) == json.dumps(parallel, sort_keys=True, allow_nan=False)
    assert serial["walk_forward"]["param_sampled"] is False
    assert serial["walk_forward"]["param_candidates_total"] == 9


def test_combo_sampling_is_capped_deterministic_and_reported(tmp_path):
    a = _full(tmp_path, max_combos=4)
    b = _full(tmp_path, max_combos=4, workers=2)
    wfo = a["walk_forward"]
    assert wfo["param_sampled"] is True
    assert wfo["param_candidates_total"] == 9 and wfo["param_candidates_used"] == 4
    for w in wfo["windows"]:
        assert w["train"]["candidates_evaluated"] <= 4
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    # 抽到的组合必须来自原空间
    space = {(f, s) for f in [2, 3, 4] for s in [5, 6, 8]}
    for w in wfo["windows"]:
        p = w["train"]["chosen_params"]
        assert (p["fast"], p["slow"]) in space


def test_progress_counts_every_window(tmp_path):
    seen = []
    _full(tmp_path, progress=lambda done, total: seen.append((done, total)))
    assert seen, "没有回调进度"
    done, total = seen[-1]
    assert done == total
    assert [d for d, _ in seen] == list(range(1, total + 1))


def test_should_stop_cancels(tmp_path):
    calls = {"n": 0}

    def progress(done, total):
        calls["n"] = done

    with pytest.raises(robustness.RobustnessCancelled):
        _full(tmp_path, progress=progress, should_stop=lambda: calls["n"] >= 3)
    assert calls["n"] < 20


def test_suggest_workers_respects_memory_budget():
    prep = _prep()
    assert robustness.suggest_workers(prep) >= 1
    assert robustness.suggest_workers(prep, memory_budget_bytes=1) == 1
