"""后台任务：生成 → 审查 → 回测 → 稳健性。前端轮询 GET /api/jobs/{id} 看进度。

两条线程池：
- 主流水线（生成/审查/回测）一次只跑一个，保证 AI 调用与回测按提交顺序进行；
- 稳健性单独一个池：上一次的稳健性还在算时，下一次生成/回测不用排队等它。

回测一完成就落档（robustness_pending=True）并把 run_id 交给前端展示；稳健性算完后
原地重写同一条记录。任何一步失败都只影响这一个任务，错误原文给到前端。
"""

import math
import os
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote

import pandas as pd

from module.AI.api_config import LANGUAGE_DISPLAY_NAMES
from module.AI.deepseek_code_generator import generate_strategy_code_with_deepseek
from module.AI.deepseek_strategy_reviewer import review_strategy_code_with_deepseek
from module.analysis import result_audit
from module.analysis.robustness import RobustnessCancelled, run_full_analysis, suggest_workers
from module.modules import run_history
from module.modules.backtest_metrics import drawdown_trace
from module.modules.market_data_validation import OHLC_COLUMNS, price_fingerprint
from module.modules.data_panel import list_local_symbols
from module.Strategy.backtest_runner import InsufficientKlinesError, clip_input_window, load_for_backtest, run_prepared
from module.Strategy.behavior_check import format_behavior_summary, run_behavior_check
from module.Strategy.strategy_loader import save_strategy_code_audit

from server import market, records, robustness_view
from server.catalog_backtest import prepare_catalog_run
from server.portfolio_report import from_engine, summarize_portfolio
from server.data_catalog import DatasetKey, native_id
from server.i18n import msg

STEP_LABELS = {
    "generate": "生成策略代码",
    "review": "审查：意图匹配 · 行为检查 · 未来函数",
    "check": "行为检查（合成数据上试跑）",
    "backtest": "运行回测",
    "robustness": "稳健性检验（样本内外 + walk-forward）",
}
_MAX_JOBS_KEPT = 60
# walk-forward 寻优候选组合上限：超出时按固定种子抽样（报告里如实标注）。
# 7 个参数各 3 个值 = 2187 组，穷举要跑上万次回测（单线程数小时）。
ROBUSTNESS_MAX_COMBOS = 256


def lookahead_issue(behavior):
    """行为检查的截断探针发现用到未来数据时，返回第一处问题；否则 None。"""
    probe = (behavior or {}).get("lookahead") or {}
    if behavior and behavior.get("ok") and probe.get("ok") is False and probe.get("issues"):
        return probe["issues"][0]
    return None


def _fmt(value):
    return "NaN" if value is None else f"{value:.6g}"


def lookahead_feedback(issue):
    """给代码生成器的修正要求（中文，拼在用户描述后面）。"""
    return ("\n\n【上一版代码的问题，必须修正】截断检查发现用到了未来数据：在 "
            f"{issue['bar']} 这一根，只给到这根为止的数据时 {issue['column']} = {_fmt(issue['truncated'])}，"
            f"给全量数据时 = {_fmt(issue['full'])}。第 i 行的 target_position 和触发价只能用第 i 根及之前的数据；"
            "不要用全样本均值/标准差/分位数、未来高低点或任何依赖之后 K 线的写法。")


