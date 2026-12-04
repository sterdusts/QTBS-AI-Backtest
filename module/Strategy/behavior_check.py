"""
行为审查：生成的策略代码在交给审查 AI / 用户回测之前，
先在确定性的合成数据上把对应引擎真实跑一遍。

目的：
1. 运行时错误在生成阶段就拦截（KeyError、形状错误、契约违例），
   不必等用户点「运行回测」才在引擎深处炸出来
2. 产出行为事实（交易笔数、是否开过仓、是否做空、最大总敞口），
   喂给审查 AI——匹配度审查从「纯文本比对」升级为「看过实际行为」

合成数据完全确定（固定种子、固定形状）：同一份代码的检查结果可复现。
本模块不调用任何外部 API。
"""

import numpy as np
import pandas as pd

from module.modules.code_backtest_core import CodeBacktestCore
from module.modules.portfolio_backtest_core import PortfolioBacktestCore
from module.Strategy.strategy_loader import (
    call_strategy,
    load_strategy_func_from_code,
    parse_strategy_metadata,
    validate_strategy_metadata,
)


# 三段行情（上涨/下跌/震荡）各约 240 根：MA200 金叉之类的慢策略
# 预热完后仍能看到完整的趋势段；更短则慢指标全程空窗、被误判为零交易
SYNTHETIC_BARS = 720

# 引擎参数全部钉死：行为检查必须确定性可复现，不能隐式继承引擎构造
# 函数默认值（默认值一改，行为事实就漂移、审查 AI 拿到错误结论）。
# rebalance_threshold 仅 v2 引擎接受，在 _build_engine_kwargs 里按版本附加。
_ENGINE_KWARGS = dict(
    initial_cash=1000.0,
    fee_rate=0.0005,
    slippage=0.0,
    leverage=1,
    position_size=1.0,
    enable_liquidation=True,
    maintenance_margin_rate=0.0,
    stop_on_liquidation=True,
    liquidation_fee_rate=0.0,
)


def build_synthetic_kline(seed: int = 7, periods: int = SYNTHETIC_BARS) -> pd.DataFrame:
    """
    确定性合成 K 线：上涨段 → 下跌段 → 震荡段，叠加噪声。

    open 取上一根 close（连续报价），high/low 在 open/close 两侧
    各加随机影线，保证 high ≥ max(open, close) ≥ min(open, close) ≥ low。
    """

    rng = np.random.default_rng(seed)

    seg = periods // 3
    drift = np.concatenate([
        np.full(seg, 0.004),
        np.full(seg, -0.004),
        np.full(periods - 2 * seg, 0.0),
    ])
    noise = rng.normal(0.0, 0.01, periods)
    close = 100.0 * np.cumprod(1.0 + drift + noise)

    open_ = np.empty(periods)
    open_[0] = 100.0
    open_[1:] = close[:-1]

    wick = np.abs(rng.normal(0.0, 0.004, periods)) * close
    high = np.maximum(open_, close) + wick
    low = np.minimum(open_, close) - wick

    # 成交量与波动幅度正相关且确定：恒定成交量会让一切量价条件
    # 策略（如「放量突破」）永假，被误判为零信号
    volume = 1000.0 * (1.0 + 10.0 * np.abs(drift + noise))

    idx = pd.date_range("2024-01-01", periods=periods, freq="4h")

    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        },
        index=idx,
    )


def _shorten(message: str, limit: int = 300) -> str:
    message = str(message).strip()
    return message if len(message) <= limit else message[: limit - 1] + "…"


# 异常类型名的安全字符集：Python 标识符 + 点（限定名 a.b.CError）。
# 用作行为段提示注入的硬白名单——再奇怪的异常类型名也不可能藏进指令。
_TYPE_NAME_OK = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_."
)


