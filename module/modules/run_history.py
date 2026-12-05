"""
回测运行历史记录。

每次回测把【输入提示词 + 策略代码 + 参数 + 关键指标 + 图表文件路径】落成一份
自包含 JSON，便于事后追溯/复现，也为后续「历史查看」功能打基础（列目录即可枚举
全部历史，每条记录自带还原一次回测所需的全部信息）。

纯库、不依赖 Gradio。一次写一个带 UTC 时间戳 + 随机后缀的文件，不覆盖历史、并发安全。
JSON 严格合法（inf/NaN 归一为 null），方便将来任何前端/脚本直接解析。
"""

import gzip
import hashlib
import json
import math
import numbers
import os
import time
import threading

from module.modules.file_naming import build_timestamped_filename

# 历史记录目录（与图表 Past_data、代码留档 Past_data/strategy_code 同根）
RUN_HISTORY_DIR = "Past_data/runs"

# 记录 schema 版本（供将来历史查看器稳定消费，类比 CONTRACT_VERSION）
# run_v2：新增 trades + equity（降采样），供历史查看器原样重渲可视化仪表盘
# run_v3：新增 robustness（稳健性文字报告）+ robustness_chart（图表路径），随回测一并留档
RUN_RECORD_VERSION = "run_v3"

# 落盘上限：成交列表与权益曲线可能极大（分钟级高换手 / 数十万根权益点），
# 历史留档只为重渲仪表盘，故按显示需要封顶——仪表盘列表本就只展示前 300 条。
_MAX_STORED_TRADES = 500
_MAX_STORED_EQUITY = 600
# 新界面的报告图要按时间框选区间：另存一份带时间戳、点数更多的权益序列（可选字段）
_MAX_STORED_EQUITY_SERIES = 4000

# run_v3 之后新增的【可选】字段（新界面写入，旧记录没有，读取方一律按缺省处理）：
#   thread_id / thread_title  会话归属（同一策略的多个版本）
#   turn_text                 用户这一轮说的话（prompt 是交给生成器的完整描述）
#   rules                     用户确认过的结构化规则
#   review                    AI 审查结果 {match_score, match_summary, behavior}
#   robustness_report         结构化稳健性报告（robustness 仍保留文字版）
#   equity_series             [[unix秒, 权益], ...]，最多 _MAX_STORED_EQUITY_SERIES 点
#   bh_return_pct             同区间买入持有收益 %（多标的为等权平均）
#   robustness_pending        True = 回测已落档、稳健性还在后台计算（算完原地重写为 False）
OPTIONAL_RECORD_FIELDS = (
    "thread_id", "thread_title", "turn_text", "rules", "review",
    "robustness_report", "equity_series", "bh_return_pct", "robustness_pending", "data_sources",
    "lineage",   # 由问询的实验草稿生成时：父报告、来源问询与消息、改了哪些参数
    "audit",     # 二次审核结果（module/analysis/result_audit.py）
    "drawdown_series",  # [[unix seconds, conservative drawdown pct], ...]
    "series_original_count",
    "benchmark_series",  # [[unix秒, 买入持有权益 | null], ...]，与 equity_series 逐点对齐（同样降采样）
)


def _downsample(seq, max_points):
    """均匀抽样降采样，保留首尾点（权益曲线缩略图用，不追求逐点精确）。"""
    seq = list(seq) if seq else []
    n = len(seq)
    if n <= max_points or max_points <= 1:
        return seq
    step = n / max_points
    out = [seq[int(i * step)] for i in range(max_points)]
    out[-1] = seq[-1]   # 始终保留最终权益点
    return out


def sample_drawdown(points):
    sampled = _downsample(points, _MAX_STORED_EQUITY_SERIES)
    if points:
        trough = min(points, key=lambda point: point[1])
        if trough not in sampled:
            sampled = sorted([*sampled, trough])
    return sampled


