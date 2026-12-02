"""回测留档（Past_data/runs）→ 新界面的列表 / 会话 / 详情。

- 会话：新记录带 thread_id；旧记录按提示词哈希归组（同一段描述的多次回测 = 一个会话的多个版本）
- 摘要按 (路径, mtime) 缓存，列表不必每次整读几百 KB 的 JSON
- 旧记录没有「买入持有」基准：后台线程用本地 K 线补算后放进内存缓存
"""

import hashlib
import os
import re
import threading

from module.modules import run_history
from module.modules.data_panel import load_symbol_kline

from server import robustness_view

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


def path_of(run_id: str) -> str:
    if not _ID_RE.match(run_id or ""):
        raise KeyError(run_id)
    path = os.path.join(runs_dir(), f"run_{run_id}.json")
    if not os.path.isfile(path):
        raise KeyError(run_id)
    return path


def load(run_id: str) -> dict:
    return run_history.load_run_record(path_of(run_id))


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
        "has_detail": bool(rec.get("equity")),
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


def list_summaries() -> list:
    """全部记录摘要（时间升序），并按会话编号版本。"""
    out = [s for s in (_summary_for(p) for p in run_history.list_run_records(runs_dir())) if s]
    counter: dict = {}
    for s in out:
        counter[s["thread"]] = counter.get(s["thread"], 0) + 1
        s["version"] = counter[s["thread"]]
    return out


def list_threads() -> list:
    groups: dict = {}
    for s in list_summaries():
        groups.setdefault(s["thread"], []).append(s)
    threads = []
    for tid, runs in groups.items():
        last = runs[-1]
        threads.append({"id": tid, "title": last["title"], "runs": runs, "last_ts": last["timestamp"] or ""})
    threads.sort(key=lambda t: t["last_ts"], reverse=True)
    return threads


def thread_detail(thread_id: str) -> dict:
    runs = [s for s in list_summaries() if s["thread"] == thread_id]
    if not runs:
        raise KeyError(thread_id)
    items = []
    for s in runs:
        rec = load(s["id"])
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


def detail(run_id: str) -> dict:
    rec = load(run_id)
    s = next((x for x in list_summaries() if x["id"] == run_id), None) or summarize(rec, run_id)
    p = rec.get("params") or {}
    trades = []
    for tr in rec.get("trades") or []:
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
        "equity": rec.get("equity") or [],
        "equity_series": rec.get("equity_series") or None,
        "robustness": rb,
        "review": rec.get("review"),
        "rules": rec.get("rules") or [],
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
        rets = []
        try:
            for sym in symbols:
                df = load_symbol_kline(sym, s["timeframe"], auto_fetch=False)
                sub = df[(df.index >= s["start"]) & (df.index <= s["end"])]
                if len(sub):
                    rets.append(float(sub["close"].iloc[-1]) / float(sub["open"].iloc[0]) - 1)
        except Exception:  # 本地没有该标的数据等：留空即可
            continue
        if rets:
            _BH_CACHE[s["id"]] = sum(rets) / len(rets) * 100
