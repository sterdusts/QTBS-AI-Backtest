"""Run real-data differential checks against independent clean-room engines."""

from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from module.modules.code_backtest_core import CodeBacktestCore  # noqa: E402
from module.modules.portfolio_backtest_core import PortfolioBacktestCore  # noqa: E402
from validation.clean_room_engine import (  # noqa: E402
    run_portfolio_reference,
    run_single_reference,
)


DATA_DIR = os.path.join("cryptocurrency_data", "kline_data")
START = "2022-01-01"
END = "2024-01-01 23:59:59"


def load_complete_bars(symbol, rule):
    path = os.path.join(DATA_DIR, f"{symbol}_1MIN_data.csv")
    raw = pd.read_csv(
        path,
        usecols=["open_time", "open", "high", "low", "close", "volume"],
    )
    raw.index = pd.to_datetime(raw.pop("open_time"), unit="ms")
    raw = raw.loc[START:END]
    agg = {
        "open": "first", "high": "max", "low": "min",
        "close": "last", "volume": "sum",
    }
    bars = raw.resample(rule, label="left", closed="left").agg(agg).dropna()
    expected = int(pd.Timedelta(pd.tseries.frequencies.to_offset(rule)) / pd.Timedelta("1min"))
    counts = raw["close"].resample(rule, label="left", closed="left").count()
    return bars[counts.reindex(bars.index).eq(expected)]


def strategy_cases(df):
    close = df["close"]
    fast = close.rolling(10).mean()
    slow = close.rolling(30).mean()
    z = (close - close.rolling(30).mean()) / close.rolling(30).std()

    buy_hold = pd.Series(1, index=df.index, dtype=int)
    ma_long = (fast > slow).where(slow.notna(), False).astype(int)
    ma_ls = pd.Series(np.where(fast > slow, 1, -1), index=df.index)
    ma_ls = ma_ls.where(slow.notna(), 0).astype(int)
    mean_revert = pd.Series(0, index=df.index, dtype=int)
    mean_revert[z < -1.0] = 1
    mean_revert[z > 1.0] = -1
    mean_revert = mean_revert.replace(0, np.nan).ffill().fillna(0).astype(int)
    flip = pd.Series(np.where(np.arange(len(df)) % 2 == 0, 1, -1), index=df.index)

    trailing_target = ma_long.copy()
    trailing_stop = close.rolling(20).max().shift(1) * 0.90
    trailing_stop = trailing_stop.where(trailing_target == 1)

    return {
        "buy_hold": (buy_hold, None, None),
        "ma_long_only": (ma_long, None, None),
        "ma_long_short": (ma_ls, None, None),
        "mean_reversion_ls": (mean_revert, None, None),
        "flip_stress": (flip, None, None),
        "ma_trailing_stop": (trailing_target, trailing_stop, None),
    }


def make_strategy(target, stop, take):
    def strategy(df):
        out = df.copy()
        out["target_position"] = target.to_numpy()
        if stop is not None:
            out["stop_loss_price"] = stop.to_numpy()
        if take is not None:
            out["take_profit_price"] = take.to_numpy()
        return out
    return strategy


def diff(a, b):
    n = min(len(a), len(b))
    delta = np.abs(np.asarray(a[:n]) - np.asarray(b[:n]))
    return {
        "bars_compared": n,
        "length_match": len(a) == len(b),
        "max_abs": float(delta.max()) if n else 0.0,
        "mean_abs": float(delta.mean()) if n else 0.0,
    }


