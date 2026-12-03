"""
独立复现审查工作流确认的关键发现（不依赖子代理结论，亲自跑引擎核验）。
每个发现：构造最小场景 → 真跑当前引擎 → 打印引擎实际产出的数字 → 标注是否坐实。
"""
import os
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from module.modules.code_backtest_core import CodeBacktestCore
from module.modules.portfolio_backtest_core import PortfolioBacktestCore


def mkdf(opens, highs, lows, closes, freq="4h"):
    idx = pd.date_range("2024-01-01", periods=len(opens), freq=freq)
    return pd.DataFrame({"open": opens, "high": highs, "low": lows,
                         "close": closes, "volume": 1.0}, index=idx)


def v1_strategy(targets, stop=None, take=None):
    def s(df):
        df = df.copy()
        df["target_position"] = list(targets)
        if stop is not None:
            df["stop_loss_price"] = list(stop)
        if take is not None:
            df["take_profit_price"] = list(take)
        return df
    return s


def v2_weights(rows, sym="BTCUSDT"):
    def s(data):
        return pd.DataFrame(list(rows), index=data[sym].index, columns=[sym])
    return s


print("#" * 90)
print("# Finding 10/1 — v2 leverage=1 constant SHORT drifts & spuriously rebalances (v1 does not)")
print("#" * 90)
df = mkdf([100, 100, 100], [100, 110, 110], [100, 100, 110], [100, 110, 110])
v1 = CodeBacktestCore(v1_strategy([-1, -1, -1]), initial_cash=1000.0, leverage=1,
                      position_size=1.0, fee_rate=0.0, slippage=0.0,
                      maintenance_margin_rate=0.0, enable_liquidation=False).run(df)
v2 = PortfolioBacktestCore(v2_weights([(-1,), (-1,), (-1,)]), initial_cash=1000.0, leverage=1,
                           position_size=1.0, fee_rate=0.0, slippage=0.0,
                           rebalance_threshold=0.01, maintenance_margin_rate=0.0,
                           enable_liquidation=False).run({"BTCUSDT": df})
print(f"  v1 short: final={v1['metrics']['final_equity']:.4f}  trades={v1['metrics']['trade_count']}")
print(f"  v2 short: final={v2['metrics']['final_equity']:.4f}  trades={v2['metrics']['trade_count']}")
print(f"  v2 equity_close curve: {[round(p['equity_close'],4) for p in v2['equity_curve']]}")
print(f"  >> v1==v2 short invariant holds? {abs(v1['metrics']['final_equity']-v2['metrics']['final_equity'])<1e-6}")

print("\n" + "#" * 90)
print("# Finding 5/6 — Sharpe & annual_return forced to 0 when a run ends in liquidation (equity->0)")
print("#" * 90)
# 上涨数根后跳空爆掉的 3x 多头
o = [100, 102, 104, 106, 50]
df2 = mkdf(o, [x * 1.01 for x in o], [x * 0.99 for x in o[:-1]] + [40], [102, 104, 106, 108, 45])
r = CodeBacktestCore(v1_strategy([1, 1, 1, 1, 1]), initial_cash=1000.0, leverage=3,
                     position_size=1.0, fee_rate=0.0, slippage=0.0,
                     maintenance_margin_rate=0.0).run(df2)
m = r["metrics"]
print(f"  equity_close: {[round(p['equity_close'],2) for p in r['equity_curve']]}")
print(f"  total_return_pct={m['total_return_pct']:.2f}  annual_return_pct={m['annual_return_pct']:.2f}  "
      f"sharpe_ratio={m['sharpe_ratio']:.4f}  max_dd={m['max_drawdown_pct']:.2f}")
print(f"  >> wipeout but sharpe==0? {abs(m['sharpe_ratio'])<1e-9}   annual==0 while total<0? "
      f"{abs(m['annual_return_pct'])<1e-9 and m['total_return_pct']<-1}")

print("\n" + "#" * 90)
print("# Finding 3/4 — v2 per-trade pnl not floored at -100% on leveraged liquidation (v1 floors)")
print("#" * 90)
dfl = mkdf([100, 100, 50, 100], [100, 100, 55, 100], [100, 100, 40, 100], [100, 100, 50, 100])
v1l = CodeBacktestCore(v1_strategy([1, 1, 1, 1]), initial_cash=1000.0, leverage=10,
                       position_size=1.0, fee_rate=0.0, slippage=0.0,
                       maintenance_margin_rate=0.0).run(dfl)
v2l = PortfolioBacktestCore(v2_weights([(1,), (1,), (1,), (1,)]), initial_cash=1000.0, leverage=10,
                            position_size=1.0, fee_rate=0.0, slippage=0.0,
                            rebalance_threshold=10.0, maintenance_margin_rate=0.0).run({"BTCUSDT": dfl})
def liq_trade(res):
    for t in res["trades"]:
        if t.get("exit_reason") == "liquidation":
            return t
    return res["trades"][0] if res["trades"] else {}
t1, t2 = liq_trade(v1l), liq_trade(v2l)
print(f"  v1 liq trade: net_pnl={t1.get('net_pnl')}  pnl_pct={t1.get('net_pnl_pct', t1.get('pnl_pct'))}  final={v1l['metrics']['final_equity']:.2f}")
print(f"  v2 liq trade: net_pnl={t2.get('net_pnl')}  pnl_pct={t2.get('net_pnl_pct', t2.get('pnl_pct'))}  final={v2l['metrics']['final_equity']:.2f}")
print(f"  v1 avg_loss={v1l['metrics'].get('avg_loss')}  v2 avg_loss={v2l['metrics'].get('avg_loss')}")
print(f"  >> v2 per-trade loss exceeds -100% (margin)? net_pnl < -1000 : {t2.get('net_pnl', 0) < -1000.0}")
print(f"  >> final_equity both floored at 0? v1={v1l['metrics']['final_equity']:.2f} v2={v2l['metrics']['final_equity']:.2f}")

print("\n" + "#" * 90)
print("# Finding 2 — stop/TP exit bar erases genuine intrabar drawdown -> understates max_drawdown")
print("#" * 90)
# 进场后该根先跌到 low=80(-20%)，再涨到 high=130 命中 TP=130
dft = mkdf([100, 100, 100, 100, 100], [100, 130, 100, 100, 100],
           [100, 80, 100, 100, 100], [100, 120, 100, 100, 100])
# 契约 v2.3：第 0 行声明的止盈从 bar1 起生效
rt = CodeBacktestCore(v1_strategy([1, 1, 1, 1, 1], take=[130, np.nan, np.nan, np.nan, np.nan]),
                      initial_cash=1000.0, leverage=1, position_size=1.0,
                      fee_rate=0.0, slippage=0.0, maintenance_margin_rate=0.0).run(dft)
mt = rt["metrics"]
ec = rt["equity_curve"]
print(f"  entry bar1 OHLC=100/130/80/120, qty=10, TP=130 -> exit at 130")
print(f"  bar1 recorded equity_worst={ec[1].get('equity_worst')}  equity_low={ec[1].get('equity_low')}  equity_close={ec[1].get('equity_close')}")
print(f"  reported max_drawdown_pct={mt['max_drawdown_pct']:.4f}")
print(f"  >> genuine intrabar low was 800 (-20%); drawdown erased to ~0? {abs(mt['max_drawdown_pct'])<1e-6}")
