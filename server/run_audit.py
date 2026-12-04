"""给已经落档的回测补做二次审核（新回测在任务里就审核过了）。

按记录里的策略代码和运行配置，在本机行情上重跑一次同一窗口，再做 module/analysis/result_audit 的全部检查，外加：
- reproduce              重跑结果与留档是否一致（不一致多半是数据更新过，或引擎口径变过）；
- legacy_trigger_timing  策略输出了止损 / 止盈列、却是按旧口径（当根触发价）回测的：旧口径在仓位翻转的那根会拿新仓位的
                         触发价检查旧仓位、按开盘价成交（前视偏差），这类留档结果不可信，需要重跑。
审核结果写回记录的 audit 字段（原地重写同一个文件）。重跑与留档逐笔一致时，另把留档缺的最大回撤起止
（metrics 里的 max_drawdown_*_time / *_equity）补上，其他字段不动。
"""

import gzip
import json
from pathlib import Path
import re
import threading

from module.analysis import result_audit
from module.modules import run_history
from module.modules.backtest_metrics import DRAWDOWN_WINDOW_KEYS
from module.modules.market_data_validation import OHLC_COLUMNS, price_fingerprint
from module.Strategy.backtest_runner import InsufficientKlinesError, clip_input_window, load_for_backtest, run_prepared

from server import market, records
from server.catalog_backtest import prepare_catalog_run

_TRIGGER_RE = re.compile(r"""["'](stop_loss_price|take_profit_price)["']""")
_LOCK = threading.Lock()


def _check(key, status, **params):
    return {"key": key, "status": status, "params": {k: v for k, v in params.items() if v is not None}}


def _stored_trades(record, path):
    if path is not None:
        full = records.record_files(Path(path).resolve(), record).get("trades")
        if full:
            try:
                with gzip.open(full, "rt", encoding="utf-8") as stream:
                    value = json.load(stream)
                if isinstance(value, list):
                    return value
            except (OSError, ValueError):
                pass
    return record.get("trades") or []


def _reproduction_matches(record, fresh, prepared, run, path=None):
    m = record.get("metrics") or {}
    p = record.get("params") or {}
    expected_metrics = run_history._json_safe(fresh["metrics"])
    for key, value in m.items():
        if key not in expected_metrics or key in DRAWDOWN_WINDOW_KEYS and value is None:
            continue
        expected = expected_metrics[key]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if not result_audit._close(value, expected, rel=1e-9):
                return False
        elif value != expected:
            return False
    if any(key not in m for key in ("final_equity", "total_return_pct", "max_drawdown_pct", "trade_count")):
        return False
    if p.get("input_kline_count", p.get("kline_count")) != len(run["data_index"]):
        return False
    saved = _stored_trades(record, path)
    observed = fresh.get("trades") or []
    if len(saved) != m.get("trade_count") or len(saved) != len(observed):
        return False
    for left, right in zip(saved, observed):
        if any(left.get(k) != right.get(k) for k in ("side", "symbol", "entry_time", "exit_time", "exit_reason")):
            return False
        if any(not result_audit._close(left.get(k), right.get(k), rel=1e-9)
               for k in ("entry_price", "exit_price", "net_pnl", "open_fee", "close_fee")):
            return False
    series = record.get("equity_series") or []
    expected = result_audit._sample_expected(result_audit._curve_series(fresh["equity_curve"]),
                                             run_history._MAX_STORED_EQUITY_SERIES)
    if not series or not result_audit._match_points(series, expected):
        return False
    fingerprints = p.get("price_fingerprints") or {}
    index = run["data_index"][:len(fresh["equity_curve"])]
    frames = prepared["data"] if prepared["route_version"] == 2 else {prepared["route_symbols"][0]: prepared["df"]}
    return all(symbol in frames and price_fingerprint(frames[symbol].reindex(index).dropna(
        subset=list(OHLC_COLUMNS), how="all")) == expected_hash for symbol, expected_hash in fingerprints.items())


def audit_record(run_id, folders=(), *, catalog=None):
    """Reproduce with the saved sources, then merge the audit without overwriting other analyses."""
    path = records.path_of(run_id, folders)
    with _LOCK:
        record = run_history.load_run_record(path)
        audit, backfill, extra = _audit(record, path, catalog)

        def update(latest):
            latest["audit"] = audit
            for key, value in backfill.items():
                latest.setdefault("metrics", {}).setdefault(key, value)
            for key, value in extra.items():   # 记录级的补算（目前只有买入持有序列），已有的不覆盖
                if not latest.get(key):
                    latest[key] = value

        run_history.update_run_record(path, update)
    return audit


