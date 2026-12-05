"""Canonical price, exposure, and attribution data shared by both report sources."""
import gzip
import json
import math
import re

import numpy as np
import pandas as pd

from module.modules.run_history import _downsample

VERSION = "qtbs-portfolio-v1"
POINTS = 1800
SYMBOL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,47}$")


def read_portfolio(path):
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        return json.load(stream)


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _points(rows, label, start, end, *, positive=False):
    if not isinstance(rows, list):
        raise ValueError(f"{label} must be an array of [Unix seconds, value]")
    prev = None
    for row in rows:
        if (not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int
                or not start <= row[0] <= end or prev is not None and row[0] <= prev
                or not _num(row[1]) or positive and row[1] <= 0):
            raise ValueError(f"{label} contains invalid values, duplicate, unordered, or out-of-window timestamps")
        prev = row[0]
    return rows


def _sample_times(times):
    return set(_downsample(sorted(times), POINTS))


def summarize_portfolio(payload, equity, params):
    """Validate original series, then use full, synchronous returns for pairwise statistics."""
    if not isinstance(payload, dict) or payload.get("version") != VERSION:
        raise ValueError(f"portfolio version must be {VERSION}")
    if not equity:
        raise ValueError("portfolio needs a dated equity curve")
    start, end = equity[0][0], equity[-1][0]
    interval = payload.get("interval_seconds")
    if type(interval) is not int or interval <= 0:
        raise ValueError("portfolio.interval_seconds must be a positive integer")
    timeframe = params.get("timeframe")
    if isinstance(timeframe, str) and re.fullmatch(r"[1-9]\d*[smhdw]", timeframe):
        if int(pd.Timedelta(timeframe.replace("m", "min")).total_seconds()) != interval:
            raise ValueError("portfolio.interval_seconds conflicts with params.timeframe")
    assets = payload.get("assets")
    if not isinstance(assets, dict) or not assets or any(not SYMBOL.fullmatch(s) for s in assets):
        raise ValueError("portfolio.assets must map unique instrument identifiers to data")
    declared = params.get("route_symbols")
    if declared is not None and (not isinstance(declared, list) or declared != list(assets)):
        raise ValueError("params.route_symbols must match the portfolio asset order")

    for s, asset in assets.items():
        if not isinstance(asset, dict):
            raise ValueError(f"assets.{s} must be an object")
        _points(asset.get("close", []), f"assets.{s}.close", start, end, positive=True)
        _points(asset.get("exposure_pct", []), f"assets.{s}.exposure_pct", start, end)
        if any((t - start) % interval for key in ("close", "exposure_pct") for t, _ in asset.get(key, [])):
            raise ValueError(f"assets.{s} observations are off the declared period grid")

    factors = payload.get("factors", [])
    if not isinstance(factors, list) or any(not isinstance(f, dict)
        or not isinstance(f.get("name"), str) or not f["name"].strip()
        or (f.get("description") is not None and not isinstance(f["description"], str))
        or (f.get("weight") is not None and not _num(f["weight"])) for f in factors):
        raise ValueError("portfolio.factors must describe named factors with optional numeric weights")
    if len({f["name"] for f in factors}) != len(factors):
        raise ValueError("portfolio.factors contains duplicate names")

    pnl = payload.get("net_pnl")
    if pnl is not None:
        if not isinstance(pnl, dict) or pnl.keys() != assets.keys() or not all(_num(v) for v in pnl.values()):
            raise ValueError("portfolio.net_pnl must provide a finite value for every asset")
        initial = params.get("initial_cash")
        if (params.get("return_basis") != "simple_no_flows" or not _num(initial) or initial <= 0
                or not math.isclose(sum(pnl.values()), equity[-1][1] - initial, rel_tol=1e-8,
                                    abs_tol=1e-8 * max(1.0, initial, abs(equity[-1][1])))):
            raise ValueError("portfolio.net_pnl does not reconcile to account equity with no external cash flows")

    benchmark = _points(payload.get("benchmark_equity", []), "portfolio.benchmark_equity", start, end)
    if benchmark:
        initial = params.get("initial_cash")
        reported = payload.get("benchmark_return_pct")
        if (benchmark[0][0] != start or benchmark[-1][0] != end or not _num(initial) or initial <= 0
                or not _num(reported) or not math.isclose((benchmark[-1][1] / initial - 1) * 100, reported,
                                                          rel_tol=1e-8, abs_tol=1e-8)):
            raise ValueError("portfolio benchmark endpoints or return conflict with account parameters")

    closes = {s: pd.Series(dict(a.get("close", [])), dtype=float) for s, a in assets.items()}
    # Different listing spans and missing observations stay missing. A return
    # never bridges a gap, even if both instruments are missing the same bar.
    frame = pd.DataFrame(closes).sort_index()
    returns = frame.pct_change(fill_method=None).where(frame.index.to_series().diff().eq(interval), axis=0)
    returns = returns.where(np.isfinite(returns))
    coeff = returns.corr(min_periods=3)
    observed = returns.notna().astype(np.int64)
    counts = observed.T @ observed
    relationships = [[{"n": int(counts.loc[a, b]), "r": float(coeff.loc[a, b]) if math.isfinite(coeff.loc[a, b]) else None}
                      for b in assets] for a in assets]
    price_times = _sample_times(frame.index.tolist())
    exposure_times = _sample_times({t for a in assets.values() for t, _ in a.get("exposure_pct", [])})
    return {
        "version": VERSION, "interval_seconds": interval, "start": start, "end": end,
        "assets": {s: {
            "close": [row for row in a.get("close", []) if row[0] in price_times],
            "close_points": len(a.get("close", [])),
            "exposure_pct": [row for row in a.get("exposure_pct", []) if row[0] in exposure_times],
        } for s, a in assets.items()},
        "factors": [{k: f[k] for k in ("name", "description", "weight") if k in f} for f in factors],
        "net_pnl": pnl, "relationships": relationships,
        "benchmark_equity": _downsample(benchmark, POINTS),
        "benchmark_return_pct": payload.get("benchmark_return_pct") if benchmark else None,
    }


