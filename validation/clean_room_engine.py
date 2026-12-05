"""Independent reference backtesters.

This module intentionally imports no QTBS production code.  It implements the
documented execution contract from first principles so production results can
be checked bar by bar instead of only against tests that share implementation
assumptions.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _as_array(values, n, default):
    if values is None:
        return np.full(n, default, dtype=float)
    out = np.asarray(values, dtype=float)
    if len(out) != n:
        raise ValueError(f"array length {len(out)} != bars {n}")
    return out


def _side(qty):
    return 1 if qty > 0 else (-1 if qty < 0 else 0)


def run_single_reference(
    frame: pd.DataFrame,
    targets,
    *,
    initial_cash=1000.0,
    fee_rate=0.0,
    slippage=0.0,
    leverage=1,
    position_size=1.0,
    maintenance_margin_rate=0.0,
    liquidation_fee_rate=0.0,
    enable_liquidation=True,
    stop_on_liquidation=True,
    funding_rates=None,
    stop_prices=None,
    take_prices=None,
    position_scales=None,
):
    """Clean-room implementation of the single-asset target-state contract."""

    n = len(frame)
    o = frame["open"].to_numpy(dtype=float)
    h = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    c = frame["close"].to_numpy(dtype=float)
    target = np.asarray(targets, dtype=int)
    if len(target) != n:
        raise ValueError("targets length mismatch")

    funding = _as_array(funding_rates, n, 0.0)
    # Contract v2.3: the trigger written on row i belongs to row i's target
    # position and is checked from bar i + 1 (same clock as the target).
    stops = np.concatenate(([np.nan], _as_array(stop_prices, n, np.nan)[:-1])) if n else np.empty(0)
    takes = np.concatenate(([np.nan], _as_array(take_prices, n, np.nan)[:-1])) if n else np.empty(0)
    # Contract v2.4: row i's position_scale sizes the position opened at bar
    # i + 1 open (margin = equity * position_size * scale); NaN means 1.
    scales = _as_array(position_scales, n, np.nan)
    scales = np.where(np.isnan(scales), 1.0, scales)

    cash = float(initial_cash)
    qty = 0.0
    entry_fill = None
    entry_raw = None
    entry_time = None
    entry_equity = None
    entry_open_fee = 0.0
    position_funding = 0.0
    total_funding_cost = 0.0
    trades = []
    curve = []
    liquidated = False

    def equity_at(price):
        return cash + qty * (price - entry_fill)

    def open_position(side, raw_price, ts, scale):
        nonlocal cash, qty, entry_fill, entry_raw, entry_time
        nonlocal entry_equity, entry_open_fee, position_funding
        if cash <= 0 or side == 0:
            return
        fill = raw_price * (1 + slippage) if side > 0 else raw_price * (1 - slippage)
        equity_before = cash
        notional = equity_before * position_size * scale * leverage
        if notional <= 0:
            return
        fee = notional * fee_rate
        if equity_before - fee <= 0:
            return
        cash -= fee
        qty = side * notional / fill
        entry_fill = fill
        entry_raw = raw_price
        entry_time = ts
        entry_equity = equity_before
        entry_open_fee = fee
        position_funding = 0.0

    def close_position(raw_price, ts, reason, *, forced_fill=None, close_fee_rate=None):
        nonlocal cash, qty, entry_fill, entry_raw, entry_time
        nonlocal entry_equity, entry_open_fee, position_funding
        side = _side(qty)
        if side == 0:
            return
        if forced_fill is None:
            fill = raw_price * (1 - slippage) if side > 0 else raw_price * (1 + slippage)
            raw_exit = raw_price
        else:
            fill = forced_fill
            raw_exit = forced_fill
        fee_r = fee_rate if close_fee_rate is None else close_fee_rate
        close_fee = abs(qty) * fill * fee_r
        cash += qty * (fill - entry_fill) - close_fee
        gross = qty * (raw_exit - entry_raw)
        trades.append({
            "entry_time": str(entry_time),
            "exit_time": str(ts),
            "side": "long" if side > 0 else "short",
            "exit_reason": reason,
            "entry_price": float(entry_fill),
            "exit_price": float(fill),
            "gross_pnl": float(gross),
            "net_pnl": float(cash - entry_equity),
            "entry_equity": float(entry_equity),
            "open_fee": float(entry_open_fee),
            "close_fee": float(close_fee),
            "funding_pnl": float(position_funding),
        })
        qty = 0.0
        entry_fill = None
        entry_raw = None
        entry_time = None
        entry_equity = None
        entry_open_fee = 0.0
        position_funding = 0.0

    def stop_event(i):
        side = _side(qty)
        if not i or side != int(target[i - 1]):
            return None
        sp, tp = stops[i], takes[i]
        has_sp, has_tp = math.isfinite(sp), math.isfinite(tp)
        if side > 0:
            if has_tp and o[i] >= tp:
                return max(tp, o[i]), "take_profit"
            if has_sp and low[i] <= sp:
                return min(sp, o[i]), "stop_loss"
            if has_tp and h[i] >= tp:
                return max(tp, o[i]), "take_profit"
        elif side < 0:
            if has_tp and o[i] <= tp:
                return min(tp, o[i]), "take_profit"
            if has_sp and h[i] >= sp:
                return max(sp, o[i]), "stop_loss"
            if has_tp and low[i] <= tp:
                return min(tp, o[i]), "take_profit"
        return None

    for i, ts in enumerate(frame.index):
        side = _side(qty)

        if side and funding[i] != 0:
            cf = -qty * c[i] * funding[i]
            cash += cf
            position_funding += cf
            total_funding_cost -= cf

        if side:
            eq_close = equity_at(c[i])
            eq_high = equity_at(h[i])
            eq_low = equity_at(low[i])
            eq_worst = min(eq_close, eq_high, eq_low)
            eq_best = max(eq_close, eq_high, eq_low)
        else:
            eq_close = eq_high = eq_low = eq_worst = eq_best = cash

        if enable_liquidation and side:
            rate = maintenance_margin_rate
            abs_qty = abs(qty)
            if side > 0:
                liq = (abs_qty * entry_fill - cash) / (abs_qty * (1 - rate))
                hit = low[i] <= liq
                fill = min(liq, o[i])
            else:
                liq = (abs_qty * entry_fill + cash) / (abs_qty * (1 + rate))
                hit = h[i] >= liq
                fill = max(liq, o[i])
            if hit:
                close_position(
                    fill, ts, "liquidation",
                    forced_fill=fill, close_fee_rate=liquidation_fee_rate,
                )
                cash = max(cash, 0.0)
                # Production reports the account-floor-adjusted net PnL.
                trades[-1]["net_pnl"] = float(
                    cash - trades[-1]["entry_equity"]
                )
                curve.append({
                    "time": str(ts), "equity_close": cash,
                    "equity_worst": cash, "equity_best": cash,
                    "liquidated": True,
                })
                liquidated = True
                if stop_on_liquidation:
                    break
                continue

        event = stop_event(i) if side else None
        if event is not None:
            fill, reason = event
            pre_worst, pre_best = eq_worst, eq_best
            close_position(fill, ts, reason, forced_fill=fill)
            curve.append({
                "time": str(ts), "equity_close": cash,
                "equity_worst": min(pre_worst, cash),
                "equity_best": max(pre_best, cash),
                "liquidated": False,
            })
            if i + 1 < n and target[i] != 0:
                open_position(target[i], o[i + 1], frame.index[i + 1], scales[i])
            continue

        curve.append({
            "time": str(ts), "equity_close": float(eq_close),
            "equity_worst": float(eq_worst), "equity_best": float(eq_best),
            "liquidated": False,
        })

        if i + 1 >= n:
            break
        current = _side(qty)
        desired = int(target[i])
        if desired == current:
            continue
        if current:
            close_position(o[i + 1], frame.index[i + 1], "signal")
        if desired:
            open_position(desired, o[i + 1], frame.index[i + 1], scales[i])

    if qty != 0:
        equity_after = equity_at(c[-1])
        side = _side(qty)
        gross = qty * (c[-1] - entry_raw)
        trades.append({
            "entry_time": str(entry_time),
            "exit_time": str(frame.index[-1]),
            "side": "long" if side > 0 else "short",
            "exit_reason": "end_of_data",
            "entry_price": float(entry_fill),
            "exit_price": float(c[-1]),
            "gross_pnl": float(gross),
            "net_pnl": float(equity_after - entry_equity),
            "entry_equity": float(entry_equity),
            "open_fee": float(entry_open_fee),
            "close_fee": 0.0,
            "funding_pnl": float(position_funding),
        })

    return {
        "equity_close": np.asarray([x["equity_close"] for x in curve], dtype=float),
        "equity_worst": np.asarray([x["equity_worst"] for x in curve], dtype=float),
        "equity_best": np.asarray([x["equity_best"] for x in curve], dtype=float),
        "final_equity": float(curve[-1]["equity_close"] if curve else initial_cash),
        "trades": trades,
        "trade_count": len(trades),
        "liquidated": liquidated,
        "total_funding_cost": float(total_funding_cost),
    }


def run_portfolio_reference(
    data: dict[str, pd.DataFrame],
    raw_weights: pd.DataFrame,
    *,
    initial_cash=1000.0,
    fee_rate=0.0,
    slippage=0.0,
    leverage=1,
    position_size=1.0,
    rebalance_threshold=0.01,
):
    """Independent normal-path portfolio ledger (no stops/funding/liquidation)."""

    symbols = list(data)
    index = next(iter(data.values())).index
    supplied = raw_weights[symbols].apply(pd.to_numeric, errors="coerce").fillna(0.0)
    weights = supplied.reindex(index).ffill().fillna(0.0).clip(-1, 1)
    gross = weights.abs().sum(axis=1)
    over = gross > 1
    weights.loc[over] = weights.loc[over].div(gross[over], axis=0)
    weights *= position_size

    opens = {s: data[s]["open"].to_numpy(dtype=float) for s in symbols}
    previous_close = {s: data[s]["close"].ffill().to_numpy(dtype=float) for s in symbols}
    cash = float(initial_cash)
    qty = {s: 0.0 for s in symbols}
    avg = {s: None for s in symbols}
    curve, exposure, fills = [], [], []

    def execute(s, i, target_qty, raw):
        nonlocal cash
        delta = target_qty - qty[s]
        if abs(delta) * raw < 1e-12:
            return
        buy = delta > 0
        fill = raw * (1 + slippage if buy else 1 - slippage)
        side = "buy" if buy else "sell"
        remaining = delta

        def log(action, amount, realized):
            fills.append({"time": str(index[i]), "symbol": s, "side": side, "action": action,
                          "qty": amount, "price": fill, "raw_price": raw, "fee": amount * fill * fee_rate,
                          "realized_pnl": realized})

        if qty[s] and (delta > 0) != (qty[s] > 0):
            full = abs(delta) >= abs(qty[s])
            closing = -qty[s] if full else delta
            amount = abs(closing)
            direction = 1 if qty[s] > 0 else -1
            realized = amount * (fill - avg[s]) * direction
            cash += realized - amount * fill * fee_rate
            qty[s] += closing
            if abs(qty[s]) < 1e-12:
                qty[s] = 0.0
                avg[s] = None
            remaining -= closing
            log("close", amount, realized)

        if abs(remaining) * raw >= 1e-12:
            cash -= abs(remaining) * fill * fee_rate
            if qty[s] == 0:
                qty[s] = remaining
                avg[s] = fill
            else:
                total = abs(qty[s]) + abs(remaining)
                avg[s] = (abs(qty[s]) * avg[s] + abs(remaining) * fill) / total
                qty[s] += remaining
            log("open", abs(remaining), 0.0)

    for i, timestamp in enumerate(index):
        mark = {s: previous_close[s][i] for s in symbols}
        equity = cash + sum(qty[s] * (mark[s] - avg[s]) for s in symbols if qty[s] != 0)
        curve.append(equity)
        exposure.append({"time": str(timestamp), **{
            s: 0.0 if qty[s] == 0 else qty[s] * mark[s] / equity if equity > 0 else None for s in symbols
        }})
        if i + 1 >= len(index):
            break
        for s in symbols:
            target_w = float(weights[s].iloc[i])
            raw_open = opens[s][i + 1]
            if np.isnan(raw_open):
                continue
            if target_w == 0:
                if qty[s] != 0:
                    execute(s, i + 1, 0.0, raw_open)
                continue
            if equity <= 0:
                continue
            if qty[s] != 0:
                current_w = qty[s] * mark[s] / (equity * leverage)
                if abs(target_w - current_w) <= rebalance_threshold:
                    continue
            target_notional = target_w * equity * leverage
            provisional = target_notional / raw_open - qty[s]
            expected_fill = raw_open * (1 + slippage) if provisional > 0 else raw_open * (1 - slippage)
            target_qty = target_notional / expected_fill
            if (target_qty - qty[s]) * provisional <= 0:
                continue
            execute(s, i + 1, target_qty, raw_open)

    return {
        "equity_close": np.asarray(curve, dtype=float),
        "final_equity": float(curve[-1] if curve else initial_cash),
        "fill_count": len(fills),
        "fills": fills, "exposure_curve": exposure,
        "weights": weights,
    }