def _audit(record, path=None, catalog=None):
    """返回 (audit, 可补进留档 metrics 的字段, 可补进留档本身的字段)。"""
    code = record.get("strategy_code") or ""
    p = record.get("params") or {}
    m = record.get("metrics") or {}
    checks = []
    if not code.strip():
        return result_audit.wrap([_check("rerun", "skipped", reason="no strategy code in the record")]), {}, {}
    uses_triggers = bool(_TRIGGER_RE.search(code))
    if uses_triggers and p.get("trigger_timing") != result_audit.TRIGGER_TIMING:
        checks.append(_check("legacy_trigger_timing", "failed"))
    symbols = p.get("route_symbols") or [p.get("symbol")]
    start = str(p.get("requested_start") or p.get("actual_start") or "")[:10]
    end = str(p.get("requested_end") or p.get("actual_end") or "")[:10]
    engine_params = dict(
        initial_cash=float(p.get("initial_cash") or 1000), fee_rate=float(p.get("fee_rate_percent") or 0) / 100,
        slippage=float(p.get("slippage_percent") or 0) / 100,
        leverage=int(p.get("effective_leverage") or p.get("leverage") or 1),
        position_size=float(p["position_size_percent"] if p.get("position_size_percent") is not None else 100) / 100,
    )
    try:
        if p.get("data_binding_version"):
            refs = record.get("data_sources") or []
            pins = [{"dataset_id": item["dataset_id"], "revision": item.get("sha256") or item.get("revision")}
                    for item in refs if item.get("dataset_id")]
            if catalog is None or not pins or not all(pin["revision"] for pin in pins):
                checks.append(_check("rerun", "skipped", reason="catalog revision unavailable"))
                return result_audit.wrap(checks), {}, {}
            prepared = prepare_catalog_run(catalog, code, {"symbol": symbols[0], "timeframe": p.get("timeframe")},
                {"start_ms": p["data_window_start_ms"], "end_ms": p["data_window_end_ms"],
                 "funding": p.get("funding_policy"), "pins": pins})
        else:
            options = {"data_dir": market.FUTURES_DATA_DIR, "price_market": "perpetual"} if m.get("price_market") == "perpetual" else {}
            prepared = load_for_backtest(code, symbols[0], p.get("timeframe") or "4h", start, end,
                                         auto_fetch=False, **options)
            if p.get("actual_start") and (input_end := p.get("input_end") or p.get("actual_end")):
                prepared = clip_input_window(prepared, p["actual_start"], input_end)
        run = run_prepared(prepared, engine_params, min_klines=100)
    except InsufficientKlinesError as e:
        checks.append(_check("rerun", "skipped", reason=f"only {e.kline_count} bars locally"))
        return result_audit.wrap(checks), {}, {}
    except Exception as e:   # 本地缺数据、代码在新引擎下跑不起来等：如实记下
        checks.append(_check("rerun", "failed", reason=f"{type(e).__name__}: {e}"[:200]))
        return result_audit.wrap(checks), {}, {}

    audit = result_audit.audit_backtest(prepared, run, engine_params, strategy_code=code)
    checks.extend(audit["checks"])
    fresh = run["result"]["metrics"]
    same = _reproduction_matches(record, run["result"], prepared, run, path)
    checks.append(_check("reproduce", "passed" if same else "warning",
                         recorded=m.get("total_return_pct"), rerun=fresh.get("total_return_pct"),
                         recorded_trades=m.get("trade_count"), rerun_trades=fresh.get("trade_count")))
    stored = record.get("equity_series") or []
    if stored and not result_audit._close(stored[-1][1], m.get("final_equity")):
        checks.append(_check("display", "failed", problems=["equity_series_end"]))
    elif same and record.get("series_original_count") is not None:
        candidate = {**record, "metrics": {**fresh, **m}}
        checks.append(result_audit.check_display(candidate, run["result"]))
    if not p.get("price_fingerprints"):
        checks.append(_check("provenance", "warning"))
    out = result_audit.wrap(checks)
    out["rerun"] = True
    # Backfill only when the saved preview, metrics and full trade list agree.
    trusted = same and out["status"] != "failed"
    backfill = {k: fresh[k] for k in DRAWDOWN_WINDOW_KEYS if trusted and k in fresh and k not in m}
    # 旧记录没有买入持有序列：重跑和留档逐笔一致时，用这次重跑读入的同一份 K 线在留档的权益时点上补算。
    # 末点还要和留档的 bh_return_pct 对得上（同一口径：首根开盘 → 各点收盘），对不上就不补。
    extra = {}
    if trusted and stored and not record.get("benchmark_series"):
        bench = market.hold_series(prepared, [point[0] for point in stored], engine_params["initial_cash"])
        last = bench[-1][1] if bench else None
        bh = record.get("bh_return_pct")
        if last is not None and (bh is None or result_audit._close(last, engine_params["initial_cash"] * (1 + bh / 100), rel=1e-9)):
            extra["benchmark_series"] = bench
    return out, backfill, extra
