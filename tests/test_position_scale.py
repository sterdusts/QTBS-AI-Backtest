"""
开仓仓位系数 position_scale（契约 v2.4，STRATEGY_CONTRACT §5.2）金样例。

- 第 i 行的系数只在第 i+1 根开盘开仓那一刻生效：保证金 = 权益 × position_size × 系数
- 持仓期间该列怎么变都不影响已开仓位（数量固定，v1 不做部分加减仓）
- NaN = 1；不返回该列时逐根 bit-level 与旧行为一致
- 洁净室参考引擎、二次审核重跑、截断探针都认这一列
"""

import numpy as np
import pandas as pd
import pytest

from module.AI.deepseek_code_generator import build_strategy_code_prompt
from module.modules.code_backtest_core import CodeBacktestCore
from module.Strategy.behavior_check import lookahead_probe
from tests.helpers import make_df
from validation.clean_room_engine import run_single_reference

NAN = float("nan")


def strategy(targets, scales=None, stops=None):
    def fn(df):
        df = df.copy()
        df["target_position"] = list(targets)
        if scales is not None:
            df["position_scale"] = list(scales)
        if stops is not None:
            df["stop_loss_price"] = list(stops)
        return df
    return fn


def run(df, targets, scales=None, stops=None, **kw):
    params = dict(initial_cash=1000.0, fee_rate=0.0, slippage=0.0, leverage=1, position_size=1.0)
    params.update(kw)
    return CodeBacktestCore(strategy_func=strategy(targets, scales, stops), **params).run(df)


def test_scale_sizes_entry_and_is_ignored_while_holding():
    df = make_df([100, 100, 100, 110, 110])
    # 第 1 行定 0.5 → 第 2 根开盘开仓；第 2 行改成 0.25 不影响已开仓位
    res = run(df, [0, 1, 1, 0, 0], scales=[NAN, 0.5, 0.25, NAN, NAN], fee_rate=0.001)
    t = res["trades"][0]
    # 手算：保证金 1000 × 0.5 = 500，数量 5；开仓费 0.5；平仓费 5 × 110 × 0.001 = 0.55
    assert t["entry_margin"] == pytest.approx(500.0)
    assert t["entry_notional"] == pytest.approx(500.0)
    assert t["open_fee"] == pytest.approx(0.5)
    assert t["close_fee"] == pytest.approx(0.55)
    assert res["metrics"]["final_equity"] == pytest.approx(1000 - 0.5 + 5 * 10 - 0.55)


def test_flip_uses_the_new_rows_scale_with_leverage_and_position_size():
    df = make_df([100, 100, 100, 90, 90, 90])
    # 多 → 第 2 行翻空（系数 0.5）→ 第 3 根开盘平多开空
    res = run(df, [1, 1, -1, -1, 0, 0], scales=[1.0, 1.0, 0.5, 0.5, NAN, NAN], leverage=2, position_size=0.8)
    long_t, short_t = res["trades"]
    assert long_t["side"] == "long" and long_t["entry_notional"] == pytest.approx(1000 * 0.8 * 1.0 * 2)
    # 平多：1600 名义、100 → 90，亏 160 → 权益 840；空单名义 = 840 × 0.8 × 0.5 × 2 = 672
    assert short_t["side"] == "short"
    assert short_t["entry_margin"] == pytest.approx(840.0 * 0.8 * 0.5)
    assert short_t["entry_notional"] == pytest.approx(672.0)


def test_nan_and_missing_column_are_bit_identical_to_full_size():
    df = make_df([100, 102, 101, 97, 99, 104, 103, 100])
    targets = [0, 1, 1, -1, -1, 1, 0, 0]
    base = run(df, targets, fee_rate=0.0005, slippage=0.0003, leverage=3)
    for scales in ([NAN] * 8, [1.0] * 8):
        other = run(df, targets, scales=scales, fee_rate=0.0005, slippage=0.0003, leverage=3)
        assert [e["equity"] for e in other["equity_curve"]] == [e["equity"] for e in base["equity_curve"]]
        assert [t["pnl"] for t in other["trades"]] == [t["pnl"] for t in base["trades"]]


