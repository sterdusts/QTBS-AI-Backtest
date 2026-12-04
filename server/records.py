"""回测留档（Past_data/runs）→ 新界面的列表 / 会话 / 详情。

- 会话：新记录带 thread_id；旧记录按提示词哈希归组（同一段描述的多次回测 = 一个会话的多个版本）
- 摘要按 (路径, mtime) 缓存，列表不必每次整读几百 KB 的 JSON
- 旧记录没有「买入持有」基准：后台线程用本地 K 线补算后放进内存缓存
"""

import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading

from module.analysis.result_audit import AUDIT_VERSION
from module.modules import run_history
from module.modules.data_panel import DEFAULT_DATA_DIR, load_symbol_kline
from module.modules.market_data_validation import price_fingerprint

from server import market, robustness_view
from server.portfolio_report import read_portfolio, summarize_portfolio

_ID_RE = re.compile(r"^[0-9A-Za-z_\-]{6,80}$")
_SUMMARY_CACHE: dict = {}      # path -> ((mtime_ns, size), summary)
_BH_CACHE: dict = {}           # run_id -> 买入持有收益 %（旧记录后台补算）
# 本进程里稳健性还在算的记录。记录文件写着 robustness_pending=True 但不在这里 ⇒ 计算被中断
# （服务中途重启 / 写回失败），界面不能永远显示「计算中」。
INFLIGHT: dict = {}   # run_id -> {"done", "total"} 稳健性进度
_INTERRUPTED = {"available": False, "reason_key": "interrupted",
                "reason": "稳健性分析没有完成（服务中途重启，或结果写回失败）。重新回测一次就会重新计算。"}
_LOCK = threading.Lock()


def runs_dir() -> str:
    return run_history.RUN_HISTORY_DIR


def run_id_of(path: str) -> str:
    name = os.path.basename(path)
    return name[len("run_"):-len(".json")]


def path_of(run_id: str, folders=()) -> str:
    if not _ID_RE.fullmatch(run_id or ""):
        raise KeyError(run_id)
    for folder in (runs_dir(), *folders):
        path = os.path.join(folder, f"run_{run_id}.json")
        if os.path.isfile(path):
            return path
    raise KeyError(run_id)


def load(run_id: str, folders=()) -> dict:
    return run_history.load_run_record(path_of(run_id, folders))


def title_from_prompt(prompt: str) -> str:
    """从提示词提炼会话标题（旧记录没有 thread_title 时用）。"""
    lines = [ln.strip().strip('"').strip("#").strip() for ln in (prompt or "").splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(("from ", "import "))]
    if not lines:
        return "未命名策略"
    first = lines[0]
    for prefix in ("策略原理：", "策略原理:", "策略原理", "这是一个", "这是"):
        if first.startswith(prefix):
            first = first[len(prefix):].strip()
    for sep in ("——", "--", "：", ":", "（", "(", "，", "。"):
        idx = first.find(sep)
        if idx >= 4:
            first = first[:idx]
            break
    first = first.strip(" ：:")
    return (first[:22] + "…") if len(first) > 22 else (first or "未命名策略")


def thread_key(rec: dict) -> str:
    tid = rec.get("thread_id")
    if isinstance(tid, str) and _ID_RE.match(tid):
        return tid
    prompt = (rec.get("prompt") or "").strip()
    return "p" + hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:10]


def _code_symbols(code: str) -> bool:
    return bool(re.search(r"^\s*SYMBOLS\s*=", code or "", re.M))


