"""回测结果二次审核：结果交给前端之前，用和生产引擎无关的手段再核一遍。

检查项（key）：
- lookahead     真实数据上的截断探针：抽查若干根，只给到那根为止的数据时策略输出必须与全量一致。
- engine_match  clean-room 参考引擎（validation/clean_room_engine.py，不引用任何生产代码）按同一份
                策略输出独立重算，与生产引擎逐项对比：期末权益、成交笔数、逐笔方向 / 时间 / 离场原因 / 价格。
- ledger        账目对账：逐笔净盈亏之和 = 期末 − 期初；总收益、最大回撤按权益曲线重算；指标笔数 = 成交笔数。
- fills         逐笔成交价落在所在 K 线里：信号成交 = 开盘价，触发成交在 [low, high] 内，期末结算 = 收盘价。
- stop_side     策略声明的触发价在本仓位正确的一侧（多单止损低于、止盈高于声明那根的收盘价），
                否则下一根开盘就会被打掉——多半是写错了仓位方向。只提醒，不判失败。
- display       前端展示用的留档（降采样后的权益曲线、截断后的成交表）与完整结果一致。

状态：任一项 failed ⇒ failed；否则任一项 warning 或跳过必需检查 ⇒ warning；仅有跳过项时为 skipped。
本模块不调用外部服务。
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
import time

import numpy as np
import pandas as pd

AUDIT_VERSION = 2
TRIGGER_TIMING = "v2.3"     # 触发价与目标仓位同行对齐（STRATEGY_CONTRACT §10.9）
_REL = 1e-6


def _close(a, b, rel=_REL, abs_floor=1e-9):
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(a) and math.isfinite(b)):
        return a == b
    return abs(a - b) <= max(abs_floor, rel * max(abs(a), abs(b)))


def _check(key, status, **params):
    return {"key": key, "status": status, "params": {k: v for k, v in params.items() if v is not None}}


def overall(checks) -> str:
    states = {c["status"] for c in checks}
    if "failed" in states:
        return "failed"
    if "warning" in states:
        return "warning"
    # A partial execution or temporal review cannot be presented as fully verified.
    if "passed" in states and any(
        c["key"] in {"lookahead", "engine_match", "ledger", "display", "rerun", "reproduce", "coverage"}
        and c["status"] == "skipped" for c in checks
    ):
        return "warning"
    if "passed" in states:
        return "passed"
    return "skipped"


def wrap(checks) -> dict:
    return {"version": AUDIT_VERSION, "status": overall(checks), "checks": checks,
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}


# ---------------------------------------------------------------- 各项检查
def check_lookahead(strategy_func, prepared, budget_seconds=12.0):
    from module.Strategy.behavior_check import lookahead_probe
    version = prepared["route_version"]
    data = prepared["data"] if version == 2 else prepared["df"]
    try:
        probe = lookahead_probe(strategy_func, data, version, samples=12, budget_seconds=budget_seconds)
    except Exception as e:  # 探针自身出错：如实记为跑不了
        return _check("lookahead", "skipped", reason=f"{type(e).__name__}: {e}"[:160])
    if not probe["checked"]:
        return _check("lookahead", "skipped", reason="no probe point")
    if probe["ok"]:
        return _check("lookahead", "passed", checked=probe["checked"])
    issue = probe["issues"][0]
    return _check("lookahead", "failed", checked=probe["checked"], bar=issue["bar"], column=issue["column"],
                  full=issue["full"], truncated=issue["truncated"])


def _signals_v1(strategy_func, df):
    from module.Strategy.strategy_loader import call_strategy
    out = call_strategy(strategy_func, df.copy(deep=False), None)
    # Missing rows carry the previous target. An explicitly returned NaN means flat.
    declared = pd.to_numeric(out["target_position"], errors="coerce").fillna(0)
    target = declared.reindex(df.index).ffill().fillna(0).astype(int)

    def column(name):
        if name not in out.columns:
            return None
        return pd.to_numeric(out[name].reindex(df.index), errors="coerce").to_numpy(dtype=float)
    return target, column("stop_loss_price"), column("take_profit_price"), column("position_scale")


def check_engine_match_v1(df, signals, result, engine, funding):
    from validation.clean_room_engine import run_single_reference
    target, stops, takes, scales = signals
    ref = run_single_reference(
        df, target.to_numpy(),
        initial_cash=engine.initial_cash, fee_rate=engine.fee_rate, slippage=engine.slippage,
        leverage=engine.leverage, position_size=engine.position_size,
        maintenance_margin_rate=engine.maintenance_margin_rate, liquidation_fee_rate=engine.liquidation_fee_rate,
        enable_liquidation=engine.enable_liquidation, stop_on_liquidation=engine.stop_on_liquidation,
        funding_rates=funding, stop_prices=stops, take_prices=takes, position_scales=scales,
    )
    final = result["metrics"]["final_equity"]
    prod_trades, ref_trades = result["trades"], ref["trades"]
    params = dict(final=final, ref_final=ref["final_equity"], trades=len(prod_trades), ref_trades=len(ref_trades))
    if len(prod_trades) != len(ref_trades) or not _close(final, ref["final_equity"]):
        first = next((i for i, (a, b) in enumerate(zip(prod_trades, ref_trades), 1)
                      if a["exit_time"] != b["exit_time"] or a["exit_reason"] != b["exit_reason"]), None)
        return _check("engine_match", "failed", first_diff=first, **params)
    curve = result["equity_curve"]
    for field in ("equity_close", "equity_worst", "equity_best"):
        actual = np.asarray([row[field] for row in curve], dtype=float)
        expected = ref[field]
        if actual.shape != expected.shape or not np.isclose(actual, expected, rtol=1e-9, atol=1e-7).all():
            return _check("engine_match", "failed", field=field, **params)
    for i, (a, b) in enumerate(zip(prod_trades, ref_trades), 1):
        same = (a["side"] == b["side"] and a["entry_time"] == b["entry_time"] and a["exit_time"] == b["exit_time"]
                and a["exit_reason"] == b["exit_reason"] and _close(a["exit_price"], b["exit_price"])
                and _close(a["entry_price"], b["entry_price"])
                and all(_close(a.get(field), b[field]) for field in ("net_pnl", "open_fee", "close_fee", "funding_pnl")
                        if field in b))
        if not same:
            return _check("engine_match", "failed", first_diff=i, **params)
    return _check("engine_match", "passed", **params)


def check_engine_match_v2(data, result, engine, raw_weights, *, funding_on, rebalance_threshold):
    from validation.clean_room_engine import run_portfolio_reference
    metrics = result["metrics"]
    if funding_on or metrics.get("liquidation_count") or engine.stop_loss_pct or engine.take_profit_pct:
        return _check("engine_match", "skipped", reason="portfolio reference covers the normal path only")
    ref = run_portfolio_reference(
        data, raw_weights, initial_cash=engine.initial_cash, fee_rate=engine.fee_rate, slippage=engine.slippage,
        leverage=engine.leverage, position_size=engine.position_size, rebalance_threshold=rebalance_threshold)
    ref_final = ref.get("final_equity")
    params = dict(final=metrics["final_equity"], ref_final=ref_final)
    actual = np.asarray([row["equity_close"] for row in result["equity_curve"]], dtype=float)
    expected = ref["equity_close"]
    problems = []
    if (actual.shape != expected.shape or not np.isclose(actual, expected, rtol=1e-9, atol=1e-7).all()
            or not _close(metrics["final_equity"], ref_final)):
        problems.append("equity_series")

    def same_rows(current, reference, identifiers, values):
        if len(current) != len(reference):
            return False
        for left, right in zip(current, reference):
            if any(left.get(k) != right[k] for k in identifiers):
                return False
            for key in values:
                observed, target = left.get(key), right[key]
                if observed is None and target is None:
                    continue
                if not _close(observed, target, rel=1e-9, abs_floor=1e-8):
                    return False
        return True

    if not same_rows(result.get("fills") or [], ref["fills"], ("time", "symbol", "side", "action"),
                     ("qty", "price", "raw_price", "fee", "realized_pnl")):
        problems.append("fills")
    if not same_rows(result.get("exposure_curve") or [], ref["exposure_curve"], ("time",), data.keys()):
        problems.append("exposure")
    return _check("engine_match", "failed" if problems else "passed", problems=problems or None, **params)


def check_ledger(result, initial_cash, version):
    metrics, curve = result["metrics"], result["equity_curve"]
    if not curve:
        return _check("ledger", "failed", reason="empty equity curve")
    final = metrics["final_equity"]
    problems = []
    times = pd.to_datetime([row.get("time") for row in curve], utc=True, errors="coerce")
    if times.hasnans or not times.is_unique or not times.is_monotonic_increasing:
        problems.append("curve_time")
    closes = np.asarray([row.get("equity_close", row.get("equity")) for row in curve], dtype=float)
    if not np.isfinite(closes).all():
        problems.append("curve_values")
    if not _close(curve[-1].get("equity_close", curve[-1].get("equity")), final):
        problems.append("curve_end")
    expected_return = (final / initial_cash - 1) * 100 if initial_cash > 0 else 0.0
    if not _close(metrics.get("total_return_pct"), expected_return, abs_floor=1e-7):
        problems.append("total_return")
    worst = np.array([x.get("equity_worst", x.get("equity")) for x in curve], dtype=float)
    best = np.array([x.get("equity_best", x.get("equity_close", x.get("equity"))) for x in curve], dtype=float)
    if not np.isfinite(worst).all() or not np.isfinite(best).all() or (worst > best).any():
        problems.append("curve_bounds")
    peak = np.maximum.accumulate(best)
    peak = np.where(peak <= 0, np.nan, peak)
    dd = ((worst - peak) / peak)
    dd = dd[~np.isnan(dd)]
    mdd = float(dd.min() * 100) if len(dd) else 0.0
    if not _close(metrics.get("max_drawdown_pct"), mdd, abs_floor=1e-7):
        problems.append("max_drawdown")
    if mdd < 0:
        trough = int(np.nanargmin((worst - peak) / peak))
        start = int(np.argmax(best[:trough + 1] >= peak[trough]))
        recoveries = np.nonzero(best[trough + 1:] >= peak[trough])[0]
        recovered = times[trough + 1 + recoveries[0]] if len(recoveries) else None
        actual_start = pd.to_datetime(metrics.get("max_drawdown_peak_time"), utc=True, errors="coerce")
        actual_trough = pd.to_datetime(metrics.get("max_drawdown_trough_time"), utc=True, errors="coerce")
        value = metrics.get("max_drawdown_recovery_time")
        actual_recovery = pd.to_datetime(value, utc=True, errors="coerce") if value is not None else None
        if (actual_start != times[start] or actual_trough != times[trough] or actual_recovery != recovered
                or not _close(metrics.get("max_drawdown_peak_equity"), peak[trough])
                or not _close(metrics.get("max_drawdown_trough_equity"), worst[trough])):
            problems.append("drawdown_window")
    trades = result.get("trades") or []
    if metrics.get("trade_count") != len(trades):
        problems.append("trade_count")
    pnl = sum(float(t["net_pnl"]) for t in trades)
    if not _close(pnl, final - initial_cash, rel=0, abs_floor=1e-8 * max(1.0, abs(final), initial_cash)):
        problems.append("pnl_sum")
    if version == 2 and metrics.get("fill_count") != len(result.get("fills") or []):
        problems.append("fill_count")
    params = dict(final=final, recomputed_return=expected_return, recomputed_mdd=mdd)
    return _check("ledger", "failed" if problems else "passed", problems=problems or None, **params)


def check_fills(df, trades, slippage, signals=None):
    if not trades:
        return _check("fills", "skipped", reason="no trades")
    index = df.index
    o, h, low, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    position = {str(ts): i for i, ts in enumerate(index)}
    bad = []
    for n, t in enumerate(trades, 1):
        ei, xi = position.get(str(t.get("entry_time"))), position.get(str(t.get("exit_time")))
        if ei is None or xi is None or xi < ei:
            bad.append(n)
            continue
        if not _close(t.get("entry_raw_price", t.get("entry_price")), o[ei], rel=1e-9):
            bad.append(n)
            continue
        reason = t.get("exit_reason")
        raw = t.get("exit_raw_price", t.get("exit_price"))
        if reason == "signal":
            ok = _close(raw, o[xi], rel=1e-9)
        elif reason == "end_of_data":
            ok = _close(t.get("exit_price"), c[xi], rel=1e-9)
        else:   # 止损 / 止盈 / 强平：成交价在当根 [low, high] 内（跳空按开盘价也在区间内）
            ok = low[xi] - 1e-9 * abs(low[xi]) <= float(raw) <= h[xi] + 1e-9 * abs(h[xi])
        if ok and signals is not None and reason in ("stop_loss", "take_profit"):
            targets, stops, takes, _ = signals
            levels = stops if reason == "stop_loss" else takes
            side = {"long": 1, "short": -1}.get(t.get("side"))
            ok = (xi > 0 and side is not None and levels is not None
                  and side == targets.iloc[xi - 1]
                  and t.get("trigger_signal_time") == str(index[xi - 1])
                  and _close(t.get("trigger_level"), levels[xi - 1], rel=1e-9))
        if not ok:
            bad.append(n)
    if bad:
        return _check("fills", "failed", bad=len(bad), first=bad[0], trades=len(trades))
    return _check("fills", "passed", trades=len(trades))


def check_stop_side(df, signals):
    target, stops, takes, _ = signals
    if stops is None and takes is None:
        return _check("stop_side", "skipped", reason="no trigger columns")
    close = df["close"].to_numpy(dtype=float)
    side = target.to_numpy()
    rows = 0
    first = None
    for arr, is_stop in ((stops, True), (takes, False)):
        if arr is None:
            continue
        long_bad = (side == 1) & np.isfinite(arr) & ((arr >= close) if is_stop else (arr <= close))
        short_bad = (side == -1) & np.isfinite(arr) & ((arr <= close) if is_stop else (arr >= close))
        hits = np.flatnonzero(long_bad | short_bad)
        rows += len(hits)
        if len(hits) and first is None:
            first = str(df.index[hits[0]])
    return _check("stop_side", "warning" if rows else "passed", rows=rows or None, first=first)


def _curve_series(curve):
    return [[int(pd.Timestamp(row["time"]).timestamp()) if pd.Timestamp(row["time"]).tzinfo
             else int(pd.Timestamp(row["time"]).tz_localize("UTC").timestamp()),
             row.get("equity_close", row.get("equity"))] for row in curve]


def _sample_expected(values, limit):
    if len(values) <= limit:
        return values
    return [values[int(i * (len(values) / limit))] for i in range(limit - 1)] + [values[-1]]


def _match_points(actual, expected):
    return len(actual) == len(expected) and all(
        len(a) == len(b) == 2 and a[0] == b[0] and _close(a[1], b[1], rel=1e-9)
        for a, b in zip(actual, expected)
    )


def check_display(record, result):
    """Verify the full stored preview against the original result, not just endpoints."""
    from module.modules import run_history

    metrics = result["metrics"]
    problems = []
    curve = result.get("equity_curve", [])
    series = _curve_series(curve)
    expected = _sample_expected(series, run_history._MAX_STORED_EQUITY_SERIES)
    if not _match_points(record.get("equity_series") or [], expected):
        problems.append("equity_series")
    values = _sample_expected([point[1] for point in series], run_history._MAX_STORED_EQUITY)
    preview = record.get("equity") or []
    if len(preview) != len(values) or not all(_close(a, b, rel=1e-9) for a, b in zip(preview, values)):
        problems.append("equity_preview")
    if record.get("series_original_count") != len(curve):
        problems.append("equity_count")
    peak, drawdown = -math.inf, []
    for (stamp, value), row in zip(series, curve):
        peak = max(peak, row.get("equity_best", value))
        if peak > 0:
            drawdown.append([stamp, (row.get("equity_worst", row.get("equity", value)) / peak - 1) * 100])
    expected_dd = _sample_expected(drawdown, run_history._MAX_STORED_EQUITY_SERIES)
    if drawdown:
        worst = min(drawdown, key=lambda point: point[1])
        # Identical minima can tie under roundoff. Require the global minimum
        # at a recorded source time in addition to the regular preview grid.
        actual_dd = record.get("drawdown_series") or []
        preview_times = {point[0] for point in expected_dd}
        extras = [point for point in actual_dd if point[0] not in preview_times]
        valid_extra = (len(extras) == 1 and _close(extras[0][1], worst[1], rel=1e-9)
                       and any(p[0] == extras[0][0] and _close(p[1], worst[1], rel=1e-9) for p in drawdown)
                       if extras else _close(min(p[1] for p in expected_dd), worst[1], rel=1e-9))
        regular = [point for point in actual_dd if point[0] in preview_times]
        if not valid_extra or not _match_points(regular, expected_dd):
            problems.append("drawdown_series")
    stored = record.get("trades") or []
    full = result.get("trades") or []
    if run_history._json_safe(stored) != run_history._json_safe(full[:run_history._MAX_STORED_TRADES]):
        problems.append("trades")
    if run_history._json_safe(record.get("metrics") or {}) != run_history._json_safe(metrics):
        problems.append("metrics")
    return _check("display", "failed" if problems else "passed", problems=problems or None)


# ---------------------------------------------------------------- 入口
def check_input_coverage(prepared, run_output):
    """Spot and perpetual crypto trade continuously. Count absent bars per input leg."""
    from module.modules.data_panel import TIMEFRAME_TO_PANDAS

    index = run_output["data_index"]
    interval = TIMEFRAME_TO_PANDAS.get(prepared.get("timeframe"))
    if interval is None or not len(index):
        return _check("coverage", "skipped")
    expected = 1 + (index[-1] - index[0]) // pd.Timedelta(interval)
    if prepared["route_version"] == 2:
        counts = [frame.reindex(index)["close"].notna().sum() for frame in prepared["data"].values()]
    else:
        counts = [len(index)]
    missing = sum(max(0, expected - int(count)) for count in counts)
    if missing:
        return _check("coverage", "warning", missing=missing)
    return _check("coverage", "passed")


def audit_backtest(prepared, run_output, engine_params, *, strategy_code, funding_map=None, budget_seconds=12.0):
    """对 run_prepared 的结果做二次审核（不含 display，留档建好后再补 check_display）。"""
    from module.modules.code_backtest_core import CodeBacktestCore
    from module.modules.portfolio_backtest_core import PortfolioBacktestCore
    from module.Strategy.strategy_loader import load_strategy_func_from_code

    started = time.time()
    result = run_output["result"]
    version = prepared["route_version"]
    checks = []
    try:
        strategy_func = load_strategy_func_from_code(strategy_code)
    except Exception as e:
        return wrap([_check("lookahead", "skipped", reason=f"{type(e).__name__}"[:80])])

    checks.append(check_lookahead(strategy_func, prepared, budget_seconds))
    funding_map = funding_map if funding_map is not None else run_output.get("funding_map")
    if prepared.get("price_market") == "perpetual":
        # A native replay may estimate funding from mutable local data. A spot price runs without funding.
        policy = "excluded" if prepared.get("funding_policy") == "none" else "estimated"
        checks.append(_check("funding_model", "warning", policy=policy))
    coverage = check_input_coverage(prepared, run_output)
    checks.append(coverage)
    if version == 2:
        engine = PortfolioBacktestCore(strategy_func, **engine_params)
        try:
            checks.append(check_engine_match_v2(
                prepared["data"], result, engine, result.get("raw_weights"),
                funding_on=bool(funding_map), rebalance_threshold=engine.rebalance_threshold))
        except Exception as e:
            checks.append(_check("engine_match", "skipped", reason=f"{type(e).__name__}: {e}"[:160]))
        checks.append(check_ledger(result, engine.initial_cash, 2))
    else:
        df = prepared["df"]
        engine = CodeBacktestCore(strategy_func, **engine_params)
        funding = None
        if funding_map:
            series = funding_map.get(prepared["route_symbols"][0])
            if series is not None:
                funding = pd.Series(series).reindex(df.index).fillna(0.0).to_numpy(dtype=float)
        try:
            signals = _signals_v1(strategy_func, df)
        except Exception as e:
            signals = None
            checks.append(_check("engine_match", "skipped", reason=f"{type(e).__name__}: {e}"[:160]))
        if signals is not None:
            try:
                checks.append(check_engine_match_v1(df, signals, result, engine, funding))
            except Exception as e:
                checks.append(_check("engine_match", "skipped", reason=f"{type(e).__name__}: {e}"[:160]))
            checks.append(check_stop_side(df, signals))
        checks.append(check_ledger(result, engine.initial_cash, 1))
        checks.append(check_fills(df, result.get("trades") or [], engine.slippage, signals))
    audit = wrap(checks)
    audit["seconds"] = round(time.time() - started, 2)
    return audit


def add_check(audit, check):
    audit = dict(audit)
    audit["checks"] = [*audit.get("checks", []), check]
    audit["status"] = overall(audit["checks"])
    return audit