def _json_safe(obj):
    """递归把 inf/NaN 归一为 None，保证 json.dump(allow_nan=False) 严格合法。
    用 numbers.Integral/Real 命中 numpy 标量（np.int64 等【不是】Python int 子类，
    否则会被 default=str 存成字符串 "5"）；bool 保留为 bool。"""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, numbers.Integral):
        return int(obj)
    if isinstance(obj, numbers.Real):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def build_run_record(
    *, prompt, strategy_code, market, params, metrics, chart_file, timestamp_utc,
    summary="", trades=None, equity=None, robustness="", robustness_chart=None,
    extra=None,
):
    """组装一条自包含历史记录（纯数据，不落盘）。params/metrics 为 JSON-able dict。

    metrics 是整套结构化指标（total_return_pct/annual_return_pct/sharpe_ratio/
    max_drawdown_pct/trade_count/胜率/盈亏比...，给程序消费）；summary 是 UI 里那段
    带语言标签的回测摘要原文（给人直接阅读），两者都存。

    trades / equity 用于历史查看器原样重渲可视化仪表盘（成交+订单卡片列表 +
    权益缩略曲线）：成交封顶 _MAX_STORED_TRADES，权益降采样到 _MAX_STORED_EQUITY。

    extra：新界面的可选字段（见 OPTIONAL_RECORD_FIELDS），白名单外的键忽略；
    equity_series 会降采样到 _MAX_STORED_EQUITY_SERIES 点。"""
    record = {
        "record_version": RUN_RECORD_VERSION,
        "timestamp_utc": timestamp_utc,
        "prompt": prompt or "",          # 直接粘贴代码回测时可能为空
        "strategy_code": strategy_code or "",
        "market": market,
        "params": params,
        "metrics": metrics,              # 结构化指标（收益率/年化/夏普/回撤/胜率...）
        "summary": summary or "",        # 人类可读回测摘要（与 UI 显示一致）
        "chart_file": chart_file,
        "trades": list(trades or [])[:_MAX_STORED_TRADES],   # 成交/片段（重渲卡片列表）
        "equity": _downsample(equity or [], _MAX_STORED_EQUITY),  # 权益缩略曲线
        "robustness": robustness or "",      # 稳健性分析文字报告（与回测同批，重渲历史用）
        "robustness_chart": robustness_chart,  # 稳健性一页图 HTML 路径（按需打开）
    }
    for key, value in (extra or {}).items():
        if key not in OPTIONAL_RECORD_FIELDS or value is None:
            continue
        if key in ("equity_series", "benchmark_series"):
            # 两条序列等长，同一个降采样取同样的下标，抽完仍逐点对齐
            value = _downsample(value, _MAX_STORED_EQUITY_SERIES)
        if key == "drawdown_series":
            value = sample_drawdown(value)
        record[key] = value
    return record


def save_run_record(record: dict, output_dir: str = RUN_HISTORY_DIR, file_path: str | None = None) -> str:
    """把一条记录写成 Past_data/runs/run_<UTC时间戳>_<随机后缀>.json，返回路径。

    file_path 给定时原地重写该文件（新界面先落回测结果、稳健性算完再补写同一条记录）。
    先写临时文件再原子替换，读方永远看不到半截 JSON。"""
    if file_path is None:
        os.makedirs(output_dir, exist_ok=True)
        file_path = os.path.join(output_dir, build_timestamped_filename("run", ".json"))
    tmp_path = file_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        # _json_safe 已把 inf/NaN 归一为 null，故 allow_nan=False 永不抛、且保证产出
        # 严格合法 JSON（默认 allow_nan=True 会写出非法的 Infinity/NaN 字面量）
        json.dump(_json_safe(record), f, ensure_ascii=False, indent=2, default=str, allow_nan=False)
    _replace_with_retry(tmp_path, file_path)
    return file_path


_UPDATE_LOCK = threading.Lock()


def update_run_record(path, update):
    """Merge independent audit/robustness updates into the latest durable record."""
    with _UPDATE_LOCK:
        record = load_run_record(path)
        update(record)
        save_run_record(record, file_path=str(path))
        return record


def save_managed_run(record, output_dir, *, equity, trades, fills=None, portfolio=None):
    """Publish complete detail files before publishing the workbench's summary JSON."""
    filename = build_timestamped_filename("run", ".json")
    stem = filename[:-5]
    record_path = os.path.join(output_dir, filename)
    artifacts = {}
    written = []
    try:
        details = {"equity": equity, "trades": trades}
        if fills is not None:
            details["fills"] = fills
        if portfolio is not None:
            details["portfolio"] = portfolio
        for key, value in details.items():
            name = f"{stem}_{key}.json.gz"
            path = os.path.join(output_dir, name)
            with gzip.open(path, "xt", encoding="utf-8") as stream:
                written.append(path)
                json.dump(_json_safe(value), stream, ensure_ascii=False, default=str, allow_nan=False)
            artifacts[key] = name
        record["artifacts"] = artifacts
        if portfolio is not None:
            with open(os.path.join(output_dir, artifacts["portfolio"]), "rb") as stream:
                record["portfolio_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        return save_run_record(record, file_path=record_path)
    except Exception:
        for path in written:
            try:
                os.remove(path)
            except OSError:
                pass
        raise


def _replace_with_retry(src: str, dst: str, budget: float = 10.0) -> None:
    """Windows 上目标文件正被别的句柄读着时 os.replace 会抛 PermissionError（共享冲突），
    读方都是短暂打开，退避重试即可；预算耗尽仍失败则删掉临时文件并抛出。"""
    delay, waited = 0.05, 0.0
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if waited >= budget:
                try:
                    os.remove(src)
                except OSError:
                    pass
                raise
            time.sleep(delay)
            waited += delay
            delay = min(delay * 2, 0.5)


def list_run_records(output_dir: str = RUN_HISTORY_DIR) -> list:
    """枚举历史记录路径（按文件名升序≈时间序）。供将来历史查看功能直接复用。"""
    if not os.path.isdir(output_dir):
        return []
    return [
        os.path.join(output_dir, name)
        for name in sorted(os.listdir(output_dir))
        if name.startswith("run_") and name.endswith(".json")
    ]


def load_run_record(file_path: str) -> dict:
    """读回一条历史记录。"""
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)