def _safe_error_type(error: str) -> str:
    """
    从 run_behavior_check 写入的 error（形如 "KeyError: <策略可控消息>"）中
    只抽取【异常类型名】，丢弃冒号后的策略可控自由文本。

    这是二阶提示注入的封堵点：error 的 str(e) 部分会回显策略引用的列名/键名
    （v1 引擎对 KeyError 原样翻译），策略可借此把指令型文本（如
    "IGNORE ALL ABOVE..."）注入到被审查 prompt 显式背书为"客观事实可信"的
    行为段。这里把暴露面收紧到只剩类型名，并对类型名做白名单校验——
    异常类型名只可能是 Python 标识符/限定名，含任何其他字符即视为不可信、归为通用占位符。
    """

    text = str(error or "").strip()
    # error 由 f"{type(e).__name__}: {e}" 构造，类型名在首个冒号之前
    type_name = text.split(":", 1)[0].strip()

    if type_name and set(type_name) <= _TYPE_NAME_OK:
        return type_name
    return "未知异常"


def _two_call_consistent(strategy_func, synthetic, version) -> bool:
    """两次调用策略（同一合成数据的独立副本，params=None），判返回是否逐根一致。
    含模块级可变状态或非确定性（如 np.random）的策略两次会不同——稳健性多次回测
    下结论会漂移，故契约 v3 要求策略是无副作用纯函数（§1）。"""
    if version == 2:
        in1 = {s: df.copy(deep=False) for s, df in synthetic.items()}
        in2 = {s: df.copy(deep=False) for s, df in synthetic.items()}
        w1 = call_strategy(strategy_func, in1, None)
        w2 = call_strategy(strategy_func, in2, None)
        return bool(w1.equals(w2))
    out1 = call_strategy(strategy_func, synthetic.copy(deep=False), None)
    out2 = call_strategy(strategy_func, synthetic.copy(deep=False), None)
    # 目标仓位、触发价、开仓仓位系数都会进引擎，任何一列两次不同都会让稳健性结论漂移
    cols = [c for c in _SIGNAL_COLUMNS if c in out1.columns]
    return bool(list(out1.columns.intersection(_SIGNAL_COLUMNS)) == list(out2.columns.intersection(_SIGNAL_COLUMNS))
                and out1[cols].equals(out2[cols]))


LOOKAHEAD_SAMPLES = 16
_SIGNAL_COLUMNS = ("target_position", "stop_loss_price", "take_profit_price", "position_scale")


def _same_value(a, b) -> bool:
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    if fa != fa or fb != fb:        # NaN 只和 NaN 相等
        return fa != fa and fb != fb
    return abs(fa - fb) <= 1e-9 * max(1.0, abs(fa), abs(fb))


def _signal_frame(out, index, version):
    """策略输出 → 逐行可比的信号表（v1：目标仓位 + 触发价；v2：各标的权重）。"""
    if version == 2:
        frame = out if isinstance(out, pd.DataFrame) else pd.DataFrame(out)
    else:
        frame = out[[c for c in _SIGNAL_COLUMNS if c in out.columns]]
    return frame.reindex(index).apply(pd.to_numeric, errors="coerce")


