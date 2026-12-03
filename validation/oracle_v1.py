"""
独立 clean-room v1 回测引擎 —— 仅依据 STRATEGY_CONTRACT.md §3/§4/§5 的【意图语义】从零实现，
不读取也不复用 module/modules/code_backtest_core.py 的任何代码。

目的：作为「神谕」(oracle) 与当前引擎做差分验证。同一份输入 K 线 + 同一组目标仓位喂给
两个引擎，逐根比对权益曲线与指标；分歧处再裁决谁对。

契约语义（v1）实现要点：
- 信号在 t 根收盘确认，t+1 根开盘成交：处理第 t 根时在 open[t] 执行 target[t-1]。
- 对账：目标状态(-1/0/1) ≠ 当前持仓状态才动作（全平 / 全开 / 反手）。
- 滑点：买入(开多/平空) price×(1+s)，卖出(平多/开空) price×(1-s)。
- 手续费：开/平各按 名义价值(qty×成交价) × fee_rate。
- 仓位：保证金 = 当时权益 × position_size；名义 = 保证金 × leverage；qty = 名义 / 成交价(含滑点)。
- 权益(价 P) = 已实现权益 + qty×(P − 入场价)。逐根记 close/high/low 三标记 + 盘中最坏。
- 强平：维持保证金 = rate × 当前名义；盘中最坏价权益 ≤ 维持保证金则强平；
  多仓最坏=low、空仓最坏=high；跳空越过按 open 结算；默认 stop_on_liquidation 终止。
- 末根不再执行新成交（target[N-1] 无 N+1 开盘）；仍持仓按末根收盘虚拟结算入交易统计。
- gross_pnl = qty × raw 价差（不含滑点/费）；net = 含滑点+费的真实权益变化。

无 funding / 无盘中触发列（本 oracle 聚焦核心执行模型，与当前引擎核心路径对齐）。
"""

import numpy as np


def _sign(x):
    return 0 if x == 0 else (1 if x > 0 else -1)


