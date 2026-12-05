"""本地行情数据：数据集概况（数据页）+ K 线（报告图）。"""

import glob
import json
import os

import numpy as np
import pandas as pd

from module.modules.data_panel import DEFAULT_DATA_DIR, TIMEFRAME_TO_PANDAS, load_symbol_kline
from module.modules.Load_real_kline import normalize_symbol
from module.modules.market_data_validation import price_fingerprint

FUTURES_DATA_DIR = os.path.join("cryptocurrency_data", "futures_kline_data")
_OVERVIEW_CACHE: dict = {}   # path -> (mtime, size, item)

# 报告图最多画这么多根：超出时按时间均匀抽样（1m/5m 长区间会有上百万根）
MAX_BARS = 60000


def _scan_file(path: str, market: str) -> dict:
    sym = os.path.basename(path).split("_")[0]
    st = os.stat(path)
    hit = _OVERVIEW_CACHE.get(path)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    first = last = None
    try:
        with open(path, "rb") as fh:
            fh.readline()
            first_line = fh.readline().decode("utf-8", "ignore")
            fh.seek(max(0, st.st_size - 4096))
            tail = fh.read().decode("utf-8", "ignore").strip().splitlines()
        first = int(float(first_line.split(",")[0])) // 1000 if first_line else None
        last = int(float(tail[-1].split(",")[0])) // 1000 if tail else None
    except (OSError, ValueError, IndexError):
        pass
    holes = None
    integ = os.path.join(os.path.dirname(path), ".integrity", f"{sym}.json")
    if os.path.exists(integ):
        try:
            with open(integ, encoding="utf-8") as fh:
                holes = len(json.load(fh).get("known_holes") or [])
        except (OSError, ValueError):
            holes = None
    item = {"symbol": sym, "market": market, "size": st.st_size, "first": first, "last": last, "known_holes": holes}
    _OVERVIEW_CACHE[path] = (st.st_mtime, st.st_size, item)
    return item


def datasets() -> list:
    out = []
    for market, folder in (("spot", DEFAULT_DATA_DIR), ("futures", FUTURES_DATA_DIR)):
        for path in sorted(glob.glob(os.path.join(folder, "*_1MIN_data.csv"))):
            try:
                out.append(_scan_file(path, market))
            except OSError:
                continue
    return out


def klines(symbol: str, timeframe: str, start: str | None, end: str | None, market: str = "spot") -> dict:
    """本地 K 线（不触发下载）。与回测引擎同一加载路径，口径一致。"""
    if timeframe not in TIMEFRAME_TO_PANDAS:
        raise ValueError(f"不支持的周期：{timeframe}")
    symbol = normalize_symbol(symbol)
    data_dir = FUTURES_DATA_DIR if market == "futures" else DEFAULT_DATA_DIR
    df = load_symbol_kline(symbol, timeframe, data_dir=data_dir, auto_fetch=False)
    if start:
        df = df[df.index >= pd.to_datetime(start, utc=True).tz_localize(None)]
    if end:
        df = df[df.index <= pd.to_datetime(end, utc=True).tz_localize(None)]
    revision = price_fingerprint(df)
    step = -(-len(df) // MAX_BARS) if len(df) > MAX_BARS else 1
    if step > 1:
        # 合并相邻 step 根（不是隔根抽样）：高低点不会被抽丢
        grp = np.arange(len(df)) // step
        sampled = df.groupby(grp).agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        sampled.index = df.index[::step][: len(sampled)]
    else:
        sampled = df
    # pandas 3 的时间分辨率不一定是 ns：用时间差除以 1 秒，不依赖底层单位
    ts = ((sampled.index - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).tolist()
    cols = [sampled[c].tolist() for c in ("open", "high", "low", "close", "volume")]
    bars = [[t, o, h, lo, c, v] for t, o, h, lo, c, v in zip(ts, *cols)]
    return {"symbol": symbol, "timeframe": timeframe, "market": market, "sampled_every": step,
            "fields": ["t", "o", "h", "l", "c", "v"], "bars": bars, "price_fingerprint": revision,
            "input_bar_count": len(df)}


def hold_series(prepared: dict, times: list, initial_cash: float) -> list:
    """同区间买入持有的权益序列，和权益序列逐点对齐：[[unix 秒, 权益 | None], ...]。

    每个时点 = 初始资金 × 各标的「本根收盘 / 首根开盘」的等权平均，首根 = times[0] 所在那根。
    口径与 bh_return_pct（首根开盘 → 末根收盘）一致，末点正好等于 初始资金 × (1 + bh%)。
    用的是回测引擎这次实际读入的 K 线（prepared），不是之后再读一遍本地文件，所以不会和这次回测错位。
    某个时点有标的缺价时该点记 None，长度始终和 times 相同（降采样时两条序列取同样的下标）。"""
    if not times or not initial_cash:
        return []
    frames = list(prepared["data"].values()) if prepared.get("route_version") == 2 else [prepared["df"]]
    first = int(times[0])
    columns = []
    for frame in frames:
        index = frame.index
        if index.tz is not None:
            index = index.tz_convert("UTC").tz_localize(None)
        seconds = index.as_unit("ns").asi8 // 1_000_000_000
        opens = frame["open"].to_numpy(dtype=float)
        closes = frame["close"].to_numpy(dtype=float)
        at = np.flatnonzero(seconds >= first)
        if not len(at) or int(seconds[at[0]]) != first or not np.isfinite(opens[at[0]]) or opens[at[0]] <= 0:
            return []
        base = opens[at[0]]
        columns.append({int(t): c / base for t, c in zip(seconds[at], closes[at]) if np.isfinite(c)})
    out = []
    for t in times:
        values = [column.get(int(t)) for column in columns]
        out.append([int(t), float(initial_cash) * sum(values) / len(values) if all(v is not None for v in values) else None])
    return out
