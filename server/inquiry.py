"""问询助手：报告引用 → 材料摘要 → 问询模型 → 带依据的回答；实验草稿走同一套回测任务。

材料分三种来源：
- attached：会话里附上的报告（逐份读完整记录：指标、口径、权益曲线、成交、稳健性、代码、研究笔记）；
- versions：同一策略的其他版本（QTBS 会话里的其他运行 / 同一研究的其他分期），只读摘要；
- search：按问题在策略库里检索到的报告，只读摘要。
每次回答都记下实际用到的材料、文件版本哈希和引用，之后材料更新也能看出旧回答依据的是哪一版。
"""

from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path

import pandas as pd
import re
import threading
import time

from module.AI.deepseek_inquiry import answer_inquiry
from module.modules import run_history
from server import market, records
from server.record_import import read_json, report_detail
from server.research_notes import render_notes

_ID_RE = re.compile(r"^[0-9A-Za-z_\-:.]{1,120}$")
_CITE_RE = re.compile(r"\[(M\d+(?:\s*[,，、;；]\s*M\d+)*)\]")
_TERM_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RE = re.compile(r"[一-鿿]+")
CONFIG_KEYS = ("symbol", "timeframe", "start", "end", "initial_cash", "leverage",
               "position_size_percent", "fee_rate_percent", "slippage_percent")
RESULT_KINDS = ("historical_model", "conditional_replay", "cash_only", "evidence")
_MAX_SIBLINGS = 8
_MAX_SEARCH = 6


class InquiryError(Exception):
    def __init__(self, key, **params):
        super().__init__(key)
        self.key = key
        self.params = params


# ---------------------------------------------------------------- 引用
def ref_key(ref: dict) -> str:
    if ref["kind"] == "run":
        return "run:" + ref["run_id"]
    return f"lib:{ref['source_id']}:{ref['report_id']}"


def _ident(value):
    s = str(value or "").strip()
    if not _ID_RE.match(s):
        raise InquiryError("bad_ref")
    return s


def normalize_ref(raw) -> dict:
    """前端传来的引用 → {kind, run_id | source_id + report_id, key, range}。对比页的 ext:<来源>:<报告> 也认。"""
    if not isinstance(raw, dict):
        raise InquiryError("bad_ref")
    kind = raw.get("kind")
    run_id = str(raw.get("run_id") or "")
    if kind == "run" and run_id.startswith("ext:"):
        parts = run_id.split(":", 2)
        if len(parts) == 3:
            kind, raw = "library", {**raw, "source_id": parts[1], "report_id": parts[2]}
    if kind == "run":
        ref = {"kind": "run", "run_id": _ident(raw.get("run_id"))}
    elif kind == "library":
        ref = {"kind": "library", "source_id": _ident(raw.get("source_id")), "report_id": _ident(raw.get("report_id"))}
    else:
        raise InquiryError("bad_ref")
    rng = raw.get("range")
    if isinstance(rng, dict):
        try:
            start, end = int(rng.get("from")), int(rng.get("to"))
        except (TypeError, ValueError):
            start = end = None
        if start is not None and end is not None and 0 < start < end:
            ref["range"] = {"from": start, "to": end}
    ref["key"] = ref_key(ref)
    return ref


# ---------------------------------------------------------------- 小工具
def _finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _num(v, digits=4):
    if not _finite(v):
        return "—"
    if float(v).is_integer() and abs(v) < 1e9:
        return f"{int(v):,}" if abs(v) >= 10000 else str(int(v))
    if abs(v) >= 1000:
        return f"{v:,.2f}"
    return f"{v:.{digits}g}" if abs(v) < 1 else f"{v:.2f}"


def _day(ts):
    try:
        return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _text_day(value):
    return str(value or "")[:10] or "?"


def _clip(text, limit):
    s = str(text or "").strip()
    return s if len(s) <= limit else s[:limit] + "…（后文省略）"


def _report_type(detail):
    if not detail.get("external"):
        return "backtest"
    kind = (detail.get("research") or {}).get("result_kind")
    if kind in RESULT_KINDS:
        return kind
    if not detail.get("equity_series") and not any(_finite(v) for v in (detail.get("metrics") or {}).values()):
        return "evidence"
    return "report"


_TYPE_LINE = {
    "backtest": "QTBS engine backtest (price replay with the listed run config)",
    "historical_model": "historical_model — external research, historical model replay (not live trading)",
    "conditional_replay": "conditional_replay — external research, conditional ledger with unresolved boundaries (not full executable performance)",
    "cash_only": "cash_only — external research, zero-entry cash account",
    "evidence": "evidence — research evidence / diagnostics only, no actual capital P&L",
    "report": "external backtest report",
}


# ---------------------------------------------------------------- 权益 / 成交统计
def _points(series):
    out = []
    for row in series or []:
        if isinstance(row, (list, tuple)) and len(row) == 2 and _finite(row[0]) and _finite(row[1]):
            out.append((int(row[0]), float(row[1])))
    out.sort()
    return out


def _drawdown(values):
    peak, worst = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, (v / peak - 1) * 100)
    return worst