@pytest.mark.parametrize("bad", [0.0, -0.2, 1.5, float("inf")])
def test_out_of_range_scale_is_rejected(bad):
    df = make_df([100, 100, 100, 100])
    with pytest.raises(ValueError, match="position_scale"):
        run(df, [0, 1, 1, 0], scales=[NAN, bad, NAN, NAN])


def test_reentry_after_stop_uses_that_rows_scale():
    # 第 2 根盘中跌破 95 止损；第 2 行目标仍是多、系数 0.4 → 第 3 根开盘以 0.4 重入
    df = make_df([100, 100, 100, 100, 100], lows=[100, 100, 90, 100, 100])
    res = run(df, [1, 1, 1, 1, 0], scales=[1.0, 1.0, 0.4, 0.4, NAN], stops=[95, 95, 95, 95, NAN])
    first, second = res["trades"][:2]
    assert first["exit_reason"] == "stop_loss"
    assert first["entry_notional"] == pytest.approx(1000.0)
    # 止损在 95 成交：数量 10 × 亏 5 = −50 → 权益 950；重入名义 950 × 0.4
    assert second["entry_margin"] == pytest.approx(950.0 * 0.4)
    assert second["entry_notional"] == pytest.approx(950.0 * 0.4)


def test_clean_room_reference_matches_production_with_scales():
    rng = np.random.default_rng(7)
    closes = 100 * np.cumprod(1 + rng.normal(0, 0.03, 120))
    opens = np.concatenate(([100.0], closes[:-1]))
    df = make_df(opens, closes, highs=np.maximum(opens, closes) * 1.01, lows=np.minimum(opens, closes) * 0.99)
    targets = np.where(rng.random(120) < 0.15, rng.choice([-1, 0, 1], 120), np.nan)
    targets = pd.Series(targets).ffill().fillna(0).astype(int).tolist()
    scales = rng.uniform(0.2, 1.0, 120)
    scales[rng.random(120) < 0.2] = np.nan
    stops = [c * (0.96 if t == 1 else 1.04) if t else NAN for c, t in zip(closes, targets)]
    params = dict(initial_cash=1000.0, fee_rate=0.0005, slippage=0.0002, leverage=3, position_size=0.9)
    prod = run(df, targets, scales=list(scales), stops=stops, **params)
    ref = run_single_reference(df, targets, stop_prices=stops, position_scales=scales, **params)
    assert len(prod["trades"]) == len(ref["trades"]) > 5
    np.testing.assert_allclose([e["equity_close"] for e in prod["equity_curve"]], ref["equity_close"], rtol=1e-12)
    for a, b in zip(prod["trades"], ref["trades"]):
        assert (a["entry_time"], a["exit_time"], a["exit_reason"]) == (b["entry_time"], b["exit_time"], b["exit_reason"])
        assert a["pnl"] == pytest.approx(b["net_pnl"], rel=1e-12, abs=1e-9)


def test_lookahead_probe_checks_the_scale_column():
    df = make_df(list(100 + np.arange(80) % 7))

    def peeking(d):
        d = d.copy()
        d["target_position"] = 1
        d["position_scale"] = (d["close"].shift(-1) / 200).fillna(0.5)   # 用了下一根收盘
        return d

    probe = lookahead_probe(peeking, df, 1)
    assert not probe["ok"]
    assert {i["column"] for i in probe["issues"]} == {"position_scale"}


def test_generator_prompt_explains_position_scale():
    prompt = build_strategy_code_prompt(user_text="按波动率定仓位的趋势策略")
    assert "position_scale" in prompt
    assert "不能写一句「交给引擎 / 资金管理处理」就把它略过" in prompt
    # 止损后冷却：策略要自己按引擎同一时钟（第 i-1 行的止损价）识别止损，不然会「止损 → 重开 → 再止损」
    assert "第 i 根 low ≤ **第 i-1 行**写下的多单止损价" in prompt