def from_engine(prepared, run, params, benchmark_return):
    result = run["result"]
    index = run["data_index"][:run["equity_count"]]
    frames = prepared["data"] if run["route_version"] == 2 else {run["route_symbols"][0]: prepared["df"]}
    ticks = ((index - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).to_numpy()
    interval = int(pd.Timedelta(params["timeframe"].replace("m", "min")) / pd.Timedelta(seconds=1))
    exposures = result.get("exposure_curve") or []
    if exposures and (len(exposures) != len(ticks) or
                      not pd.DatetimeIndex(pd.to_datetime([r["time"] for r in exposures])).equals(index)):
        raise ValueError("portfolio exposures are out of sync with the engine's equity timestamps")
    assets, basis = {}, []
    for symbol in run["route_symbols"]:
        data = frames[symbol].reindex(index)
        closes = data["close"]
        assets[symbol] = {
            "close": [[int(t), float(v)] for t, v in zip(ticks, closes) if math.isfinite(v)],
            "exposure_pct": [[int(t), float(row[symbol] * 100)] for t, row in zip(ticks, exposures) if row[symbol] is not None],
        }
        if benchmark_return is not None and len(closes) and closes.notna().all():
            basis.append(closes.to_numpy() / float(data["open"].iloc[0]))
    payload = {"version": VERSION, "interval_seconds": interval, "assets": assets}
    if basis and len(basis) == len(assets):
        values = np.mean(basis, axis=0) * params["initial_cash"]
        payload["benchmark_equity"] = [[int(t), float(v)] for t, v in zip(ticks, values)]
        payload["benchmark_return_pct"] = benchmark_return
    if run["route_version"] == 2:
        pnl = dict.fromkeys(assets, 0.0)
        for episode in result["trades"]:
            pnl[episode["symbol"]] += episode["net_pnl"]
        payload["net_pnl"] = pnl
    return payload


def check_catalog_prices(catalog, payload, portfolio, params, data_sources):
    """Independently read exact pinned inputs and match every delivered closing observation."""
    from server.catalog_backtest import pin_inputs, read_catalog_panel

    timeframe = params.get("timeframe")
    if not isinstance(timeframe, str) or not data_sources or any(
        not isinstance(ref, dict) or not ref.get("dataset_id") or not (ref.get("revision") or ref.get("sha256"))
        for ref in data_sources
    ):
        raise ValueError("catalog_close requires timeframe and exact catalog dataset revisions")
    pins = pin_inputs(catalog, data_sources)
    start, end = portfolio["start"], portfolio["end"] + portfolio["interval_seconds"]
    panels, _, _ = read_catalog_panel(catalog, list(payload["assets"]), timeframe,
                                      {"start_ms": start * 1000, "end_ms": end * 1000, "pins": pins})
    for symbol, frame in panels.items():
        original = payload["assets"][symbol].get("close", [])
        times = (frame.index.as_unit("ns").asi8 // 1_000_000_000).tolist()
        values = frame["close"].to_numpy()
        if (len(original) != len(times) or any(t != expected or not math.isclose(v, value, rel_tol=1e-10, abs_tol=1e-12)
                for (t, v), expected, value in zip(original, times, values))):
            raise ValueError(f"{symbol}: delivered closes disagree with the exact catalog data")