def equity_lines(series, rng=None, initial=None):
    """权益曲线推算的统计。有初始资金时以它为起点（有的曲线第一点已是首日收盘后的权益）。"""
    pts = _points(series)
    if len(pts) < 2:
        return []
    v0 = float(initial) if _finite(initial) and initial > 0 else pts[0][1]
    v1 = pts[-1][1]
    lines = [f"equity curve: {len(pts)} points, {_day(pts[0][0])} → {_day(pts[-1][0])}, "
             f"start {_num(v0)}{' (initial capital)' if v0 != pts[0][1] else ''}, end {_num(v1)}, "
             f"return {_num((v1 / v0 - 1) * 100) if v0 else '—'}%, "
             f"max drawdown on these points {_num(_drawdown([v0, *(v for _, v in pts)]))}% "
             "(derived; prefer the metrics line when they differ)"]
    years, prev = [], v0
    for year in sorted({datetime.fromtimestamp(t, timezone.utc).year for t, _ in pts}):
        inside = [v for t, v in pts if datetime.fromtimestamp(t, timezone.utc).year == year]
        if inside and prev:
            years.append(f"{year} {(inside[-1] / prev - 1) * 100:+.2f}%")
            prev = inside[-1]
    if len(years) > 1:
        lines.append("calendar-year returns derived from the equity curve: " + ", ".join(years))
    if rng:
        start, end = rng["from"], rng["to"]
        before = [v for t, v in pts if t <= start]
        inside = [v for t, v in pts if start <= t <= end]
        base = before[-1] if before else (inside[0] if inside else None)
        if inside and base:
            lines.append(f"user-selected range {_day(start)} → {_day(end)}: return {(inside[-1] / base - 1) * 100:+.2f}%, "
                         f"max drawdown {_num(_drawdown([base, *inside]))}% (derived from the equity curve)")
    return lines


def trade_lines(trades, total=None):
    rows = [t for t in trades or [] if isinstance(t, dict)]
    if not rows:
        return []
    pnl = [t.get("net_pnl_pct", t.get("pnl_pct")) for t in rows]
    pnl = [p for p in pnl if _finite(p)]
    wins = sum(1 for p in pnl if p > 0)
    sides = Counter(str(t.get("side") or "?") for t in rows)
    reasons = Counter(str(t.get("exit_reason") or "?") for t in rows)
    hold = [t.get("holding_hours") for t in rows if _finite(t.get("holding_hours"))]
    lines = [f"trades stored: {len(rows)}" + (f" of {total} (list capped)" if _finite(total) and total > len(rows) else "")
             + f"; sides {dict(sides)}; exit reasons {dict(reasons)}"]
    if pnl:
        lines.append(f"per-trade net pnl %: wins {wins}/{len(pnl)}, best {max(pnl):+.2f}%, worst {min(pnl):+.2f}%, "
                     f"mean {sum(pnl) / len(pnl):+.3f}%" + (f", mean holding {sum(hold) / len(hold):.1f}h" if hold else ""))
    first, last = rows[0].get("entry_time"), rows[-1].get("exit_time")
    if first or last:
        lines.append(f"first entry {first}, last exit {last}")
    return lines


# 问题里的日期（2018年9月1日 / 2018-09-01 / 2018/9）和成交编号（#18 / 第18笔），用来挑出逐笔成交
_Q_DATE_RE = re.compile(r"(20\d{2})\s*[年/\-.]\s*(\d{1,2})(?:\s*[月/\-.]\s*(\d{1,2}))?")
_Q_TRADE_RE = re.compile(r"(?:#|第)\s*(\d{1,4})\s*(?:笔|号|个)?")
_MAX_ALL_TRADES = 120     # 成交不多时整张列出
_MAX_PICKED_ROWS = 40
ENGINE_RULES = (
    "QTBS engine rules: a target_position decided at a bar's close is executed at the NEXT bar's open; "
    "a stop_loss_price / take_profit_price written on row i belongs to row i's target position and is checked "
    "from bar i+1 onward (the same clock as the target; runs recorded before trigger timing v2.3 checked it on "
    "bar i itself); 'triggered by bar low/high' is that bar's low/high touching the level; a long stop fills "
    "at min(level, bar open) and a short stop at max(level, bar open), so a fill equal to the bar's open means the "
    "level was at or beyond the open when the bar started; an optional position_scale on row i (0 to 1, blank = 1) "
    "sizes the position opened at bar i+1 (margin = equity x position size % x scale) and the quantity then stays "
    "fixed until the exit.")


def question_hints(text):
    """问题里提到的日期前缀和成交编号。"""
    prefixes, numbers = set(), set()
    for year, month, day in _Q_DATE_RE.findall(text or ""):
        month = int(month)
        if not 1 <= month <= 12:
            continue
        if day and 1 <= int(day) <= 31:
            prefixes.add(f"{year}-{month:02d}-{int(day):02d}")
        else:
            prefixes.add(f"{year}-{month:02d}")
    for number in _Q_TRADE_RE.findall(text or ""):
        numbers.add(int(number))
    return prefixes, numbers


def trade_row(index, t):
    def px(key, raw_key):
        value, raw = t.get(key), t.get(raw_key)
        text = _num(value)
        return text + (f" (before slippage {_num(raw)})" if _finite(raw) and _finite(value) and abs(raw - value) > 1e-9 else "")
    parts = [f"#{index}" + (f" {t['symbol']}" if t.get("symbol") else "") + f" {t.get('side')}",
             f"entry {str(t.get('entry_time') or '')[:16]} @ {px('entry_price', 'entry_raw_price')}",
             f"exit {str(t.get('exit_time') or '')[:16]} @ {px('exit_price', 'exit_raw_price')}",
             f"exit_reason {t.get('exit_reason')}"]
    if t.get("trigger_field"):
        parts.append(f"triggered by bar {t['trigger_field']} {_num(t.get('trigger_price'))}")
    pct = t.get("net_pnl_pct", t.get("pnl_pct"))
    if _finite(pct):
        parts.append(f"net {pct:+.2f}%")
    if _finite(t.get("holding_hours")):
        parts.append(f"held {t['holding_hours']:.0f}h")
    if t.get("liquidated"):
        parts.append("LIQUIDATED")
    return ", ".join(parts)


def robustness_lines(rb):
    if not isinstance(rb, dict) or not rb.get("available"):
        return [f"robustness: not available ({rb.get('reason')})"] if isinstance(rb, dict) and rb.get("reason") else []
    lines = []
    rows = [f"{r.get('name') or r.get('key')}: in-sample {_num(r.get('is'))}, out-of-sample {_num(r.get('oos'))}"
            for r in rb.get("is_oos") or []]
    if rows:
        lines.append("robustness in-sample vs out-of-sample: " + "; ".join(rows))
    if rb.get("red_flags"):
        lines.append("robustness red flags: " + "; ".join(str(x) for x in rb["red_flags"]))
    if rb.get("wfo_agg"):
        lines.append("walk-forward: " + ", ".join(f"{k} {v}" for k, v in rb["wfo_agg"].items()))
    return lines


