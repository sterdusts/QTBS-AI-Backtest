"""Run three strategy-development checks through QTBS's public local HTTP tool.

Use two separate processes with the same output directory:
  python validation/agent_portfolio_smoke.py --output <directory> --serve
  python validation/agent_portfolio_smoke.py --output <directory>
The service uses isolated state. Exchange CSVs are only read, and API downloads are unnecessary.
"""
import argparse
import copy
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import statistics
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

START = "2024-01-15T00:00:00Z"
END = "2024-02-15T00:00:00Z"
FIRST = int(pd.Timestamp(START).timestamp())
END_SEC = int(pd.Timestamp(END).timestamp())
STEP = 4 * 3600
CASH = 100_000
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
MULTIFACTOR = '''
import pandas as pd
CONTRACT_VERSION = 2
SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]

def generate_signals(data):
    price = pd.DataFrame({s: data[s]["close"] for s in SYMBOLS})
    volume = pd.DataFrame({s: data[s]["volume"] for s in SYMBOLS})
    momentum = price.pct_change(12).rank(axis=1, pct=True)
    low_vol = -price.pct_change().rolling(18).std()
    activity = volume.div(volume.rolling(24).mean())
    score = 0.5 * momentum + 0.3 * low_vol.rank(axis=1, pct=True) + 0.2 * activity.rank(axis=1, pct=True)
    top_two = score.rank(axis=1, ascending=False, method="first") <= 2
    return top_two.astype(float) * 0.4
'''
FACTORS = [
    {"name": "48h momentum", "weight": .5, "description": "Cross-sectional 12-bar closing return rank"},
    {"name": "72h low volatility", "weight": .3, "description": "Rank of negative trailing close-return volatility"},
    {"name": "96h relative volume", "weight": .2, "description": "Rank of volume divided by its trailing mean"},
]
HEDGE = '''
import pandas as pd
import numpy as np
CONTRACT_VERSION = 2
SYMBOLS = ["BTCUSDT", "ETHUSDT"]

def generate_signals(data):
    btc, eth = [data[s]["close"] for s in SYMBOLS]
    r0, r1 = btc.pct_change(), eth.pct_change()
    beta = r0.rolling(24).cov(r1).div(r1.rolling(24).var()).clip(0.2, 1.4)
    active = beta.notna() & (btc / eth > (btc / eth).rolling(24).mean())
    return pd.DataFrame({"BTCUSDT": np.where(active, 0.35, 0),
                         "ETHUSDT": np.where(active, -0.35 * beta, 0)}, index=btc.index)
'''