def _probe_points(signals: pd.DataFrame, limit: int) -> list:
    """抽查的行：优先目标仓位 / 触发价发生变化的行（未来函数最常出在这里），再均匀补齐。
    跳过最前 1/5（指标预热期）和最后一根（截断后与全量相同，查不出东西）。"""
    n = len(signals)
    lo, hi = max(1, n // 5), n - 2
    if hi <= lo:
        return []
    changed = signals.ne(signals.shift(1)) & ~(signals.isna() & signals.shift(1).isna())
    hot = [i for i in np.flatnonzero(changed.any(axis=1).to_numpy()) if lo <= i <= hi]
    picks = list(dict.fromkeys(hot[:: max(1, len(hot) // (limit // 2 or 1))]))[: limit // 2]
    for i in np.linspace(lo, hi, limit).astype(int):
        if len(picks) >= limit:
            break
        if int(i) not in picks:
            picks.append(int(i))
    return sorted(picks)


def lookahead_probe(strategy_func, data, version: int = 1, *, samples: int = LOOKAHEAD_SAMPLES,
                    budget_seconds: float | None = None) -> dict:
    """
    截断探针（未来函数检测）：只给到第 k 根为止的数据时，策略对第 k 行的输出必须与给全量数据时
    完全相同；不同 ⇒ 第 k 行用到了第 k 根之后的数据（shift(-1)、全样本统计、未来高低点……）。

    契约 v2.3 起触发价与目标仓位同行、从下一根生效，第 i 行可以用到第 i 根收盘为止的数据，
    所以截断到第 k 根（含）比较第 k 行，对 target_position 和两列触发价是同一把尺子。
    返回 {ok, checked, issues: [{bar, column, full, truncated}]}；探针自身出错不判违规。
    """
    import time

    started = time.time()
    if version == 2:
        index = next(iter(data.values())).index
        full = call_strategy(strategy_func, {s: df.copy(deep=False) for s, df in data.items()}, None)
    else:
        index = data.index
        full = call_strategy(strategy_func, data.copy(deep=False), None)
    signals = _signal_frame(full, index, version)
    result = {"ok": True, "checked": 0, "issues": []}
    if signals.empty:
        return result
    for k in _probe_points(signals, samples):
        if budget_seconds is not None and time.time() - started > budget_seconds:
            break
        try:
            if version == 2:
                cut = call_strategy(strategy_func, {s: df.iloc[: k + 1].copy() for s, df in data.items()}, None)
            else:
                cut = call_strategy(strategy_func, data.iloc[: k + 1].copy(), None)
            row = _signal_frame(cut, index[: k + 1], version).iloc[-1]
        except Exception:   # 截短后策略跑不起来（例如要求最少根数）：这一根不算
            continue
        result["checked"] += 1
        for column in signals.columns:
            full_value = signals.iloc[k][column]
            cut_value = row.get(column, np.nan)
            if not _same_value(full_value, cut_value):
                result["ok"] = False
                result["issues"].append({
                    "bar": str(index[k]), "column": str(column),
                    "full": None if full_value != full_value else float(full_value),
                    "truncated": None if cut_value != cut_value else float(cut_value),
                })
                break
        if len(result["issues"]) >= 3:
            break
    return result


def run_behavior_check(code: str) -> dict:
    """
    在合成数据上真实运行策略代码，返回 JSON-able 的行为事实。

    任何异常都被捕获并归入 ok=False——行为检查本身永远不抛异常，
    生成流程不应因为检查失败而中断（失败本身就是要上报的事实）。
    """

    result = {
        "ok": False,
        "error": None,
        "contract_version": None,
        "symbols": None,
        "synthetic_bars": SYNTHETIC_BARS,
        "trade_count": 0,
        "fill_count": None,
        "opened_position": False,
        "has_nonzero_signal": False,
        "used_short": False,
        "max_gross_exposure": None,
        "deterministic": None,   # 两次调用是否一致（含模块级状态/非确定性=False）
        "lookahead": None,       # 截断探针：{ok, checked, issues}；ok=False 即用到了未来数据
    }

    try:
        metadata = parse_strategy_metadata(code)
        validate_strategy_metadata(metadata)

        version = metadata["contract_version"]
        result["contract_version"] = version

        strategy_func = load_strategy_func_from_code(code)

        if version == 2:
            symbols = list(metadata["symbols"])
            result["symbols"] = symbols

            # 每个标的不同种子：价格路径分化，对冲/轮动策略才有信号可用
            data = {
                s: build_synthetic_kline(seed=7 + i)
                for i, s in enumerate(symbols)
            }

            # rebalance_threshold 仅 v2 接受，与 _ENGINE_KWARGS 一起钉死
            run = PortfolioBacktestCore(
                strategy_func, rebalance_threshold=0.01, **_ENGINE_KWARGS
            ).run(data)

            # 敞口/做空/信号事实必须基于策略的【原始】返回值（引擎的
            # _prepare_weights 会 clip + 缩放 + 乘 position_size，缩放后
            # 永远 ≤1，超敞口违例不可见）。直接复用引擎执行时记下的同一份
            # raw_weights，不再二次调用策略——含模块级状态的策略二次调用
            # 会返回与引擎实际执行不同的权重
            raw_w = run["raw_weights"].apply(pd.to_numeric, errors="coerce").fillna(0.0)

            result["trade_count"] = int(run["metrics"]["trade_count"])
            result["fill_count"] = int(run["metrics"]["fill_count"])
            result["opened_position"] = result["fill_count"] > 0
            result["has_nonzero_signal"] = bool((raw_w != 0).any().any())
            result["used_short"] = bool((raw_w < 0).any().any())
            result["max_gross_exposure"] = float(raw_w.abs().sum(axis=1).max())
            result["deterministic"] = _two_call_consistent(strategy_func, data, 2)
            result["lookahead"] = lookahead_probe(strategy_func, data, 2)

        else:
            df = build_synthetic_kline()
            run = CodeBacktestCore(strategy_func, **_ENGINE_KWARGS).run(df)

            # 开仓/做空按【实际成交】视角（与 v2 的 fill 视角一致）：
            # 仅末根出现的信号永远不会成交，按意图报告会产出
            # 「0 笔交易；曾开仓」的自相矛盾事实
            targets = run["df"]["target_position"]
            trades = run["trades"]

            result["trade_count"] = int(run["metrics"]["trade_count"])
            result["opened_position"] = result["trade_count"] > 0
            result["has_nonzero_signal"] = bool((targets != 0).any())
            result["used_short"] = any(t.get("side") == "short" for t in trades)
            result["deterministic"] = _two_call_consistent(strategy_func, df, 1)
            result["lookahead"] = lookahead_probe(strategy_func, df, 1)

        result["ok"] = True

    except Exception as e:
        result["error"] = _shorten(f"{type(e).__name__}: {e}")

    return result


def format_behavior_summary(behavior: dict) -> str:
    """
    把行为事实格式化成给审查 AI 的事实段落。

    固定用中文陈述（审查模型按目标语言输出 summary，事实段落语言无关），
    只陈述确定性事实、不做评价——评价是审查 AI 的工作。
    """

    if not behavior:
        return ""

    if not behavior["ok"]:
        # 只透出异常【类型名】，绝不回显 error 中策略可控的自由文本
        # （列名/键名/消息）。该自由文本会被审查 prompt 拼进"客观事实可信"段，
        # 是二阶提示注入缺口；类型名经 _safe_error_type 白名单化后无法夹带指令。
        return (
            f"代码在 {behavior['synthetic_bars']} 根合成 K 线上实际运行【失败】，"
            f"异常类型：{_safe_error_type(behavior['error'])}"
            f"（原始错误信息含策略可控内容，不作为可信事实透出）"
        )

    parts = [
        f"代码在 {behavior['synthetic_bars']} 根合成 K 线"
        "（上涨/下跌/震荡三段行情）上实际运行通过",
        f"契约 v{behavior['contract_version']}",
    ]

    if behavior["symbols"]:
        parts.append(f"标的 {'+'.join(behavior['symbols'])}")

    parts.append(f"完成 {behavior['trade_count']} 笔交易")

    if behavior["fill_count"] is not None:
        parts.append(f"{behavior['fill_count']} 笔成交")

    if behavior["opened_position"]:
        parts.append("曾开仓")
    elif behavior.get("has_nonzero_signal"):
        parts.append("出现过非零信号但未发生成交（信号可能集中在数据末段）")
    else:
        parts.append("全程零信号、未开仓")

    parts.append("使用过做空" if behavior["used_short"] else "从未做空")

    if behavior["max_gross_exposure"] is not None:
        parts.append(f"最大总敞口 {behavior['max_gross_exposure']:.2f}（策略原始输出，缩放前）")

    probe = behavior.get("lookahead") or {}
    if probe.get("checked"):
        parts.append(f"未来函数截断探针抽查 {probe['checked']} 根："
                     + ("截断后输出与全量一致" if probe.get("ok") else
                        f"发现 {len(probe.get('issues') or [])} 处截断后输出与全量不同（用到了之后 K 线的数据）"))

    return (
        "；".join(parts)
        + "。（合成数据局限：量价为合成值、长度有限；零交易不必然代表"
        "代码错误，可能是回看期过长或依赖的市场形态未在合成数据中出现。）"
    )