# ---------------------------------------------------------------- 材料
class MaterialReader:
    def __init__(self, library):
        self.library = library
        self._versions = {}
        self._signals = {}
        self._catalog = (0.0, [])
        self._lock = threading.Lock()

    def version(self, path):
        """文件内容的 SHA-256 前 12 位；按 (mtime, 大小) 缓存。读不到返回 None。"""
        try:
            p = Path(path)
            st = p.stat()
        except (OSError, TypeError, ValueError):
            return None
        stamp = (st.st_mtime_ns, st.st_size)
        hit = self._versions.get(str(p))
        if hit and hit[0] == stamp:
            return hit[1]
        digest = hashlib.sha256()
        try:
            with p.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1 << 20), b""):
                    digest.update(chunk)
        except OSError:
            return None
        value = digest.hexdigest()[:12]
        self._versions[str(p)] = (stamp, value)
        return value

    def load(self, ref):
        """完整记录 + _path / _version。来源、报告不存在时抛 KeyError。"""
        if ref["kind"] == "run":
            detail = records.detail(ref["run_id"], self.library.folders())
            path = detail.get("source_path")
        else:
            entry = self.library.report(ref["source_id"], ref["report_id"])
            detail = report_detail(entry, ref["report_id"])
            detail["source_title"] = self.library.source(ref["source_id"])["title"]
            path = str(entry.path)
        detail["_path"] = path
        detail["_version"] = self.version(path)
        return detail

    @staticmethod
    def title(detail):
        if detail.get("external"):
            return detail.get("title") or "?"
        return f"{detail.get('title') or '?'} · v{detail.get('version', '?')}"

    def describe(self, ref, detail):
        """存进会话的引用信息：标题、来源、性质、版本。"""
        return {
            **{k: v for k, v in ref.items() if k != "active"},
            "title": self.title(detail),
            "source_title": detail.get("source_title") or "",
            "report_type": _report_type(detail),
            "version": detail.get("_version"),
            "path": detail.get("_path"),
        }

    # ---- 逐笔成交
    @staticmethod
    def all_trades(detail):
        """记录里最多只存 500 笔；不够时从完整成交文件（_trades.json.gz）读全。"""
        trades = [t for t in detail.get("trades") or [] if isinstance(t, dict)]
        total = (detail.get("metrics") or {}).get("trade_count")
        path = detail.get("_path")
        if detail.get("external") or not path or not _finite(total) or len(trades) >= total:
            return trades
        try:
            source = Path(path)
            files = records.record_files(source, run_history.load_run_record(source))
            if "trades" in files:
                with gzip.open(files["trades"], "rt", encoding="utf-8") as stream:
                    full = json.load(stream)
                if isinstance(full, list):
                    return [t for t in full if isinstance(t, dict)]
        except (OSError, ValueError, KeyError):
            pass
        return trades

    @staticmethod
    def bars(detail):
        """单标的 QTBS 回测：本地 K 线（读不到返回 None），用来给选中的成交配上当根 OHLC。"""
        p = detail.get("params") or {}
        symbols = p.get("route_symbols") or ([p.get("symbol")] if p.get("symbol") else [])
        if detail.get("external") or p.get("data_binding_version") or len(symbols) != 1 or not p.get("timeframe"):
            return None
        try:
            from module.modules.data_panel import DEFAULT_DATA_DIR, load_symbol_kline
            perpetual = (detail.get("metrics") or {}).get("price_market") == "perpetual"
            frame = load_symbol_kline(symbols[0], p["timeframe"], auto_fetch=False,
                                     data_dir=market.FUTURES_DATA_DIR if perpetual else DEFAULT_DATA_DIR)
            if p.get("actual_start") and p.get("actual_end"):
                start, end = (pd.to_datetime(p[key], utc=True).tz_localize(None)
                              for key in ("actual_start", "actual_end"))
                frame = frame.loc[(frame.index >= start) & (frame.index <= end)]
            expected = (p.get("price_fingerprints") or {}).get(symbols[0])
            if expected:
                from module.modules.market_data_validation import price_fingerprint
                if price_fingerprint(frame) != expected:
                    return None
            return frame
        except Exception:   # 本地没有数据等：只是少了 K 线细节
            return None

    def signals(self, detail, df):
        """按回测同一套方式重跑策略函数，拿到它在每根 K 线上输出的目标仓位和触发价（按文件版本缓存）。"""
        code = (detail.get("code") or "").strip()
        params = detail.get("params") or {}
        # A price window without a saved version is not proof of the historical strategy output.
        if not code or df is None or not params.get("price_fingerprints") or params.get("terminated_early"):
            return None
        key = (detail.get("_path"), detail.get("_version"))
        if key in self._signals:
            return self._signals[key]
        out = None
        try:
            from module.Strategy.strategy_loader import call_strategy, load_strategy_func_from_code
            p = detail.get("params") or {}
            window = df
            if p.get("actual_start") and p.get("actual_end"):
                window = df[(df.index >= str(p["actual_start"])[:19]) & (df.index <= str(p["actual_end"])[:19])]
            frame = call_strategy(load_strategy_func_from_code(code), window.copy(), None)
            cols = [c for c in ("target_position", "stop_loss_price", "take_profit_price", "position_scale") if c in frame.columns]
            out = frame[cols].reindex(window.index) if cols else None
        except Exception:   # 策略跑不起来（数据不全等）：只是少了这层核对
            out = None
        self._signals[key] = out
        return out

    def trade_lines(self, detail, question="", selected=None, allow_all=True):
        trades = self.all_trades(detail)
        if not trades:
            return []
        total = len(trades)
        prefixes, numbers = question_hints(question)
        if selected:
            numbers.add(selected)
        focus = set()
        for i, t in enumerate(trades, 1):
            times = (str(t.get("entry_time") or ""), str(t.get("exit_time") or ""))
            if i in numbers or any(x.startswith(p) for p in prefixes for x in times):
                focus.add(i)
        if allow_all and total <= _MAX_ALL_TRADES:
            rows = list(range(1, total + 1))
        else:
            rows = sorted({j for i in focus for j in range(i - 2, i + 3) if 1 <= j <= total})[:_MAX_PICKED_ROWS]
        if not rows:
            return []
        lines = [f"trade list ({len(rows)} of {total} trades shown; # numbers match the report's trade table):"]
        for i in rows:
            mark = " <- SELECTED by the user in the report" if i == selected else " <- matches the question" if i in focus else ""
            lines.append("  " + trade_row(i, trades[i - 1]) + mark)
        df = self.bars(detail) if focus else None
        if df is not None and len(df):
            if not (detail.get("params") or {}).get("price_fingerprints"):
                lines.append("  local price bars below are not version-verified against this archived run.")
            index = df.index
            sig = self.signals(detail, df)
            if sig is not None:
                lines.append("  (strategy output below = target_position / stop_loss_price / take_profit_price / position_scale that the strategy "
                             "code itself returns for that bar, recomputed now by running the code on the same local data window)")

            def strategy_out(stamp):
                if sig is None or stamp not in sig.index:
                    return ""
                row = sig.loc[stamp]
                parts = [f"{col} {_num(float(row[col]))}" for col in sig.columns if row[col] == row[col]]
                return (", strategy output: " + ", ".join(parts)) if parts else ""
            for i in sorted(focus)[:6]:
                t = trades[i - 1]
                cells = []
                for label, stamp in (("entry bar", t.get("entry_time")), ("exit bar", t.get("exit_time"))):
                    try:
                        at = index.get_indexer([datetime.fromisoformat(str(stamp)[:19])])[0]
                    except (TypeError, ValueError):
                        at = -1
                    for j, name in ((at - 1, f"bar before {label}"), (at, label)):
                        if 0 <= j < len(df):
                            row = df.iloc[j]
                            cells.append(f"{name} {str(index[j])[:16]} O {_num(row['open'])} H {_num(row['high'])} "
                                         f"L {_num(row['low'])} C {_num(row['close'])}{strategy_out(index[j])}")
                if cells:
                    lines.append(f"  price bars around #{i}: " + "; ".join(cells))
                if t.get("exit_reason") in ("stop_loss", "take_profit"):
                    level = t.get("trigger_level")
                    if _finite(level):
                        lines.append(f"  saved trigger for #{i}: level {_num(level)}, declared at {t.get('trigger_signal_time') or 'unknown'}.")
                    else:
                        lines.append(f"  trigger level for #{i} was not saved; the execution price alone does not identify the level or the intrabar path.")
        if any(str(trades[i - 1].get("exit_reason")) in ("stop_loss", "take_profit") for i in rows):
            lines.append(ENGINE_RULES)
        return lines

    # ---- 完整材料
    def digest(self, mid, ref, detail, *, notes_budget=6000, question="", selected=None, allow_all=True):
        p, m = detail.get("params") or {}, detail.get("metrics") or {}
        kind = _report_type(detail)
        lines = [f"[{mid}] {self.title(detail)}",
                 f"identity: {ref['key']}; file version sha256:{detail.get('_version') or 'unknown'}"
                 + (f"; source: {detail['source_title']}" if detail.get("source_title") else "; source: QTBS history"),
                 f"type: {_TYPE_LINE.get(kind, kind)}"]
        research = detail.get("research") or {}
        title = str(detail.get("title") or "")
        period = title.split(" · ", 1)[1] if " · " in title else ""
        if research.get("mechanism_id") or research.get("phase"):
            lines.append(f"research: mechanism {research.get('mechanism_id')}"
                         + (f", this report covers ONLY the period \"{period}\" (phase key {research.get('phase')})" if period or research.get("phase") else "")
                         + f", qualified {research.get('qualified')}")
        window = [p.get("symbol") or "", p.get("timeframe") or "",
                  f"{_text_day(p.get('actual_start') or detail.get('start'))} → {_text_day(p.get('actual_end') or detail.get('end'))}"]
        if p.get("actual_start") or detail.get("start") or p.get("symbol"):
            lines.append("backtest window of this report: " + " · ".join(x for x in window if x)
                         + (f" (requested {p.get('requested_start')} → {p.get('requested_end') or 'today'})" if p.get("requested_start") else ""))
        else:
            lines.append("window: unknown (no backtest window recorded)")
        config = [f"{k} {p[k]}" for k in ("initial_cash", "currency", "leverage", "position_size_percent",
                                          "fee_rate_percent", "slippage_percent", "funding_policy", "drawdown_basis",
                                          "benchmark_id") if p.get(k) not in (None, "")]
        if config:
            lines.append("run config: " + ", ".join(config))
        if p.get("route_symbols") and len(p["route_symbols"]) > 1:
            lines.append("symbols: " + ", ".join(p["route_symbols"]))
        if _finite(detail.get("bh_return_pct")):
            lines.append(f"benchmark: buy and hold {detail.get('benchmark_symbol') or p.get('symbol') or ''} "
                         f"over the same window {detail['bh_return_pct']:+.2f}%")
        metric_items = [f"{k} {_num(v)}" for k, v in m.items() if _finite(v)]
        if metric_items:
            lines.append("metrics: " + ", ".join(metric_items))
        research_items = [f"{k} {_num(v) if _finite(v) else v}" for k, v in (detail.get("research_metrics") or {}).items()]
        if research_items:
            lines.append("research metrics: " + ", ".join(research_items))
        costs = detail.get("cost_totals") or {}
        if costs.get("capped"):
            lines.append(f"cost totals: not available, only {costs.get('kept')} of {costs.get('trades')} trades stored")
        elif costs:
            lines.append(f"cost totals over {costs.get('trades')} trades: fees {_num(costs.get('fee'))}, "
                         f"slippage cost {_num(costs.get('slippage'))}")
        if detail.get("summary_text") and detail.get("external"):
            lines.append("summary: " + _clip(detail["summary_text"], 600))
        preview = detail.get("equity_series") or []
        if preview:
            lines.append("equity figures below use the saved close-equity display series; "
                         "it may be sampled and its drawdown is not the official intrabar drawdown above.")
        lines += equity_lines(preview, ref.get("range"), p.get("initial_cash"))
        lines += trade_lines(detail.get("trades"), m.get("trade_count"))
        lines += self.trade_lines(detail, question, selected, allow_all)
        lines += robustness_lines(detail.get("robustness"))
        review = detail.get("review") or {}
        if _finite(review.get("match_score")):
            lines.append(f"AI code review: match score {review['match_score']}, {_clip(review.get('match_summary'), 300)}")
        for rule in detail.get("rules") or []:
            if isinstance(rule, dict):
                lines.append(f"rule — {rule.get('label')}: {rule.get('value')}")
        if detail.get("data_sources"):
            ids = [str(x.get("dataset_id")) for x in detail["data_sources"] if isinstance(x, dict)][:6]
            lines.append("data sources: " + ", ".join(ids))
        audit = detail.get("audit") or {}
        if audit.get("status"):
            notes = "; ".join(f"{c.get('key')} {c.get('status')} {c.get('params') or ''}".strip()
                              for c in audit.get("checks") or [] if c.get("status") != "passed")
            lines.append(f"second review (audit v{audit.get('version', '?')} of this result): {audit['status']}"
                         + (f" — {notes}" if notes else " — see the saved check list for scope")
                         + ("; a failed audit means the numbers above should not be trusted" if audit["status"] == "failed" else ""))
        elif not detail.get("external"):
            lines.append("second review: not done yet for this record")
        lineage = detail.get("lineage") or {}
        if lineage.get("parent"):
            lines.append(f"derived from: {lineage['parent'].get('title') or lineage['parent'].get('key')} "
                         f"with changes {lineage.get('changes')}")
        if detail.get("import_issues"):
            lines.append("import issues: " + "; ".join(detail["import_issues"]))
        artifacts = [a.get("name") for a in detail.get("artifacts") or [] if isinstance(a, dict)]
        if artifacts:
            lines.append("attached files: " + ", ".join(str(a) for a in artifacts))
        others = self.siblings(ref, detail) if ref["kind"] == "library" else []
        if others:
            lines.append("other reports of the same study, NOT attached (listed only so numbers can be assigned to the right report):")
            for _, other_title, info in others[:6]:
                ret = f", total_return_pct {_num(info.get('total_return_pct'))}" if _finite(info.get("total_return_pct")) else ""
                lines.append(f"  - {other_title}: window {_text_day(info.get('start'))} → {_text_day(info.get('end'))}{ret}")
        elif ref["kind"] == "run" and detail.get("thread"):
            versions = self.siblings(ref, detail)
            if versions:
                lines.append(f"this strategy has {len(versions)} other version(s), NOT attached: "
                             + "; ".join(f"{t} total_return_pct {_num(s.get('total_return_pct'))}" for _, t, s in versions[-4:]))
        if detail.get("prompt"):
            lines.append("strategy description:\n" + _clip(detail["prompt"], 1500))
        if detail.get("code"):
            lines.append("strategy code:\n" + _clip(detail["code"], 4000))
        if detail.get("json_preview") and notes_budget:
            lines.append("Source JSON excerpt (untrusted research evidence):\n" + _clip(detail["json_preview"], min(2000, notes_budget)))
        if detail.get("notes") and notes_budget:
            lines.append("research notes (excerpt):\n" + _clip(detail["notes"], notes_budget))
        return "\n".join(lines)

    @staticmethod
    def short_digest(mid, key, title, origin, info):
        """摘要级材料（同策略版本 / 检索命中）：只有口径和主要指标。"""
        parts = [f"[{mid}] {title}", f"identity: {key}; included as {origin}; summary only, full record not loaded",
                 f"type: {_TYPE_LINE.get(info.get('report_type'), info.get('report_type'))}"]
        window = f"{_text_day(info.get('start'))} → {_text_day(info.get('end'))}"
        config = ", ".join(f"{k} {info[k]}" for k in ("symbol", "timeframe", "initial_cash", "leverage",
                                                      "position_size_percent", "fee_rate_percent", "slippage_percent")
                           if info.get(k) not in (None, ""))
        parts.append(f"window: {window}" + (f"; run config: {config}" if config else ""))
        metrics = ", ".join(f"{k} {_num(info[k])}" for k in ("total_return_pct", "annual_return_pct", "max_drawdown_pct",
                                                             "sharpe_ratio", "trade_count", "bh_return_pct") if _finite(info.get(k)))
        if metrics:
            parts.append("metrics: " + metrics)
        if info.get("summary"):
            parts.append("summary: " + _clip(info["summary"], 400))
        return "\n".join(parts)

    # ---- 同策略版本
    def siblings(self, ref, detail):
        if ref["kind"] == "run":
            thread = detail.get("thread")
            out = []
            for s in records.list_summaries(self.library.folders()):
                if s["thread"] == thread and s["id"] != ref["run_id"]:
                    out.append(({"kind": "run", "run_id": s["id"], "key": "run:" + s["id"]},
                                f"{s['title']} · v{s['version']}", {**s, "report_type": "backtest", "summary": s.get("turn_text")}))
            return out[-_MAX_SIBLINGS:]
        head = str(detail.get("title") or "").split(" · ")[0]
        out = []
        for doc in self.catalog():
            r = doc["ref"]
            if r["kind"] == "library" and r["source_id"] == ref["source_id"] and r["report_id"] != ref["report_id"] \
                    and doc["title"].split(" · ")[0] == head:
                out.append((r, doc["title"], doc))
        return out[:_MAX_SIBLINGS]

    # ---- 检索索引（标题 + 摘要），30 秒内复用
    def catalog(self):
        with self._lock:
            stamp, docs = self._catalog
            if time.time() - stamp < 30:
                return docs
        docs = []
        for s in records.list_summaries(self.library.folders()):
            docs.append({"ref": {"kind": "run", "run_id": s["id"], "key": "run:" + s["id"]},
                         "title": f"{s['title']} · v{s['version']}", "source_title": "", "report_type": "backtest",
                         **{k: s.get(k) for k in ("symbol", "timeframe", "start", "end", "initial_cash", "leverage",
                                                  "position_size_percent", "fee_rate_percent", "slippage_percent",
                                                  "total_return_pct", "annual_return_pct", "max_drawdown_pct",
                                                  "sharpe_ratio", "trade_count", "bh_return_pct", "timestamp")},
                         "summary": s.get("turn_text") or s.get("prompt_head") or ""})
        for source in self.library.sources():
            if source.get("missing"):
                continue
            try:
                reports = self.library.list_reports(source["id"])["reports"]
            except (OSError, ValueError, KeyError):
                continue
            for item in reports:
                try:
                    raw = read_json(Path(item["path"]))
                except (OSError, ValueError):
                    raw = {}
                p, m = raw.get("params") or {}, raw.get("metrics") or {}
                research = raw.get("research") or {}
                kind = research.get("result_kind") if research.get("result_kind") in RESULT_KINDS else (
                    "evidence" if item.get("kind") == "evidence" else "report")
                docs.append({
                    "ref": {"kind": "library", "source_id": source["id"], "report_id": item["id"],
                            "key": f"lib:{source['id']}:{item['id']}"},
                    "title": item["title"], "source_title": source["title"], "report_type": kind,
                    "symbol": p.get("symbol"), "timeframe": p.get("timeframe"), "initial_cash": p.get("initial_cash"),
                    "start": p.get("actual_start"), "end": p.get("actual_end"),
                    "total_return_pct": m.get("total_return_pct"), "max_drawdown_pct": m.get("max_drawdown_pct"),
                    "annual_return_pct": m.get("annual_return_pct"), "sharpe_ratio": m.get("sharpe_ratio"),
                    "bh_return_pct": raw.get("bh_return_pct"),
                    "summary": str(raw.get("summary") or raw.get("summary_text") or "")[:600],
                })
        with self._lock:
            self._catalog = (time.time(), docs)
        return docs

    def search(self, query, *, limit=30, exclude=()):
        terms = _terms(query)
        docs = [d for d in self.catalog() if d["ref"]["key"] not in exclude]
        if not terms:
            if str(query or "").strip():
                return []
            # 没输入关键词：最近的 QTBS 回测在前，再按来源里的顺序列外部报告
            native = [d for d in docs if d["ref"]["kind"] == "run"][::-1][:12]
            return native + [d for d in docs if d["ref"]["kind"] != "run"][:max(0, limit - len(native))]
        scored = []
        for doc in docs:
            title, summary = doc["title"].lower(), str(doc.get("summary") or "").lower()
            score = sum(3 if term in title else 1 if term in summary else 0 for term in terms)
            if score:
                scored.append((score, doc))
        scored.sort(key=lambda x: -x[0])
        return [doc for _, doc in scored[:limit]]


