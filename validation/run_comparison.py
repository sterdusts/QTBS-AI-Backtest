"""
差分验证主程序（Tier 1：引擎执行隔离）。

同一份重采样后的 K 线帧 + 同一组 target_position 序列，分别喂给
①当前引擎 CodeBacktestCore ②独立 clean-room oracle（oracle_v1），
逐根比对收盘权益曲线 + 终值 + 收益率 + 交易笔数。

输入帧对两侧完全相同 ⇒ 唯一变量是【引擎执行逻辑】。曲线逐根一致 ⇒ 两引擎执行等价。
"""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from module.modules.code_backtest_core import CodeBacktestCore  # noqa: E402
from validation.oracle_v1 import oracle_run_v1  # noqa: E402

CSV = "cryptocurrency_data/kline_data/BTCUSDT_1MIN_data.csv"
WIN_START = "2022-01-01"
WIN_END = "2024-01-01"


def load_window_1m(csv_path, start, end):
    df = pd.read_csv(
        csv_path,
        usecols=["open_time", "open", "high", "low", "close", "volume"],
        dtype={"open": "float64", "high": "float64", "low": "float64",
               "close": "float64", "volume": "float64"},
    )
    df["t"] = pd.to_datetime(df["open_time"], unit="ms", utc=True).dt.tz_localize(None)
    df = df.set_index("t").drop(columns=["open_time"]).sort_index()
    return df.loc[start:end]


def resample(df_1m, rule):
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    out = df_1m.resample(rule, label="left", closed="left").agg(agg).dropna()
    return out


# ---------- 策略：返回与 df 对齐的 target_position 序列（-1/0/1） ----------

def tgt_buy_hold(df):
    return pd.Series(1, index=df.index)


def tgt_ma_cross(df, fast=10, slow=30):
    f = df["close"].rolling(fast).mean()
    s = df["close"].rolling(slow).mean()
    return (f > s).astype(int).where(f.notna() & s.notna(), 0)


def tgt_ma_long_short(df, fast=10, slow=30):
    f = df["close"].rolling(fast).mean()
    s = df["close"].rolling(slow).mean()
    raw = np.where(f > s, 1, -1)
    raw = pd.Series(raw, index=df.index).where(f.notna() & s.notna(), 0)
    return raw.astype(int)


def tgt_flip(df):
    # 每根翻转（多→空→多…）：制造大量成交，放大费用/滑点累计差异
    return pd.Series(np.where(np.arange(len(df)) % 2 == 0, 1, -1), index=df.index)


STRATEGIES = {
    "buy_hold": tgt_buy_hold,
    "ma_cross_long_only": tgt_ma_cross,
    "ma_long_short": tgt_ma_long_short,
    "flip_every_bar": tgt_flip,
}

PARAM_SETS = {
    "A_pure":     dict(fee_rate=0.0,    slippage=0.0,    leverage=1, position_size=1.0),
    "B_costs":    dict(fee_rate=0.0005, slippage=0.0002, leverage=1, position_size=1.0),
    "C_lev3":     dict(fee_rate=0.0005, slippage=0.0002, leverage=3, position_size=1.0),
}


def make_strategy_func(targets):
    arr = list(targets)

    def strat(df):
        df = df.copy()
        df["target_position"] = arr
        return df
    return strat


def run_current_engine(df, targets, params):
    core = CodeBacktestCore(
        strategy_func=make_strategy_func(targets),
        initial_cash=1000.0,
        maintenance_margin_rate=0.0,
        **params,
    )
    res = core.run(df)
    eq = np.array([p["equity_close"] for p in res["equity_curve"]], dtype=float)
    return {
        "equity_close": eq,
        "final_equity": res["metrics"].get("final_equity"),
        "total_return_pct": res["metrics"].get("total_return_pct"),
        "trade_count": res["metrics"].get("trade_count"),
        "metrics": res["metrics"],
    }


def run_oracle(df, targets, params):
    return oracle_run_v1(
        df["open"].to_numpy(), df["high"].to_numpy(),
        df["low"].to_numpy(), df["close"].to_numpy(),
        list(targets), initial_cash=1000.0,
        maintenance_margin_rate=0.0, stop_on_liquidation=True,
        **params,
    )


def compare_curves(a, b):
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    abs_diff = np.abs(a - b)
    denom = np.where(np.abs(b) > 1e-9, np.abs(b), 1.0)
    rel_diff = abs_diff / denom
    return {
        "n": n, "len_a": len(a), "len_b": len(b),
        "max_abs": float(abs_diff.max()) if n else None,
        "max_rel": float(rel_diff.max()) if n else None,
        "mean_abs": float(abs_diff.mean()) if n else None,
        "argmax_bar": int(abs_diff.argmax()) if n else None,
    }


def main():
    for tf, rule in [("1d", "1D"), ("4h", "4h")]:
        print("\n" + "=" * 78)
        print(f"TIMEFRAME {tf}  ({WIN_START} ~ {WIN_END})")
        print("=" * 78)
        df_1m = load_window_1m(CSV, WIN_START, WIN_END)
        df = resample(df_1m, rule)
        print(f"bars={len(df)}  first={df.index[0]}  last={df.index[-1]}")
        del df_1m

        header = f"{'strategy':<20}{'params':<10}{'bars':>6}{'cur_final':>14}{'ora_final':>14}{'max_abs':>12}{'max_rel':>11}{'cur_tc':>7}{'ora_tc':>7}"
        print(header)
        print("-" * len(header))
        for sname, sfunc in STRATEGIES.items():
            targets = sfunc(df).astype(int)
            for pname, params in PARAM_SETS.items():
                cur = run_current_engine(df, targets, params)
                ora = run_oracle(df, targets, params)
                cmp = compare_curves(cur["equity_close"], ora["equity_close"])
                print(f"{sname:<20}{pname:<10}{cmp['n']:>6}"
                      f"{cur['final_equity']:>14.4f}{ora['final_equity']:>14.4f}"
                      f"{cmp['max_abs']:>12.4e}{cmp['max_rel']:>11.2e}"
                      f"{cur['trade_count']:>7}{ora['trade_count']:>7}")


if __name__ == "__main__":
    main()