class JobError(Exception):
    """可直接展示给用户的失败原因：消息键 + 参数，按请求语言翻译（server/i18n.py）。"""

    def __init__(self, key, **params):
        super().__init__(key)
        self.key, self.params = key, params

    def text(self, lang="zh"):
        return msg(self.key, lang, **self.params)


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, kind: str, payload: dict):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.payload = payload
        self.status = "queued"
        steps = ["generate", "review"] if kind == "full" else ["check"]
        self.steps = [{"key": k, "label": STEP_LABELS[k], "status": "pending", "detail": ""}
                      for k in steps + ["backtest", "robustness"]]
        self.error = ""
        self.run_id = None
        self.review = None
        self.code = payload.get("code") or ""
        self.created = time.time()
        self.cancel_event = threading.Event()
        self.robust_stop = threading.Event()   # 只停稳健性（回测结果已落档）
        self._lock = threading.Lock()

    def step(self, key, status, detail=""):
        with self._lock:
            for s in self.steps:
                if s["key"] == key:
                    s["status"] = status
                    if detail:
                        s["detail"] = detail

    def check_cancel(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def to_dict(self):
        with self._lock:
            thread = self.payload.get("thread_id")
            report = f"/#/studio/{quote(str(thread), safe='')}?run={self.run_id}" if self.run_id and thread else None
            return {
                "id": self.id, "kind": self.kind, "status": self.status, "error": self.error,
                "steps": [dict(s) for s in self.steps], "run_id": self.run_id,
                "review": self.review, "code": self.code if self.kind == "full" else "",
                "job_url": f"/api/jobs/{self.id}", "report_url": report,
                "run_api_url": f"/api/runs/{self.run_id}" if self.run_id else None,
            }


def _validate_cfg(cfg: dict) -> dict:  # noqa: C901
    """运行配置校验（与旧界面 validate_backtest_params 同口径）。"""
    def num(key, default):
        v = cfg.get(key, default)
        if v is None or v == "":
            return float(default)
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise JobError("not_number", key=key)
        if f != f or f in (float("inf"), float("-inf")):
            raise JobError("not_number", key=key)
        return f

    symbol = str(cfg.get("symbol") or "BTCUSDT").strip().upper() or "BTCUSDT"
    timeframe = cfg.get("timeframe") or "4h"
    if timeframe not in ("1m", "5m", "15m", "1h", "4h", "1d"):
        raise JobError("bad_timeframe", tf=timeframe)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start = str(cfg.get("start") or "2017-01-01")[:10]
    end = str(cfg.get("end") or today)[:10]
    for d in (start, end):
        try:
            datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            raise JobError("bad_date", d=d)
    if start < "2017-01-01":
        raise JobError("start_too_early")
    if end < start:
        raise JobError("end_before_start")
    cash = num("initial_cash", 1000)
    lev = num("leverage", 1)
    pos = num("position_size_percent", 100)
    fee = num("fee_rate_percent", 0.05)
    slip = num("slippage_percent", 0)
    if cash <= 0:
        raise JobError("cash_positive")
    if not lev.is_integer() or lev < 0 or lev > 200:
        raise JobError("leverage_int")
    if pos < 0 or pos > 100:
        raise JobError("position_range")
    if fee < 0 or slip < 0:
        raise JobError("cost_negative")
    lev = int(lev)
    return {"symbol": symbol, "timeframe": timeframe, "start": start, "end": end,
            "initial_cash": cash, "leverage": lev, "effective_leverage": 1 if lev == 0 else lev,
            "position_size_percent": pos, "fee_rate_percent": fee, "slippage_percent": slip}


def _to_unix(t) -> int | None:
    try:
        ts = pd.Timestamp(t)
    except (ValueError, TypeError):
        return None
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return int((ts - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1))


def _buy_and_hold(prepared, data_index) -> float | None:
    """同区间买入持有（多标的取等权平均），口径：首根开盘 → 末根收盘。"""
    frames = list(prepared["data"].values()) if prepared["route_version"] == 2 else [prepared["df"]]
    rets = []
    for df in frames:
        sub = df.loc[(df.index >= data_index[0]) & (df.index <= data_index[-1]), ["open", "close"]].dropna()
        if len(sub) != len(data_index):
            return None
        if len(sub) and sub["open"].iloc[0]:
            rets.append(float(sub["close"].iloc[-1]) / float(sub["open"].iloc[0]) - 1)
    return sum(rets) / len(rets) * 100 if rets else None


def _summary_text(cfg, run, metrics):
    m = metrics
    def f(v, d=2):
        return "—" if not isinstance(v, (int, float)) else f"{v:.{d}f}"
    return "\n".join([
        "回测完成。", "",
        f"交易标的：{run['display_symbol']}", f"周期：{cfg['timeframe']}",
        f"起始时间：{run['actual_start']}", f"结束时间：{run['equity_end']}", f"K线数量：{run['equity_count']}", "",
        f"初始资金：{f(cfg['initial_cash'])}", f"杠杆倍数：{cfg['leverage']}x",
        f"仓位比例：{f(cfg['position_size_percent'])}%", f"手续费率：{f(cfg['fee_rate_percent'], 4)}%",
        f"滑点：{f(cfg['slippage_percent'], 4)}%", "",
        f"最终权益：{f(m.get('final_equity'))}", f"总收益率：{f(m.get('total_return_pct'))}%",
        f"年化收益：{f(m.get('annual_return_pct'))}%", f"最大回撤：{f(m.get('max_drawdown_pct'))}%",
        f"夏普比率：{f(m.get('sharpe_ratio'))}", f"交易次数：{m.get('trade_count', '—')}",
        f"净胜率：{f(m.get('net_win_rate'))}%",
    ])


class JobManager:
    def __init__(self, destination=None, catalog=None):
        self._destination = destination
        self._catalog = catalog
        self._jobs: dict = {}
        self._lock = threading.Lock()
        self._main = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qtbs-job")
        self._robust = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qtbs-robust")

    def submit(self, kind: str, payload: dict) -> Job:
        if kind not in ("full", "rerun"):
            raise ValueError(kind)
        cfg = _validate_cfg(payload.get("cfg") or {})   # 先校验，参数错误同步返回 400
        if kind == "full" and not (payload.get("description") or "").strip():
            raise JobError("empty_description")
        if kind == "rerun" and not (payload.get("code") or "").strip():
            raise JobError("empty_code")
        job = Job(kind, {**payload, "cfg": cfg})
        with self._lock:
            self._jobs[job.id] = job
            if len(self._jobs) > _MAX_JOBS_KEPT:
                for old in sorted(self._jobs.values(), key=lambda j: j.created)[: len(self._jobs) - _MAX_JOBS_KEPT]:
                    if old.status not in ("queued", "running"):
                        self._jobs.pop(old.id, None)
        self._main.submit(self._run_main, job)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if not job or job.status not in ("queued", "running"):
            return False
        job.cancel_event.set()
        return True

    def stop_robustness(self, run_id: str) -> bool:
        """停止某条记录正在进行的稳健性检验（回测结果保留）。"""
        with self._lock:
            job = next((j for j in self._jobs.values() if j.run_id == run_id and j.status == "running"), None)
        if job is None:
            return False
        job.robust_stop.set()
        return True

    def active(self) -> list:
        """还在排队 / 运行的任务（刷新页面后前端据此恢复进度卡）。"""
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.status in ("queued", "running")]
        return [{**j.to_dict(), "thread_id": j.payload.get("thread_id"), "thread_title": j.payload.get("thread_title"),
                 "turn_text": j.payload.get("turn_text"), "created": j.created} for j in sorted(jobs, key=lambda j: j.created)]

    # ------------------------------------------------------------------
    def _fail(self, job, key, message):
        job.step(key, "error", message)
        for s in job.steps:
            if s["status"] == "pending":
                s["status"] = "skipped"
        job.error = message
        job.status = "error"

    def _run_main(self, job: Job):
        job.status = "running"
        p = job.payload
        cfg = p["cfg"]
        lang = p.get("language") or "zh"
        current = None
        try:
            if job.kind == "full":
                current = "generate"
                job.check_cancel()
                job.step("generate", "running")
                feedback = ""
                for attempt in range(2):
                    try:
                        code = generate_strategy_code_with_deepseek(
                            user_text=p["description"] + feedback, market="加密货币", symbol=cfg["symbol"],
                            timeframe=cfg["timeframe"], language=LANGUAGE_DISPLAY_NAMES.get(lang, "简体中文"),
                            allow_short=False, initial_cash=cfg["initial_cash"],
                            fee_rate_percent=cfg["fee_rate_percent"], slippage_percent=cfg["slippage_percent"],
                            available_symbols=list_local_symbols(),
                        )
                    except Exception as e:
                        raise JobError("generate_failed", e=e)
                    behavior = run_behavior_check(code)
                    issue = lookahead_issue(behavior)
                    if not issue or attempt:
                        break
                    # 生成的代码用到了未来数据：带着具体问题重写一次
                    job.step("generate", "running", {"key": "retry_lookahead"})
                    feedback = lookahead_feedback(issue)
                    job.check_cancel()
                job.code = code
                job.step("generate", "done", {"key": "lines", "n": len(code.splitlines())})
                if issue:
                    raise JobError("lookahead_detected", bar=issue["bar"], column=issue["column"],
                                   full=_fmt(issue["full"]), truncated=_fmt(issue["truncated"]))

                current = "review"
                job.check_cancel()
                job.step("review", "running")
                try:
                    review = review_strategy_code_with_deepseek(
                        user_strategy_text=p["description"], generated_code=code, language=lang,
                        behavior_summary=format_behavior_summary(behavior))
                except Exception as e:
                    review = {"match_score": None, "match_summary": str(e)[:300], "summary_key": "failed", "failed": True}
                review["behavior"] = behavior
                review = run_history._json_safe(review)
                job.review = review
                score = review.get("match_score")
                job.step("review", "done", {"key": "match", "n": int(score)} if isinstance(score, (int, float)) else {"key": "review_failed"})
            else:
                code = p["code"]
                current = "check"
                job.step("check", "running")
                behavior = run_behavior_check(code)
                review = dict(p.get("review") or {}) or {"match_score": None, "match_summary": "", "summary_key": "manual"}
                review["behavior"] = behavior
                review = run_history._json_safe(review)
                job.review = review
                job.step("check", "done" if behavior.get("ok") else "error",
                         {"key": "check_ok"} if behavior.get("ok")
                         else {"key": "check_failed", "text": str(behavior.get("error", ""))[:200]})
                issue = lookahead_issue(behavior)
                if issue:
                    raise JobError("lookahead_detected", bar=issue["bar"], column=issue["column"],
                                   full=_fmt(issue["full"]), truncated=_fmt(issue["truncated"]))

            current = "backtest"
            job.check_cancel()
            job.step("backtest", "running")
            path, prepared, engine_params, run = self._backtest(job, code, cfg, review)
            job.step("backtest", "done", {"key": "bars", "n": run["kline_count"]})
        except Cancelled:
            job.status = "cancelled"
            for s in job.steps:
                if s["status"] in ("pending", "running"):
                    s["status"] = "skipped"
            return
        except JobError as e:
            self._fail(job, current, e.text(lang))
            return
        except Exception as e:  # 兜底：真实原因给到前端，堆栈打到控制台
            traceback.print_exc()
            self._fail(job, current, f"{type(e).__name__}: {e}")
            return

        job.step("robustness", "running")
        self._robust.submit(self._run_robustness, job, path, code, prepared, engine_params, run, cfg)

    def _backtest(self, job, code, cfg, review):
        p = job.payload
        try:
            destination = self._destination(p.get("thread_id")) if self._destination else None
        except (OSError, ValueError) as e:
            raise JobError("backtest_failed", e=e)
        save_strategy_code_audit(code)
        engine_params = dict(
            initial_cash=cfg["initial_cash"], fee_rate=cfg["fee_rate_percent"] / 100,
            slippage=cfg["slippage_percent"] / 100, leverage=cfg["effective_leverage"],
            position_size=cfg["position_size_percent"] / 100,
        )
        try:
            binding = p.get("data_binding")
            replay = p.get("replay_window")
            if binding:
                prepared = prepare_catalog_run(self._catalog, code, cfg, binding)
            elif replay:
                lo, hi = replay["start"], replay["end"]
                options = {"data_dir": market.FUTURES_DATA_DIR, "price_market": "perpetual"} if replay["futures"] else {}
                prepared = load_for_backtest(code, cfg["symbol"], cfg["timeframe"], lo.date().isoformat(),
                                             hi.date().isoformat(), auto_fetch=False, **options)
                prepared = clip_input_window(prepared, lo, hi)
                index = next(iter(prepared["data"].values())).index if prepared["route_version"] == 2 else prepared["df"].index
                if (len(index) != replay["count"] or not len(index) or
                        pd.to_datetime(index[0], utc=True) != lo or pd.to_datetime(index[-1], utc=True) != hi):
                    raise ValueError("本地行情无法还原原报告的输入窗口和 K 线数量。")
            else:
                options = {"auto_fetch": False} if p.get("local_only") else {}
                prepared = load_for_backtest(code, cfg["symbol"], cfg["timeframe"], cfg["start"], cfg["end"], **options)
            run = run_prepared(prepared, engine_params, min_klines=100)
        except InsufficientKlinesError as e:
            raise JobError("too_few_bars", n=e.kline_count)
        except Exception as e:
            raise JobError("backtest_failed", e=e)

        result = run["result"]
        metrics = result["metrics"]
        curve = result.get("equity_curve", [])
        # 二次审核：截断探针 + clean-room 独立重算 + 账目 / 成交价对账（留档建好后再补展示一致性）
        try:
            audit = result_audit.audit_backtest(prepared, run, engine_params, strategy_code=code)
        except Exception as e:
            raise JobError("backtest_failed", e=f"回测结果复核未完成：{e}") from e
        equity = [pt.get("equity_close") for pt in curve]
        series = [[_to_unix(pt.get("time")), pt.get("equity_close")] for pt in curve]
        series = [x for x in series if x[0] is not None and isinstance(x[1], (int, float))]
        _, _, _, drawdowns = drawdown_trace(curve)
        risk_series = [[point[0], float(dd * 100)] for point, dd in zip(series, drawdowns) if math.isfinite(dd)]
        display_index = run["data_index"][:run["equity_count"]]
        price_frames = prepared["data"] if run["route_version"] == 2 else {run["route_symbols"][0]: prepared["df"]}
        price_fingerprints = {
            symbol: price_fingerprint(frame.reindex(display_index).dropna(subset=list(OHLC_COLUMNS), how="all"))
            for symbol, frame in price_frames.items()
        }
        ts_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        params = {
            "symbol": run["display_symbol"], "route_symbols": run["route_symbols"],
            "contract_version": run["route_version"], "timeframe": cfg["timeframe"],
            "requested_start": cfg["start"], "requested_end": cfg["end"],
            "actual_start": run["actual_start"], "actual_end": run["equity_end"],
            "input_end": run["actual_end"], "input_kline_count": run["kline_count"],
            "kline_count": run["equity_count"], "terminated_early": run["terminated_early"],
            "initial_cash": cfg["initial_cash"], "price_fingerprints": price_fingerprints,
            "drawdown_basis": "intrabar_envelope", "return_basis": "simple_no_flows",
            "leverage": cfg["leverage"], "effective_leverage": cfg["effective_leverage"],
            "position_size_percent": cfg["position_size_percent"],
            "fee_rate_percent": cfg["fee_rate_percent"], "slippage_percent": cfg["slippage_percent"],
            "trigger_timing": result_audit.TRIGGER_TIMING,   # 触发价按 v2.3 同行对齐口径回测
        }
        if binding:
            params.update(data_window_start_ms=binding["start_ms"], data_window_end_ms=binding["end_ms"],
                          data_binding_version="qtbs-data-v1", funding_policy=prepared["funding_policy"])
        market_type = "perpetual" if prepared.get("price_market") == "perpetual" else "spot"
        data_keys = [DatasetKey("binance", market_type, symbol, "kline", "1m") for symbol in run["route_symbols"]]
        data_sources = prepared.get("data_sources") or [
            {"dataset_id": native_id(key), "symbol": key.symbol, "kind": key.kind,
             "interval": cfg["timeframe"], "mutable": True} for key in data_keys
        ]
        benchmark_return = _buy_and_hold(prepared, display_index) if len(display_index) else None
        # 买入持有的权益序列，与 equity_series 逐点对齐（报告的持有线和「策略 / 持有」倍数用；
        # 本地 K 线之后被改动、或图上 K 线被抽样时，前端也能画出和这次回测同一份价格的持有线）
        benchmark_series = market.hold_series(prepared, [t for t, _ in series], cfg["initial_cash"]) \
            if benchmark_return is not None else []
        portfolio = None
        if binding or run["route_version"] == 2 or p.get("factors"):
            try:
                portfolio = from_engine(prepared, run, params, benchmark_return)
                if p.get("factors"):
                    portfolio["factors"] = p["factors"]
                summarize_portfolio(portfolio, series, params)
            except (ValueError, ArithmeticError) as e:
                raise JobError("backtest_failed", e=f"组合报告与原始回测不一致：{e}") from e

        record = run_history.build_run_record(
            prompt=p.get("description") or "", strategy_code=code, market="crypto", params=params,
            metrics=metrics, chart_file=None, timestamp_utc=ts_now,
            summary=_summary_text(cfg, run, metrics), trades=result.get("trades", []), equity=equity,
            robustness="", robustness_chart=None,
            extra={
                "thread_id": p.get("thread_id"), "thread_title": p.get("thread_title"),
                "turn_text": p.get("turn_text"), "rules": p.get("rules"), "review": review,
                "equity_series": series, "drawdown_series": risk_series, "series_original_count": len(curve),
                "bh_return_pct": benchmark_return, "benchmark_series": benchmark_series or None,
                "robustness_pending": True, "data_sources": data_sources, "lineage": p.get("lineage"),
            },
        )
        record["audit"] = result_audit.add_check(audit, result_audit.check_display(record, result))
        if record["audit"]["status"] == "failed":
            failures = [check["key"] for check in record["audit"]["checks"] if check["status"] == "failed"]
            raise JobError("backtest_failed", e="回测结果复核未通过：" + ", ".join(failures))
        output_dir = destination or records.runs_dir()
        os.makedirs(output_dir, exist_ok=True)
        path = run_history.save_managed_run(record, output_dir, equity=curve, trades=result.get("trades", []),
                                            fills=result.get("fills"), portfolio=portfolio)
        job.run_id = records.run_id_of(path)
        records.INFLIGHT[job.run_id] = {"done": 0, "total": None}
        return path, prepared, engine_params, run

    def _run_robustness(self, job, path, code, prepared, engine_params, run, cfg):
        try:
            updates = {}
            def progress(done, total):
                records.INFLIGHT[job.run_id] = {"done": done, "total": total}
                job.step("robustness", "running", {"key": "progress", "n": done, "total": total})

            try:
                report = run_full_analysis(
                    code, run["display_symbol"], cfg["timeframe"], run["actual_start"], run["actual_end"],
                    engine_params=engine_params, split_ratio=0.7, prepared=prepared,
                    workers=suggest_workers(prepared), max_combos=ROBUSTNESS_MAX_COMBOS,
                    progress=progress, should_stop=job.robust_stop.is_set)
                text = robustness_view.to_text(report)
                updates["robustness"] = text
                updates["robustness_report"] = robustness_view.from_report(report, text)
                job.step("robustness", "done", {"key": "done"})
            except RobustnessCancelled:
                updates["robustness"] = "稳健性分析已手动停止"
                updates["robustness_report"] = {"available": False, "reason": "稳健性分析已手动停止", "reason_key": "stopped"}
                job.step("robustness", "skipped", {"key": "stopped"})
            except Exception as e:
                traceback.print_exc()
                updates["robustness"] = f"稳健性分析失败：{e}"
                updates["robustness_report"] = {"available": False, "reason": f"稳健性分析失败：{e}"}
                job.step("robustness", "error", str(e)[:200])
            updates["robustness_pending"] = False
            run_history.update_run_record(path, lambda record: record.update(updates))
        except Exception as e:
            traceback.print_exc()
            job.step("robustness", "error", f"写回记录失败：{e}")
        finally:
            records.INFLIGHT.pop(job.run_id, None)
        job.status = "done"