def client(port):
    root = f"http://127.0.0.1:{port}"

    def request(route, body=None, *, error=None):
        req = Request(root + route, data=None if body is None else json.dumps(body).encode(),
                      headers={"x-qtbs": "1", "Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=120) as stream:
                result = json.load(stream)
        except HTTPError as exc:
            message = exc.read().decode()
            assert error == exc.code, (route, exc.code, message)
            return json.loads(message)
        assert error is None, (route, "unexpected success", result)
        return result

    return request


def import_bars(request, output, market, symbol):
    """Read only the necessary native history, aggregate to one shared 4h fixture, register managed."""
    folder = "futures_kline_data" if market == "perpetual" else "kline_data"
    source = ROOT / "cryptocurrency_data" / folder / f"{symbol}_1MIN_data.csv"
    names = ("open", "high", "low", "close", "volume")
    parts = []
    for chunk in pd.read_csv(source, usecols=["open_time", *names], chunksize=400_000):
        block = chunk[chunk.open_time.between(FIRST * 1000, END_SEC * 1000 - 1)]
        if not block.empty:
            parts.append(block)
        if chunk.open_time.max() >= END_SEC * 1000:
            break
    raw = pd.concat(parts, ignore_index=True)
    expected = np.arange(FIRST * 1000, END_SEC * 1000, 60_000, dtype=np.int64)
    assert np.array_equal(raw.open_time.to_numpy(), expected), (market, symbol, len(raw), len(expected))
    data = raw.groupby(raw.open_time // (STEP * 1000) * (STEP * 1000)).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"))
    path = output / f"{market}-{symbol}-4h.csv"
    data.to_csv(path)
    response = request("/api/data/datasets", {
        "version": "qtbs-data-v1", "venue": "binance", "market": market, "symbol": symbol,
        "kind": "kline", "interval": "4h", "variant": "exchange",
        "path": str(path), "storage": "managed", "format": "csv", "source": "Local Binance USDⓈ research archive",
        "timestamp": {"column": "open_time", "unit": "ms"},
        "columns": {name: name for name in names}, "regular": True,
        "provenance": {"native_file": str(source), "time_semantics": "UTC bar open"},
    })
    resolved = request("/api/data/resolve", {"venue": "binance", "market": market, "symbol": symbol,
        "kind": "kline", "interval": "4h", "variant": "exchange", "start": START, "end": END})
    assert resolved["status"] == "complete", resolved
    assert any(p["dataset_id"] == response["id"] for p in resolved["parts"]), resolved
    return data, {"dataset_id": response["id"], "sha256": response["sha256"]}


def run_qtbs(request, title, code, refs, *, funding=None, factors=()):
    data = {"start": START, "end": END, "inputs": refs}
    if funding is not None:
        data["funding"] = funding
    job = request("/api/agent/backtests", {
        "title": title, "code": code, "factors": list(factors),
        "cfg": {"symbol": "BTCUSDT", "timeframe": "4h", "initial_cash": CASH,
                "fee_rate_percent": .05, "slippage_percent": .02},
        "data": data,
    })
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        job = request(job["job_url"])
        if job["status"] in ("error", "cancelled"):
            raise AssertionError(job)
        if job["status"] == "done":
            break
        if job.get("run_api_url"):
            # Robustness can still be running. The primary, audited report is already published.
            break
        time.sleep(.5)
    detail = request(job["run_api_url"])
    assert detail["params"]["kline_count"] == (END_SEC - FIRST) // STEP
    assert next(c for c in detail["audit"]["checks"] if c["key"] == "engine_match")["status"] == "passed"
    assert detail["metrics"]["trade_count"] > 0 and detail["metrics"]["fill_count"] > 0
    assert detail["portfolio"]["relationships"][0][1]["n"] == (END_SEC - FIRST) // STEP - 1
    return job["report_url"], detail


def independent_portfolio(frames):
    """Independent cash-and-holdings simulator. Only previous completed closes drive weights."""
    opening = pd.DataFrame({s: frames[s].open for s in SYMBOLS})
    close = pd.DataFrame({s: frames[s].close for s in SYMBOLS})
    m = close.pct_change(12)
    vol = close.pct_change().rolling(18).std()
    score = (1 / vol).where(m > 0, 0).replace([np.inf, -np.inf], 0)
    w = score.div(score.sum(axis=1), axis=0).fillna(0) * .82
    times = [int(value) // 1000 for value in close.index]
    quantity = dict.fromkeys(SYMBOLS, 0.)
    cash_flow = dict.fromkeys(SYMBOLS, 0.)
    cash = CASH
    portfolio = {
        "version": "qtbs-portfolio-v1", "interval_seconds": STEP,
        "assets": {s: {"close": [[t, price] for t, price in zip(times, close[s])], "exposure_pct": []} for s in SYMBOLS},
        "factors": [{"name": "Positive 48h momentum", "description": "Assets with a nonpositive return receive zero allocation"},
                    {"name": "Inverse 72h volatility", "description": "Allocates 82% gross across eligible assets"}],
    }
    equity, fills = [], []
    for i, t in enumerate(times):
        if i and i % 6 == 0:
            target = {s: equity[-1][1] * w.iloc[i-1][s] / opening.iloc[i][s] for s in SYMBOLS}
            for s in sorted(SYMBOLS, key=lambda s: target[s] - quantity[s]):
                delta = target[s] - quantity[s]
                if abs(delta) < 1e-12:
                    continue
                price = float(opening.iloc[i][s])
                fee = abs(delta) * price * .0005
                flow = -(delta * price) - fee
                cash += flow
                cash_flow[s] += flow
                quantity[s] += delta
                fills.append({"symbol": s, "time": t, "side": "buy" if delta > 0 else "sell",
                              "qty": abs(delta), "price": price, "raw_price": price, "fee": fee})
        marked = {s: float(quantity[s] * close.iloc[i][s]) for s in SYMBOLS}
        net = float(cash + sum(marked.values()))
        equity.append([t, net])
        for s in SYMBOLS:
            portfolio["assets"][s]["exposure_pct"].append([t, marked[s] / net * 100])
    portfolio["net_pnl"] = {s: cash_flow[s] + marked[s] for s in SYMBOLS}
    values = np.array([point[1] for point in equity])
    expected_drawdown = float(np.min(values / np.maximum.accumulate(values) - 1) * 100)
    return equity, fills, portfolio, expected_drawdown


def publish_independent(request, output, frames, refs):
    equity, fills, portfolio, dd = independent_portfolio(frames)
    folder = output / "independent"
    folder.mkdir(exist_ok=True)
    report_file = folder / "result.json"
    portfolio_file = folder / "portfolio.json.gz"
    with gzip.open(portfolio_file, "wt", encoding="utf-8") as stream:
        json.dump(portfolio, stream, allow_nan=False)
    (folder / "fills.json").write_text(json.dumps(fills), encoding="utf-8")
    report = {
        "record_version": "qtbs-report-v1", "title": "外部验收 · BTC ETH SOL 动态组合",
        "params": {"route_symbols": list(SYMBOLS), "currency": "USDT", "timeframe": "4h",
                   "initial_cash": CASH, "return_basis": "simple_no_flows", "drawdown_basis": "close",
                   "price_basis": "catalog_close", "fee_rate_percent": .05, "slippage_percent": 0},
        "metrics": {"final_equity": equity[-1][1], "total_return_pct": (equity[-1][1] / CASH - 1) * 100,
                    "max_drawdown_pct": dd, "fill_count": len(fills)},
        "equity_series": equity, "data_sources": refs,
        "artifacts": {"portfolio": portfolio_file.name, "fills": "fills.json"},
        "summary": "独立现金和持仓账。每 24 小时依据上一根已完成 K 线调仓，费用按成交金额的万分之五。",
    }
    report_file.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    original = request("/api/agent/reports", {"path": str(report_file)})
    detail = request(original["report_api_url"])
    assert detail["external_validation"]["status"] == "consistent", detail.get("import_issues")
    assert set(detail["external_validation"]["checks"]) >= {"equity", "return", "drawdown", "portfolio", "fills", "catalog_prices"}
    assert abs(detail["metrics"]["max_drawdown_pct"] - dd) < 1e-10
    assert len(detail["fills"]) == len(fills)
    closes = [frames[s].close.to_numpy() for s in SYMBOLS[:2]]
    correlation = statistics.correlation(*[(c[1:] / c[:-1] - 1).tolist() for c in closes])
    assert abs(detail["portfolio"]["relationships"][0][1]["r"] - correlation) < 1e-10
    assert abs(sum(detail["portfolio"]["net_pnl"].values()) - (equity[-1][1] - CASH)) < 1e-6

    bad_file = folder / "invalid.json"
    forged = copy.deepcopy(report)
    forged["metrics"]["max_drawdown_pct"] = dd - 7
    bad_file.write_text(json.dumps(forged), encoding="utf-8")
    assert "回撤" in request("/api/agent/reports", {"path": str(bad_file)}, error=400)["detail"]
    forged = copy.deepcopy(report)
    forged_portfolio = copy.deepcopy(portfolio)
    forged_portfolio["assets"]["BTCUSDT"]["close"][30][1] *= 1.01
    del forged["artifacts"]["portfolio"]
    forged["portfolio"] = forged_portfolio
    bad_file.write_text(json.dumps(forged), encoding="utf-8")
    assert "BTCUSDT" in request("/api/agent/reports", {"path": str(bad_file)}, error=400)["detail"]

    tamper_dir = output / "tamper"
    tamper_dir.mkdir(exist_ok=True)
    tamper = copy.deepcopy(report)
    tamper["title"] = "隔离验收 · 附件变更反例"
    tamper["artifacts"] = {}
    tamper["metrics"].pop("fill_count")
    tamper["portfolio"] = portfolio
    target = tamper_dir / "manifest.json"
    target.write_text(json.dumps(tamper, ensure_ascii=False), encoding="utf-8")
    stale = request("/api/agent/reports", {"path": str(target)})
    tamper["summary"] = "changed after publication"
    target.write_text(json.dumps(tamper, ensure_ascii=False), encoding="utf-8")
    warning = request(stale["report_api_url"])
    assert warning["external_validation"]["status"] == "failed" and not warning["equity_series"]
    request("/api/library/sources/" + stale["source_id"], body=None)  # Existing reference still resolves for inspection.
    return original["report_url"], detail


def result_summary(link, detail):
    relation = detail["portfolio"]["relationships"][0][1]
    return {"title": detail["title"], "report_url": link, "bars": detail["portfolio"]["assets"]["BTCUSDT"]["close_points"],
            "assets": list(detail["portfolio"]["assets"]), "first_pair_correlation": relation,
            "total_return_pct": detail["metrics"]["total_return_pct"],
            "max_drawdown_pct": detail["metrics"]["max_drawdown_pct"], "fills": detail["metrics"].get("fill_count"),
            "audit": (detail.get("audit") or detail.get("external_validation"))["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=17863)
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if args.serve:
        import uvicorn
        from module.modules import run_history
        from server.app import create_app

        run_history.RUN_HISTORY_DIR = str(folder / "runs")
        app = create_app(start_background=False, library_path=folder / "library.json", data_root=folder / "catalog")
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
        return

    request = client(args.port)
    routes = request("/api/agent")
    assert routes["reports"]["portfolio_format"] == "qtbs-portfolio-v1"
    datasets, prices = {}, {}
    for market, symbols in (("spot", SYMBOLS), ("perpetual", SYMBOLS[:2])):
        datasets[market] = []
        for symbol in symbols:
            frame, ref = import_bars(request, folder, market, symbol)
            datasets[market].append(ref)
            if market == "spot":
                prices[symbol] = frame
            print(f"Reused {market} {symbol}: {len(frame)} complete bars", flush=True)

    primary = run_qtbs(request, "外部验收 · 三因子选币", MULTIFACTOR, datasets["spot"], factors=FACTORS)
    hedge = run_qtbs(request, "外部验收 · BTC ETH 动态对冲", HEDGE, datasets["perpetual"], funding="none")
    assert primary[1]["audit"]["status"] == "passed"
    assert primary[1]["portfolio"]["factors"] == FACTORS
    assert min(row[1] for row in hedge[1]["portfolio"]["assets"]["ETHUSDT"]["exposure_pct"]) < 0
    external = publish_independent(request, folder, prices, datasets["spot"])
    result = {"base_url": f"http://127.0.0.1:{args.port}", "period": [START, END],
              "runs": [result_summary(*item) for item in (primary, hedge, external)]}
    (folder / "verification.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