def oracle_run_v1(
    opens, highs, lows, closes, targets, *,
    initial_cash=1000.0, fee_rate=0.0, slippage=0.0,
    leverage=1, position_size=1.0,
    maintenance_margin_rate=0.0, stop_on_liquidation=True,
    floor_liquidation_at_zero=False,
):
    """逐根回放。opens/highs/lows/closes/targets 为等长序列（targets 为 -1/0/1，
    targets[t] = 第 t 根收盘确认的目标状态）。返回 dict（与当前引擎可比字段）。"""
    o = [float(x) for x in opens]
    h = [float(x) for x in highs]
    low = [float(x) for x in lows]
    c = [float(x) for x in closes]
    tgt = [int(x) for x in targets]
    n = len(o)

    equity_realized = float(initial_cash)   # 已实现权益（现金口径）
    qty = 0.0                                # 带符号持仓数量
    entry = 0.0                              # 入场成交价（含滑点）
    entry_raw = 0.0                          # 入场 raw open（算 gross 用）

    equity_close = []   # 每根收盘权益
    equity_high = []
    equity_low = []
    equity_worst = []   # 盘中最坏权益（插针）
    trades = []         # 每笔平仓记录
    liquidated_at = None

    def equity_at(price):
        return equity_realized + qty * (price - entry)

    def buy_price(p):
        return p * (1.0 + slippage)

    def sell_price(p):
        return p * (1.0 - slippage)

    def fill_price_for(target_sign, opening):
        # opening True=建仓，False=平仓。建多/平空=买入(+s)，平多/建空=卖出(-s)
        if opening:
            return buy_price if target_sign > 0 else sell_price
        else:
            # 平仓：平多=卖出(-s)，平空=买入(+s)；按当前持仓方向
            return sell_price if qty > 0 else buy_price

    def open_position(target_sign, raw_open):
        nonlocal qty, entry, entry_raw, equity_realized
        px = fill_price_for(target_sign, opening=True)(raw_open)
        margin = equity_realized * position_size
        notional = margin * leverage
        q = notional / px
        q = q if target_sign > 0 else -q
        fee = abs(q) * px * fee_rate
        equity_realized -= fee
        qty = q
        entry = px
        entry_raw = raw_open

    def close_position(raw_open, reason, exit_is_open_market=True, forced_price=None):
        nonlocal qty, entry, entry_raw, equity_realized
        if forced_price is not None:
            px = forced_price
        else:
            px = fill_price_for(_sign(qty), opening=False)(raw_open)
        realized = qty * (px - entry)
        fee = abs(qty) * px * fee_rate
        equity_realized += realized - fee
        gross = qty * ((raw_open if forced_price is None else forced_price) - entry_raw)
        trades.append({
            "side": "long" if qty > 0 else "short",
            "entry_price": entry, "exit_price": px,
            "qty": qty, "gross_pnl": gross,
            "net_pnl": realized - fee, "exit_reason": reason,
        })
        qty = 0.0
        entry = 0.0
        entry_raw = 0.0

    def liquidation_price():
        # 多仓: (qty*entry − equity_realized)/(qty*(1−rate)); 空仓对称（用 |qty|）
        r = maintenance_margin_rate
        if qty > 0:
            return (qty * entry - equity_realized) / (qty * (1.0 - r))
        else:
            aq = -qty
            return (aq * entry + equity_realized) / (aq * (1.0 + r))

    for t in range(n):
        # 1) 在 open[t] 执行 target[t-1]（首根无前置信号、末根无下一根 → 末根仍可执行 t-1 信号）
        if t >= 1 and liquidated_at is None:
            desired = tgt[t - 1]
            cur = _sign(qty)
            if desired != cur:
                if qty != 0:
                    close_position(o[t], reason="signal")
                if desired != 0 and equity_realized > 0:
                    open_position(desired, o[t])

        # 2) 盘中强平检测（多仓看 low、空仓看 high）；MTM
        if qty != 0 and liquidated_at is None:
            worst_price = low[t] if qty > 0 else h[t]
            maint = maintenance_margin_rate * abs(qty) * entry
            if equity_at(worst_price) <= maint:
                lp = liquidation_price()
                # 跳空越过：多仓若 open 已低于强平价，按 open（更不利）结算
                if qty > 0:
                    settle = min(lp, o[t])
                else:
                    settle = max(lp, o[t])
                close_position(None, reason="liquidation", forced_price=settle)
                # 当前引擎对强平后权益设 0 下限（crypto 永续：账户权益不为负，
                # 保险基金吸收跳空缺口）。oracle 默认报告真实跳空结算（可为负），
                # 开此开关即复刻引擎口径以隔离差异。
                if floor_liquidation_at_zero:
                    equity_realized = max(equity_realized, 0.0)
                liquidated_at = t

        # 3) 记录每根权益
        if qty != 0:
            ec = equity_at(c[t])
            eh = equity_at(h[t])
            el = equity_at(low[t])
            ew = el if qty > 0 else eh   # 盘中最坏：多仓低点、空仓高点
            eb = eh if qty > 0 else el
        else:
            ec = eh = el = ew = eb = equity_realized
        equity_close.append(ec)
        equity_high.append(eh)
        equity_low.append(el)
        equity_worst.append(ew)

        if liquidated_at is not None and stop_on_liquidation:
            # 强平后终止：剩余根用最后权益填平（曲线仍覆盖完整输入，权益恒定）
            for _ in range(t + 1, n):
                equity_close.append(equity_realized)
                equity_high.append(equity_realized)
                equity_low.append(equity_realized)
                equity_worst.append(equity_realized)
            break

    # 末尾持仓虚拟结算（仅入交易统计，不改现金/曲线）
    if qty != 0 and liquidated_at is None:
        last_close = c[n - 1]
        gross = qty * (last_close - entry_raw)
        realized = qty * (last_close - entry)
        trades.append({
            "side": "long" if qty > 0 else "short",
            "entry_price": entry, "exit_price": last_close,
            "qty": qty, "gross_pnl": gross,
            "net_pnl": realized, "exit_reason": "end_of_data",
        })

    final_equity = equity_close[-1]
    return {
        "equity_close": equity_close,
        "equity_high": equity_high,
        "equity_low": equity_low,
        "equity_worst": equity_worst,
        "final_equity": final_equity,
        "total_return_pct": (final_equity / initial_cash - 1.0) * 100.0,
        "trade_count": len(trades),
        "trades": trades,
        "liquidated_at": liquidated_at,
        "initial_cash": initial_cash,
    }