def _pos(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def _spark(rec: dict) -> list:
    eq = rec.get("equity") or []
    step = max(1, len(eq) // 80)
    return [v for v in eq[::step] if isinstance(v, (int, float))]


def summarize(rec: dict, run_id: str) -> dict:
    p = rec.get("params") or {}
    m = rec.get("metrics") or {}
    rb = rec.get("robustness_report") or robustness_view.from_text(rec.get("robustness") or "")
    ann = None
    if rb and rb.get("available"):
        ann = next((r for r in rb.get("is_oos", []) if r.get("name") == "年化收益"), None)
    review = rec.get("review") or {}
    prompt = (rec.get("prompt") or "").strip()
    return {
        "id": run_id,
        "thread": thread_key(rec),
        "title": rec.get("thread_title") or title_from_prompt(prompt),
        "timestamp": rec.get("timestamp_utc"),
        "record_version": rec.get("record_version"),
        "symbol": p.get("symbol"),
        "route_symbols": p.get("route_symbols") or ([p["symbol"]] if p.get("symbol") else []),
        "contract_version": p.get("contract_version") or 1,
        "timeframe": p.get("timeframe"),
        "start": p.get("actual_start"),
        "end": p.get("actual_end"),
        "price_fingerprints": p.get("price_fingerprints") or {},
        "market_data": "futures" if m.get("price_market") == "perpetual" else "spot",
        "requested_start": p.get("requested_start"),
        "requested_end": p.get("requested_end"),
        "leverage": p.get("leverage"),
        "initial_cash": p.get("initial_cash"),
        "position_size_percent": p.get("position_size_percent"),
        "fee_rate_percent": p.get("fee_rate_percent"),
        "slippage_percent": p.get("slippage_percent"),
        "total_return_pct": m.get("total_return_pct"),
        "annual_return_pct": m.get("annual_return_pct"),
        "max_drawdown_pct": m.get("max_drawdown_pct"),
        "sharpe_ratio": m.get("sharpe_ratio"),
        "trade_count": m.get("trade_count"),
        "net_win_rate": m.get("net_win_rate"),
        "liquidation_count": m.get("liquidation_count"),
        "max_consecutive_losses": m.get("max_consecutive_losses"),
        "bh_return_pct": rec.get("bh_return_pct"),
        "has_detail": bool(rec.get("equity") or rec.get("equity_series")),
        "has_robustness": bool(rb and rb.get("available")),
        "robustness_pending": bool(rec.get("robustness_pending")),   # 原始标记；读取时再结合 INFLIGHT
        "red_flags": len(rb.get("red_flags", [])) if rb and rb.get("available") else 0,
        # 外 / 内比值只在样本内年化为正时有意义：两段都亏时比值也是正数，会把变差读成稳定。
        # 判读一律看下面两个原值，比值只在有意义时给出
        "oos_annual_ratio": ann.get("ratio") if ann and _pos(ann.get("is")) else None,
        "oos_annual_is": ann.get("is") if ann else None,
        "oos_annual_oos": ann.get("oos") if ann else None,
        "review_score": review.get("match_score"),
        "prompt_head": prompt[:120],
        "turn_text": rec.get("turn_text") or "",
        "code_symbols": _code_symbols(rec.get("strategy_code") or ""),
        "spark": _spark(rec),
        "parent_key": ((rec.get("lineage") or {}).get("parent") or {}).get("key"),
        "lineage_message": (rec.get("lineage") or {}).get("message_id"),
        "audit_status": (effective_audit(rec) or {}).get("status"),
    }


def _summary_for(path: str) -> dict | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    # 只比 mtime 不够：有的盘（FAT/exFAT）mtime 只精确到秒，回测落档与稳健性回写常在同一秒内
    stamp = (st.st_mtime_ns, st.st_size)
    with _LOCK:
        hit = _SUMMARY_CACHE.get(path)
    if hit and hit[0] == stamp:
        s = hit[1]
    else:
        try:
            rec = run_history.load_run_record(path)
        except (OSError, ValueError):
            return None
        s = summarize(rec, run_id_of(path))
        with _LOCK:
            _SUMMARY_CACHE[path] = (stamp, s)
    if s.get("bh_return_pct") is None and s["id"] in _BH_CACHE:
        s = {**s, "bh_return_pct": _BH_CACHE[s["id"]]}
    if s.get("robustness_pending"):
        if s["id"] not in INFLIGHT:
            s = {**s, "robustness_pending": False}
        else:
            s = {**s, "robustness_progress": dict(INFLIGHT.get(s["id"]) or {})}
    return s


def list_summaries(folders=()) -> list:
    """按时间升序列出原历史目录和已登记的策略目录。"""
    paths = {}
    for folder in (runs_dir(), *folders):
        for path in run_history.list_run_records(folder):
            paths.setdefault(run_id_of(path), path)
    out = [s for s in (_summary_for(p) for p in paths.values()) if s]
    out.sort(key=lambda s: (s["timestamp"] or "", s["id"]))
    counter: dict = {}
    for s in out:
        counter[s["thread"]] = counter.get(s["thread"], 0) + 1
        s["version"] = counter[s["thread"]]
    return out


def list_threads(folders=()) -> list:
    groups: dict = {}
    for s in list_summaries(folders):
        groups.setdefault(s["thread"], []).append(s)
    threads = []
    for tid, runs in groups.items():
        last = runs[-1]
        threads.append({"id": tid, "title": last["title"], "runs": runs, "last_ts": last["timestamp"] or ""})
    threads.sort(key=lambda t: t["last_ts"], reverse=True)
    return threads


def thread_detail(thread_id: str, folders=()) -> dict:
    runs = [s for s in list_summaries(folders) if s["thread"] == thread_id]
    if not runs:
        raise KeyError(thread_id)
    items = []
    for s in runs:
        rec = load(s["id"], folders)
        items.append({**s, "prompt": rec.get("prompt") or "", "rules": rec.get("rules") or []})
    return {"id": thread_id, "title": runs[-1]["title"], "runs": items}


def _notional(tr: dict):
    n = tr.get("entry_notional") or tr.get("notional")
    if isinstance(n, (int, float)):
        return abs(n)
    q, p = tr.get("max_abs_qty"), tr.get("entry_price")
    if isinstance(q, (int, float)) and isinstance(p, (int, float)):
        return abs(q * p)
    return None


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def cost_totals(trades, trade_count=None):
    """整段回测实际付出的手续费和滑点成本（USDT）。

    滑点成本 = 成交数量 × |含滑点成交价 − 原始价|，开仓、平仓两边相加；止损等按原始价成交的一边为 0。
    留存的成交明细比总笔数少（记录里最多存 500 笔）时不合计，只报告留存了多少笔。
    """
    rows = [tr for tr in trades or [] if isinstance(tr, dict)]
    if not rows:
        return None
    total = int(trade_count) if _finite(trade_count) else len(rows)
    if len(rows) < total:
        return {"capped": True, "kept": len(rows), "trades": total}
    fee = slip = 0.0
    fee_known = slip_known = True
    for tr in rows:
        legs = [tr.get(k) for k in ("open_fee", "close_fee")]
        if all(_finite(v) for v in legs):
            fee += sum(legs)
        else:
            fee_known = False
        prices = [tr.get(k) for k in ("entry_price", "entry_raw_price", "exit_price", "exit_raw_price")]
        notional = _notional(tr)
        qty = notional / abs(prices[0]) if notional is not None and _finite(prices[0]) and prices[0] else None
        if _finite(qty) and all(_finite(v) for v in prices):
            slip += abs(qty) * (abs(prices[0] - prices[1]) + abs(prices[2] - prices[3]))
        else:
            slip_known = False
    return {"fee": fee if fee_known else None, "slippage": slip if slip_known else None, "trades": len(rows)}


def read_fills(path, count, symbols):
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        fills = json.load(stream)
    if not isinstance(fills, list) or type(count) is not int or count != len(fills):
        raise ValueError("逐笔成交文件与 fill_count 不一致。")
    for row in fills:
        if (not isinstance(row, dict) or row.get("symbol") not in symbols or row.get("side") not in ("buy", "sell")
                or not isinstance(row.get("time"), (str, int))
                or not all(_finite(row.get(k)) for k in ("fee", "qty", "price", "raw_price"))
                or min(row["qty"], row["price"], row["raw_price"]) <= 0):
            raise ValueError("逐笔成交缺少有效的时间、标的、方向、数量、价格或费用。")
    return fills


def fill_cost_totals(result: dict, files: dict, *, fills=None) -> None:
    """留存的成交明细被截断时，改从完整成交文件（_trades.json.gz）合计成本。"""
    costs = result.get("cost_totals")
    path = files.get("trades")
    if fills is None and (fill_path := files.get("fills")):
        try:
            fills = read_fills(fill_path, (result.get("metrics") or {}).get("fill_count"),
                               result.get("route_symbols") or (result.get("metrics") or {}).get("symbols") or [])
        except (OSError, ValueError) as error:
            result.setdefault("import_issues", []).append(str(error))
    if fills is not None:
        result["fills"] = fills[:run_history._MAX_STORED_TRADES]
        result["cost_totals"] = {"fee": sum(f["fee"] for f in fills),
            "slippage": sum(f["qty"] * abs(f["price"] - f["raw_price"]) for f in fills),
            "trades": len(fills), "basis": "fills"}
        return
    if (result.get("params") or {}).get("contract_version") == 2:
        # Portfolio episodes can scale in and out. Only individual fills identify actual slippage.
        result["cost_totals"] = costs if costs and costs.get("capped") else None
        return
    if not (costs and costs.get("capped") and path and path.name.endswith((".json", ".json.gz"))):
        return
    try:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8-sig") as stream:
            full = json.load(stream)
    except (OSError, ValueError):
        return
    if isinstance(full, list):
        result["cost_totals"] = cost_totals(full, costs["trades"]) or costs


def detail(run_id: str, folders=()) -> dict:
    source = Path(path_of(run_id, folders)).resolve()
    rec = run_history.load_run_record(source)
    summary = next((x for x in list_summaries(folders) if x["id"] == run_id), None)
    result = format_detail(rec, run_id, summary)
    result["source_path"] = str(source)
    files = record_files(source, rec)
    fill_cost_totals(result, files)
    if "portfolio" in (rec.get("artifacts") or {}):
        try:
            path = files["portfolio"]
            expected = rec.get("portfolio_sha256")
            with path.open("rb") as stream:
                if expected is not None and hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("组合附件与回测时写入的文件指纹不一致。")
            result["portfolio"] = summarize_portfolio(read_portfolio(path), result["equity_series"], result["params"])
        except (KeyError, OSError, ValueError) as error:
            result.setdefault("import_issues", []).append(f"组合报告不可用：{error}")
    result["artifacts"] = [{"key": key, "name": path.name} for key, path in files.items()]
    return result


def effective_audit(record):
    audit = record.get("audit")
    if not isinstance(audit, dict):
        return None
    version = audit.get("version")
    if audit.get("status") == "passed" and (not isinstance(version, int) or version < AUDIT_VERSION):
        return {**audit, "status": "warning", "checks": [
            {"key": "legacy_scope", "status": "warning"}, *(audit.get("checks") or [])]}
    return audit


def record_files(source: Path, record: dict) -> dict:
    root = source.parent
    files = {"record": source}
    for key in ("equity", "trades", "fills", "portfolio"):
        filename = (record.get("artifacts") or {}).get(key)
        if isinstance(filename, str):
            path = (root / filename).resolve()
            if path.parent == root and path.name.startswith(source.stem + "_") and path.is_file():
                files[key] = path
    archive = Path(runs_dir()).resolve()
    chart = record.get("chart_file")
    if source.parent == archive and isinstance(chart, str) and chart:
        path = Path(chart).resolve()
        if path.is_relative_to(archive.parent) and path.suffix.lower() == ".html" and path.is_file():
            files["chart"] = path
    return files


def format_detail(rec: dict, run_id: str, summary=None) -> dict:
    s = summary if summary is not None else summarize(rec, run_id)
    p = rec.get("params") or {}
    trades = []
    for tr in rec.get("trades") or []:
        if not isinstance(tr, dict):
            continue
        t = dict(tr)
        t.setdefault("entry_notional", _notional(tr))
        trades.append(t)
    rb = robustness_view.normalize(rec.get("robustness_report") or robustness_view.from_text(rec.get("robustness") or ""))
    if rec.get("robustness_pending") and run_id not in INFLIGHT:
        rb = _INTERRUPTED
    return {
        **s,
        "prompt": rec.get("prompt") or "",
        "code": rec.get("strategy_code") or "",
        "params": p,
        "metrics": rec.get("metrics") or {},
        "summary_text": rec.get("summary") or "",
        "trades": trades,
        "cost_totals": cost_totals(trades, (rec.get("metrics") or {}).get("trade_count")),
        "equity": rec.get("equity") or [],
        "equity_series": rec.get("equity_series") or None,
        "drawdown_series": rec.get("drawdown_series") or None,
        "series_original_count": rec.get("series_original_count"),
        "benchmark_series": rec.get("benchmark_series") or None,
        "robustness": rb,
        "review": rec.get("review"),
        "rules": rec.get("rules") or [],
        "lineage": rec.get("lineage") if isinstance(rec.get("lineage"), dict) else None,
        "audit": effective_audit(rec),
        "data_sources": [item for item in (rec.get("data_sources") or []) if isinstance(item, dict)],
        "market_data": "futures" if (rec.get("metrics") or {}).get("price_market") == "perpetual" else "spot",
    }


def compute_missing_benchmarks(stop_event: threading.Event | None = None) -> None:
    """后台：给没有买入持有基准的旧记录补算（按 标的/周期 读本地 K 线，命中缓存后很快）。"""
    for s in list_summaries():
        if stop_event is not None and stop_event.is_set():
            return
        if s.get("bh_return_pct") is not None or s["id"] in _BH_CACHE or not s.get("start"):
            continue
        symbols = s.get("route_symbols") or [s.get("symbol")]
        fingerprints = s.get("price_fingerprints") or {}
        if not all(fingerprints.get(symbol) for symbol in symbols):
            continue
        directory = market.FUTURES_DATA_DIR if s.get("market_data") == "futures" else DEFAULT_DATA_DIR
        rets = []
        try:
            for sym in symbols:
                df = load_symbol_kline(sym, s["timeframe"], auto_fetch=False, data_dir=directory)
                sub = df[(df.index >= s["start"]) & (df.index <= s["end"])]
                if len(sub) and price_fingerprint(sub) == fingerprints[sym]:
                    rets.append(float(sub["close"].iloc[-1]) / float(sub["open"].iloc[0]) - 1)
        except Exception:  # 本地没有该标的数据等：留空即可
            continue
        if rets and len(rets) == len(symbols):
            _BH_CACHE[s["id"]] = sum(rets) / len(rets) * 100
