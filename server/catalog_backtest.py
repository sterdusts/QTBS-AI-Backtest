"""Prepare engine input from explicitly pinned catalog entries without downloading."""
from dataclasses import replace

import numpy as np
import pandas as pd

from module.Strategy.backtest_runner import resolve_strategy_route
from module.modules.market_data_validation import validate_backtest_frame
from server.data_catalog import DatasetKey, interval_ms

OHLCV = ("open", "high", "low", "close", "volume")
AGGREGATIONS = {
    "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
    "quote_volume": "sum", "trade_count": "sum", "taker_buy_base_volume": "sum",
    "taker_buy_quote_volume": "sum", "close_time": "last",
}


def _revision(item):
    return item.get("sha256") or item.get("revision")


def pin_inputs(catalog, requested):
    """Resolve identifiers and capture their current versions before a job is queued."""
    inventory = {item["id"]: item for item in catalog.datasets()}
    ids = [item["dataset_id"] for item in requested]
    if len(ids) != len(set(ids)):
        raise ValueError("回测输入中有重复的数据编号。")
    pins = []
    for ref in requested:
        dataset_id = ref["dataset_id"]
        item = inventory.get(dataset_id)
        if not item or item["state"] != "ready":
            raise ValueError(f"数据不可用：{dataset_id}")
        version = _revision(item)
        for field in ("sha256", "revision"):
            expected = ref.get(field)
            if expected is not None and item.get(field) != expected:
                raise ValueError(f"数据版本不匹配：{dataset_id}")
        if item["key"]["kind"] != "kline" or not item.get("regular"):
            raise ValueError(f"内置引擎需要规则时间网格上的成交 K 线：{dataset_id}")
        pins.append({"dataset_id": dataset_id, "revision": version})
    return pins


def _read_part(catalog, item, spans, target_step):
    source_step = interval_ms(item["key"]["interval"])
    data = catalog.normalized_frame(item, spans[0][0], spans[-1][1])
    missing = [name for name in OHLCV if name not in data]
    if missing:
        raise ValueError(f"{item['id']} 缺少 OHLCV 映射：{', '.join(missing)}")
    for column in (k for k in AGGREGATIONS if k in data and k != "close_time"):
        data[column] = pd.to_numeric(data[column], errors="raise")
    selected = []
    for start, end in spans:
        section = data[data.timestamp.ge(start) & data.timestamp.lt(end)]
        expected = np.arange(start, end, source_step, dtype=np.int64)
        if not np.array_equal(section.timestamp.to_numpy(), expected):
            raise ValueError(f"{item['id']} 时间点重复、错位或有缺口。")
        prices = section.set_index(pd.to_datetime(section.timestamp, unit="ms"))[list(OHLCV)]
        validate_backtest_frame(prices)
        volume = prices.volume.to_numpy(dtype=float)
        if not np.isfinite(volume).all() or (volume < 0).any():
            raise ValueError(f"{item['id']} 成交量存在缺失、无穷值或负数。")
        if source_step != target_step:
            operations = {k: operation for k, operation in AGGREGATIONS.items() if k in section}
            section = section.groupby(section.timestamp // target_step * target_step).agg(operations).reset_index()
        selected.append(section)
    return pd.concat(selected, ignore_index=True)


def read_catalog_panel(catalog, symbols, timeframe, binding):
    step = interval_ms(timeframe)
    start, end = binding["start_ms"], binding["end_ms"]
    if not step or start % step or end % step:
        raise ValueError("回测区间需要对齐到策略周期的 UTC 边界。")
    inventory = {item["id"]: item for item in catalog.datasets()}
    sources = {}
    for ref in binding["pins"]:
        item = inventory.get(ref["dataset_id"])
        if not item or item["state"] != "ready" or _revision(item) != ref["revision"]:
            raise ValueError(f"数据在启动前已改变或不可用：{ref['dataset_id']}")
        sources[item["id"]] = item

    selected_symbols = {item["key"]["symbol"] for item in sources.values()}
    if set(symbols) != selected_symbols:
        raise ValueError(f"数据标的需与策略路由一致：{', '.join(symbols)}。")
    markets = {item["key"]["market"] for item in sources.values()}
    if len(markets) != 1 or not markets.issubset({"spot", "perpetual"}):
        raise ValueError("内置回测使用同一市场类型的现货或线性永续 K 线。")
    market_type = markets.pop()
    panels, used = {}, []
    for symbol in symbols:
        items = [item for item in sources.values() if item["key"]["symbol"] == symbol]
        logical_keys = {replace(DatasetKey.from_obj(item["key"]), interval=timeframe) for item in items}
        if len(logical_keys) != 1:
            raise ValueError(f"{symbol} 的来源或数据口径不同，请明确选择一种。")
        query = catalog.resolve(logical_keys.pop(), start, end, dataset_ids={item["id"] for item in items})
        if query["status"] != "complete":
            raise ValueError(f"{symbol} 缺少目标时间窗的已核覆盖：{query['missing'][:4]}")
        frames = []
        for part in query["parts"]:
            item = sources[part["dataset_id"]]
            frames.append(_read_part(catalog, item, part["ranges"], step))
            used.append({
                "dataset_id": item["id"], "symbol": symbol, "kind": "kline", "interval": item["key"]["interval"],
                "engine_interval": timeframe, "sha256": item.get("sha256"), "revision": item.get("revision"),
                "mutable": item["mutable"], "ranges": part["ranges"],
            })
        frame = pd.concat(frames, ignore_index=True).sort_values("timestamp")
        if not np.array_equal(frame.timestamp.to_numpy(), np.arange(start, end, step, dtype=np.int64)):
            raise ValueError(f"{symbol} 的合并时间轴与目标窗口不一致。")
        stamps = pd.to_datetime(frame.pop("timestamp"), unit="ms", utc=True)
        frame.index = pd.DatetimeIndex(stamps).tz_localize(None)
        for name in OHLCV:
            frame[name] = pd.to_numeric(frame[name], errors="raise")
        validate_backtest_frame(frame)
        panels[symbol] = frame

    return panels, used, market_type


def prepare_catalog_run(catalog, code, cfg, binding):
    route_version, symbols = resolve_strategy_route(code, cfg["symbol"])
    timeframe = cfg["timeframe"]
    panels, used, market_type = read_catalog_panel(catalog, symbols, timeframe, binding)
    if market_type == "perpetual" and binding.get("funding") != "none":
        raise ValueError("此入口的永续价格回放需明确传入 funding=none。需要资金费结算时可提交外部回测报告。")
    return {
        "route_version": route_version, "route_symbols": symbols, "strategy_code": code,
        "timeframe": timeframe, "display_symbol": " + ".join(symbols), "price_market": market_type,
        "data": panels if route_version == 2 else None, "df": panels[symbols[0]] if route_version == 1 else None,
        "data_sources": used, "funding_policy": "none" if market_type == "perpetual" else "spot",
    }