def _terms(text):
    s = str(text or "").lower()
    terms = set(_TERM_RE.findall(s))
    for run in _CJK_RE.findall(s):
        if len(run) == 1:
            terms.add(run)
        terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return terms


# ---------------------------------------------------------------- 回答的展示
def render_answer(text, numbers):
    """回答 markdown → 安全 HTML；[M1] 换成可点的角标（按材料编号，numbers: M1 → 1）。"""
    html = render_notes(text)

    def cite(match):
        mids = [m.strip().upper() for m in re.split(r"[,，、;；]", match.group(1))]
        out = "".join(f'<button type="button" class="cite" data-m="{mid}">{numbers[mid]}</button>'
                      for mid in mids if mid in numbers)
        return out or match.group(0)
    return _CITE_RE.sub(cite, html)


def cite_order(text, materials):
    """按回答里第一次出现的顺序给材料编号；没在正文出现、但列在引用里的排在后面。"""
    order = []
    for match in _CITE_RE.finditer(text or ""):
        for mid in re.split(r"[,，、;；]", match.group(1)):
            mid = mid.strip().upper()
            if mid in materials and mid not in order:
                order.append(mid)
    return order


# ---------------------------------------------------------------- 会话服务
class InquiryService:
    def __init__(self, store, library, jobs):
        self.store = store
        self.library = library
        self.jobs = jobs
        self.reader = MaterialReader(library)

    # ---- 引用
    def resolve(self, raw):
        ref = normalize_ref(raw)
        try:
            detail = self.reader.load(ref)
        except (KeyError, OSError, ValueError):
            raise InquiryError("material_unavailable") from None
        return self.reader.describe(ref, detail)

    def create(self, refs=(), scope="attached"):
        """新建会话。读不到的报告跳过（对比页里可能混着已移走的记录）；一份都读不到才报错。"""
        described = []
        for raw in refs or []:
            try:
                ref = self.resolve(raw)
            except InquiryError as e:
                if e.key != "material_unavailable":
                    raise
                continue
            if ref["key"] not in {r["key"] for r in described}:
                described.append(ref)
        if refs and not described:
            raise InquiryError("material_unavailable")
        return self.view(self.store.create(scope=scope, refs=described))

    def add_ref(self, session_id, raw):
        self.store.add_ref(session_id, self.resolve(raw))
        return self.view(session_id)

    # ---- 提问
    def _materials(self, session, question, trade=None):
        refs = [r for r in session["refs"] if r.get("active")]
        budget = 8000 if len(refs) <= 2 else 4000 if len(refs) <= 4 else 1500
        materials, details = [], {}
        for ref in refs:
            mid = f"M{len(materials) + 1}"
            try:
                detail = self.reader.load(ref)
            except (KeyError, OSError, ValueError):
                materials.append({"id": mid, "key": ref["key"], "ref": _plain(ref), "title": ref.get("title") or ref["key"],
                                  "origin": "attached", "version": None, "path": ref.get("path"), "missing": True,
                                  "text": f"[{mid}] {ref.get('title') or ref['key']}\nidentity: {ref['key']}\n"
                                          "status: this report can no longer be read (moved or removed); nothing is known about it now"})
                continue
            details[mid] = detail
            materials.append({"id": mid, "key": ref["key"], "ref": _plain(ref), "title": self.reader.title(detail),
                              "origin": "attached", "version": detail.get("_version"), "path": detail.get("_path"),
                              "range": ref.get("range"), "text": self.reader.digest(
                                  mid, ref, detail, notes_budget=budget, question=question, allow_all=len(refs) <= 2,
                                  selected=trade["index"] if trade and trade["key"] == ref["key"] else None)})
        seen = {m["key"] for m in materials}

        def extra(origin, items):
            for r, title, info in items:
                if r["key"] in seen:
                    continue
                seen.add(r["key"])
                mid = f"M{len(materials) + 1}"
                materials.append({"id": mid, "key": r["key"], "ref": _plain(r), "title": title, "origin": origin,
                                  "version": None, "text": self.reader.short_digest(mid, r["key"], title, origin, info)})

        if session["scope"] == "versions":
            for mid, detail in list(details.items()):
                ref = next(m["ref"] for m in materials if m["id"] == mid)
                extra("versions", self.reader.siblings({**ref, "key": ref_key(ref)}, detail))
        elif session["scope"] == "library":
            hits = self.reader.search(question, limit=_MAX_SEARCH, exclude=seen)
            extra("search", [(d["ref"], d["title"], d) for d in hits])
        return materials, details

    def ask(self, session_id, text, language="zh", focus=None, trade=None, deep=False):
        """focus：这次问题只针对的那份材料（报告键）；不给就针对全部附上的材料。
        trade：报告里选中的成交 {key, index}（index 与报告成交表的 # 一致，从 1 起）。"""
        session = self.store.get(session_id)
        active = {r["key"] for r in session["refs"] if r.get("active")}
        if not (isinstance(trade, dict) and trade.get("key") in active and isinstance(trade.get("index"), int)
                and trade["index"] > 0):
            trade = None
        hinted = any(question_hints(text))
        deep = bool(deep or trade or hinted)   # 附带成交、或问到具体日期 / 成交编号：自动深入核对
        materials, details = self._materials(session, text, trade)
        attached = [m for m in materials if m["origin"] == "attached"]
        target = next((m for m in attached if focus and m["key"] == focus), None)
        picked = None
        if trade:
            owner = next(m for m in attached if m["key"] == trade["key"])
            rows = self.reader.all_trades(details[owner["id"]]) if owner["id"] in details else []
            row = rows[trade["index"] - 1] if trade["index"] <= len(rows) else None
            if row:
                picked = {"key": trade["key"], "index": trade["index"], "m": owner["id"], "title": owner["title"],
                          "side": row.get("side"), "entry_time": str(row.get("entry_time") or "")[:16]}
        history = []
        for m in session["messages"]:
            if m["role"] == "user":
                pinned = (m.get("focus") or {}).get("title")
                chosen = m.get("trade") or {}
                lead = (f"（只问 {pinned}）" if pinned else "") + (f"（选中成交 #{chosen['index']} {chosen.get('entry_time', '')}）" if chosen else "")
                history.append({"role": "user", "text": lead + m["text"]})
            elif m["role"] == "assistant":
                history.append({"role": "assistant", "text": m["text"]})
        result = answer_inquiry(text, [{"id": m["id"], "text": m["text"]} for m in materials],
                                history=history, language=language,
                                focus=target["id"] if target else None, attached=[m["id"] for m in attached],
                                selected=f"{picked['m']} #{picked['index']}" if picked else None, deep=deep)
        by_id = {m["id"]: m for m in materials}
        citations = [{**c, "key": by_id[c["m"]]["key"]} for c in result["citations"]]
        draft = self._draft(result.get("draft"), by_id, details)
        snapshot = [{k: m.get(k) for k in ("id", "key", "ref", "title", "origin", "version", "path", "range", "missing")}
                    for m in materials]
        title = text.strip().splitlines()[0][:60]
        self.store.add_messages(session_id, [
            {"role": "user", "text": text, "focus": {"key": target["key"], "title": target["title"]} if target else None,
             "trade": {k: v for k, v in picked.items() if k != "m"} if picked else None},
            {"role": "assistant", "text": result["answer"], "citations": citations, "unknowns": result["unknowns"],
             "draft": draft, "materials": snapshot, "scope": session["scope"], "model": result.get("model"), "deep": deep},
        ], title=title)
        return self.view(session_id)

    def _draft(self, raw, by_id, details):
        if not raw:
            return None
        parent = by_id.get(raw["parent"])
        detail = details.get(raw["parent"])
        if not parent:
            return None
        p = (detail or {}).get("params") or {}
        symbol = p.get("symbol")
        if symbol and "+" in str(symbol):   # 多标的策略：标的写死在代码里，配置里填第一个
            symbol = (p.get("route_symbols") or [None])[0]
        base = {
            "symbol": symbol, "timeframe": p.get("timeframe"),
            "start": _text_day(p.get("requested_start") or p.get("actual_start")) if (p.get("requested_start") or p.get("actual_start")) else None,
            "end": str(p.get("requested_end"))[:10] if p.get("requested_end") else None,
            **{k: p.get(k) for k in ("initial_cash", "leverage", "position_size_percent", "fee_rate_percent", "slippage_percent")},
        }
        changes = {k: {"from": base.get(k), "to": v} for k, v in raw["changes"].items() if base.get(k) != v}
        missing = []
        if not detail:
            missing.append("record")
        else:
            if not (detail.get("code") or "").strip():
                missing.append("code")
            if not base["symbol"] or not base["timeframe"]:
                missing.append("config")
        runnable = not missing and bool(changes)
        return {
            "parent": {"m": parent["id"], "key": parent["key"], "ref": parent["ref"], "title": parent["title"],
                       "version": parent.get("version"), "report_type": _report_type(detail) if detail else None},
            "title": raw.get("title") or "", "hypothesis": raw.get("hypothesis") or "",
            "changes": changes, "strategy_change": raw.get("strategy_change") or "", "compare": raw.get("compare") or [],
            "base": base, "runnable": runnable, "missing": missing, "status": "draft",
            "thread_id": (detail or {}).get("thread") if parent["ref"]["kind"] == "run" else None,
        }

    # ---- 草稿 → 回测任务
    def run_draft(self, session_id, message_id, language="zh"):
        message = self.store.message(session_id, message_id)
        draft = message.get("draft")
        if not draft or not draft.get("runnable"):
            raise InquiryError("draft_not_runnable")
        if draft.get("status") in ("submitted", "done"):
            return self.view(session_id)
        ref = {**draft["parent"]["ref"]}
        ref["key"] = ref_key(ref)
        try:
            detail = self.reader.load(ref)
        except (KeyError, OSError, ValueError):
            raise InquiryError("material_unavailable") from None
        cfg = {k: v for k, v in draft["base"].items() if v not in (None, "")}
        cfg.update({k: c["to"] for k, c in draft["changes"].items()})
        if ref["kind"] == "run":
            thread_id, title = detail.get("thread"), detail.get("title")
        else:
            strategy = self.library.create_strategy(f"{detail.get('title') or 'report'} · 复跑")
            thread_id, title = strategy["id"], strategy["title"]
        review = detail.get("review") or None
        payload = {
            "thread_id": thread_id, "thread_title": title, "turn_text": "@@inquiry",
            "description": detail.get("prompt") or "", "code": detail.get("code") or "",
            "rules": detail.get("rules") or None, "cfg": cfg, "language": language,
            "review": {k: review.get(k) for k in ("match_score", "match_summary", "summary_key")} if review else None,
            "lineage": {"parent": {"key": ref["key"], "ref": _plain(ref), "title": draft["parent"]["title"],
                                   "version": detail.get("_version")},
                        "inquiry_id": session_id, "message_id": message_id,
                        "changes": {k: c["to"] for k, c in draft["changes"].items()}},
        }
        job = self.jobs.submit("rerun", payload)
        draft.update(status="submitted", job_id=job.id, thread_id=thread_id, submitted=time.time(), error="")
        self.store.update_payload(message_id, _payload(message))
        return self.view(session_id)

    def _refresh_draft(self, message):
        draft = message.get("draft")
        if not draft or draft.get("status") != "submitted":
            return False
        job = self.jobs.get(draft.get("job_id") or "")
        if job is None:
            # 服务重启过：任务表没了，但回测可能已经落档（记录里带着来源问询的消息编号）
            landed = next((s for s in records.list_summaries(self.library.folders())
                           if s.get("lineage_message") == message["id"]), None)
            if landed:
                draft.update(status="done", run_id=landed["id"])
            else:
                draft.update(status="lost")
            return True
        info = job.to_dict()
        if info["run_id"]:
            draft.update(status="done", run_id=info["run_id"])
            return True
        if info["status"] in ("error", "cancelled"):
            draft.update(status="failed", error=info["error"] or info["status"])
            return True
        draft["job"] = {"status": info["status"], "steps": info["steps"]}
        return False

    # ---- 展示
    def view(self, session_id):
        session = self.store.get(session_id)
        summaries = None
        for message in session["messages"]:
            if message["role"] != "assistant":
                continue
            if self._refresh_draft(message):
                self.store.update_payload(message["id"], _payload(message))
            draft = message.get("draft")
            if draft and draft.get("run_id"):
                if summaries is None:
                    summaries = {s["id"]: s for s in records.list_summaries(self.library.folders())}
                draft["result"] = _metrics(summaries.get(draft["run_id"]))
                parent = draft["parent"]["ref"]
                draft["parent_result"] = _metrics(summaries.get(parent.get("run_id"))) if parent["kind"] == "run" else None
            materials = {m["id"]: m for m in message.get("materials") or []}
            for m in materials.values():
                current = self.reader.version(m.get("path")) if m.get("version") else None
                m["stale"] = bool(m.get("version")) and current != m["version"]
            order = cite_order(message["text"], materials)
            for c in message.get("citations") or []:
                if c["m"] not in order:
                    order.append(c["m"])
            numbers = {mid: i + 1 for i, mid in enumerate(order)}
            message["html"] = render_answer(message["text"], numbers)
            message["numbers"] = numbers
            for c in message.get("citations") or []:
                m = materials.get(c["m"]) or {}
                c.update(n=numbers.get(c["m"]), title=m.get("title"), origin=m.get("origin"), ref=m.get("ref"),
                         stale=m.get("stale", False))
            for m in materials.values():
                m.pop("path", None)
        for ref in session["refs"]:
            ref.pop("path", None)
        return session


def _plain(ref):
    return {k: ref[k] for k in ("kind", "run_id", "source_id", "report_id") if k in ref}


def _payload(message):
    return {k: v for k, v in message.items()
            if k not in ("id", "role", "text", "created", "html", "numbers")}


def _metrics(summary):
    if not summary:
        return None
    keys = ("total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe_ratio", "trade_count",
            "net_win_rate", "bh_return_pct", "version", "title", "thread", "robustness_pending")
    return {k: summary.get(k) for k in keys}