def run_single_suite(df):
    params = {
        "pure_1x": dict(fee_rate=0.0, slippage=0.0, leverage=1),
        "cost_1x": dict(fee_rate=0.0005, slippage=0.0002, leverage=1),
        "cost_3x": dict(fee_rate=0.0005, slippage=0.0002, leverage=3),
    }
    rows = []
    for name, (target, stop, take) in strategy_cases(df).items():
        for pname, p in params.items():
            current = CodeBacktestCore(
                make_strategy(target, stop, take),
                initial_cash=1000.0,
                position_size=1.0,
                maintenance_margin_rate=0.0,
                **p,
            ).run(df)
            reference = run_single_reference(
                df, target.to_numpy(),
                initial_cash=1000.0,
                position_size=1.0,
                maintenance_margin_rate=0.0,
                stop_prices=None if stop is None else stop.to_numpy(),
                take_prices=None if take is None else take.to_numpy(),
                **p,
            )
            current_curve = np.asarray(
                [x["equity_close"] for x in current["equity_curve"]], dtype=float
            )
            comparison = diff(current_curve, reference["equity_close"])
            rows.append({
                "engine": "single",
                "strategy": name,
                "params": pname,
                "current_final": float(current["metrics"]["final_equity"]),
                "reference_final": reference["final_equity"],
                "current_trades": int(current["metrics"]["trade_count"]),
                "reference_trades": reference["trade_count"],
                **comparison,
            })
    return rows


def run_portfolio_suite(btc, eth):
    index = btc.index.intersection(eth.index)
    data = {"BTCUSDT": btc.loc[index], "ETHUSDT": eth.loc[index]}
    btc_mom = data["BTCUSDT"]["close"].pct_change(20)
    eth_mom = data["ETHUSDT"]["close"].pct_change(20)
    spread = btc_mom - eth_mom
    weights = pd.DataFrame(0.0, index=index, columns=list(data))
    weights.loc[spread > 0.02, ["BTCUSDT", "ETHUSDT"]] = [0.5, -0.5]
    weights.loc[spread < -0.02, ["BTCUSDT", "ETHUSDT"]] = [-0.5, 0.5]

    def strategy(_data):
        return weights.copy()

    rows = []
    for name, params in {
        "hedge_pure": dict(fee_rate=0.0, slippage=0.0),
        "hedge_cost": dict(fee_rate=0.0005, slippage=0.0002),
    }.items():
        current = PortfolioBacktestCore(
            strategy,
            initial_cash=1000.0,
            leverage=1,
            position_size=1.0,
            rebalance_threshold=0.01,
            enable_liquidation=False,
            **params,
        ).run(data)
        reference = run_portfolio_reference(
            data, weights,
            initial_cash=1000.0,
            leverage=1,
            position_size=1.0,
            rebalance_threshold=0.01,
            **params,
        )
        current_curve = np.asarray(
            [x["equity_close"] for x in current["equity_curve"]], dtype=float
        )
        rows.append({
            "engine": "portfolio",
            "strategy": "relative_momentum_hedge",
            "params": name,
            "current_final": float(current["metrics"]["final_equity"]),
            "reference_final": reference["final_equity"],
            "current_fills": int(current["metrics"]["fill_count"]),
            "reference_fills": reference["fill_count"],
            **diff(current_curve, reference["equity_close"]),
        })
    return rows


def main():
    btc_4h = load_complete_bars("BTCUSDT", "4h")
    eth_4h = load_complete_bars("ETHUSDT", "4h")
    rows = run_single_suite(btc_4h)
    rows.extend(run_portfolio_suite(btc_4h, eth_4h))
    report = {
        "window": {"start": START, "end": END, "timeframe": "4h"},
        "rows": rows,
        "summary": {
            "comparisons": len(rows),
            "max_abs": max(r["max_abs"] for r in rows),
            "all_lengths_match": all(r["length_match"] for r in rows),
        },
    }
    output = os.path.join("validation", "trust_audit_report.json")
    with open(output, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    for row in rows:
        print(
            f"{row['engine']:<9} {row['strategy']:<24} {row['params']:<12} "
            f"current={row['current_final']:>12.6f} "
            f"reference={row['reference_final']:>12.6f} "
            f"max_abs={row['max_abs']:.3e}"
        )
    print(f"report={output}")


if __name__ == "__main__":
    main()
