"""稳健性报告 → 前端视图模型。

两个来源，产出同一种结构：
- from_report：run_full_analysis 的结构化报告（新记录，信息最全：每窗 OOS 指标、完整热力图矩阵）
- from_text：旧记录只存了文字报告，按行解析出能解析的部分
"""

import json
import math
import re

# 与 webUI._ROBUSTNESS_METRIC_LABELS 同序；标签用中文（新界面目前只有中文）
METRIC_LABELS = (
    ("total_return_pct", "总收益率", True),
    ("annual_return_pct", "年化收益", True),
    ("max_drawdown_pct", "最大回撤", True),
    ("sharpe_ratio", "夏普比率", False),
    ("profit_factor", "Profit Factor", False),
    ("net_win_rate", "净胜率", True),
)


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _pct_text(v):
    return f"{v:.0%}" if isinstance(v, (int, float)) and math.isfinite(v) else "—"


def from_report(report: dict, text: str = "") -> dict | None:
    if not report:
        return None
    if not report.get("available"):
        return {"available": False, "reason": report.get("reason", ""), "raw": text}

    io = report.get("in_out") or {}
    deg = io.get("degradation") or {}
    is_oos = []
    if deg.get("available"):
        per = deg.get("metrics") or {}
        for key, label, pct in METRIC_LABELS:
            cell = per.get(key) or {}
            is_oos.append({
                "key": key, "name": label, "pct": pct,
                "is": _num(cell.get("in")), "oos": _num(cell.get("out")), "ratio": _num(cell.get("out_over_in")),
            })

    wfo = report.get("walk_forward") or {}
    agg = wfo.get("aggregate") or {}
    windows = []
    for w in wfo.get("windows") or []:
        test = w.get("test") or {}
        train = w.get("train") or {}
        m = test.get("metrics") or {}
        windows.append({
            "index": w.get("index"),
            "train_start": train.get("start"), "train_end": train.get("end"),
            "test_start": test.get("start"), "test_end": test.get("end"),
            "params": train.get("chosen_params"),
            "ret": _num(m.get("total_return_pct")), "sharpe": _num(m.get("sharpe_ratio")),
            "mdd": _num(m.get("max_drawdown_pct")), "trades": m.get("trade_count"),
            "empty": bool(test.get("empty")), "insufficient": bool(test.get("insufficient")),
        })

    scan = report.get("param_scan")
    heatmap = None
    if scan:
        best = None
        for cell in scan.get("cells") or []:
            v = _num((cell.get("metrics") or {}).get(scan.get("metric")))
            if v is not None and (best is None or v > best[1]):
                best = (cell.get("params"), v)
        heatmap = {
            "metric": scan.get("metric"),
            "x_param": scan.get("x_param"), "x_values": scan.get("x_values"),
            "y_param": scan.get("y_param"), "y_values": scan.get("y_values"),
            "matrix": [[_num(v) for v in row] for row in scan.get("matrix") or []],
            "best": best[0] if best else None, "value": best[1] if best else None,
        }

    return {
        "available": True,
        "split": io.get("boundary_time"),
        "is_pct": int(round((io.get("split_ratio") or 0.7) * 100)),
        "is_oos": is_oos,
        "degradation_reason": None if deg.get("available") else deg.get("reason"),
        "red_flags": list(deg.get("overfit_flags") or []),
        "optimized": bool(wfo.get("optimized")),
        "candidates_total": wfo.get("param_candidates_total"),
        "candidates_used": wfo.get("param_candidates_used"),
        "sampled": bool(wfo.get("param_sampled")),
        "wfo_agg": {k: _num(agg.get(k)) for k in ("total_windows", "valid_windows", "positive_window_ratio",
                                                   "mean_out_return", "std_out_return", "mean_out_sharpe",
                                                   "worst_window_drawdown")},
        "wfo": {
            "窗口数": str(agg.get("total_windows", 0)),
            "有效窗口": str(agg.get("valid_windows", 0)),
            "正收益窗口占比": _pct_text(agg.get("positive_window_ratio")),
            "样本外平均收益%": _fmt(agg.get("mean_out_return")),
            "样本外收益波动": _fmt(agg.get("std_out_return")),
            "样本外平均夏普": _fmt(agg.get("mean_out_sharpe")),
            "最差窗口回撤%": _fmt(agg.get("worst_window_drawdown")),
        },
        "wfo_windows": windows,
        "wfo_params": [{"window": w["index"], "params": w["params"]} for w in windows if w.get("params")],
        "heatmap": heatmap,
        "raw": text,
    }


def _fmt(v):
    v = _num(v)
    return "—" if v is None else f"{v:.2f}"


def to_text(report: dict) -> str:
    """结构化报告 → 文字报告（与旧界面 build_robustness_summary 同格式，旧界面查看历史时可读，
    from_text 也能解析回来）。"""
    if not report.get("available"):
        return f"稳健性分析不可用：{report.get('reason', '')}"
    meta = report["meta"]
    lines = [f"【稳健性分析】{meta['display_symbol']} · {meta['timeframe']} · "
             f"{meta['actual_start']} ~ {meta['actual_end']} ({meta['kline_count']})"]
    io = report["in_out"]
    deg = io.get("degradation", {})
    lines += ["", f"— 样本内 / 样本外 (IS {io['split_ratio']:.0%}) · 切分点 {io['boundary_time']} —"]
    if deg.get("available"):
        lines.append(f"{'':<14}{'样本内':>12}{'样本外':>12}{'外/内':>10}")
        per = deg["metrics"]
        for key, label, _ in METRIC_LABELS:
            cell = per.get(key, {})
            lines.append(f"{label:<14}{_fmt(cell.get('in')):>12}{_fmt(cell.get('out')):>12}{_fmt(cell.get('out_over_in')):>10}")
        flags = deg.get("overfit_flags") or []
        lines += ["", "过拟合红线："]
        lines += [f"  · {f}" for f in flags] if flags else ["  · 未触发过拟合红线"]
    else:
        lines.append(deg.get("reason", "—"))
    wfo = report["walk_forward"]
    agg = wfo.get("aggregate", {})
    mode = "传统 WFO（每窗样本内寻优 → 样本外评估）" if wfo.get("optimized") else "固定策略分段稳定性扫描"
    lines += ["", f"— Walk-Forward 前推 · {mode} —",
              f"窗口数：{agg.get('total_windows', 0)}   有效窗口：{agg.get('valid_windows', 0)}   "
              f"正收益窗口占比：{_pct_text(agg.get('positive_window_ratio'))}",
              f"样本外平均收益%：{_fmt(agg.get('mean_out_return'))}   样本外收益波动：{_fmt(agg.get('std_out_return'))}",
              f"样本外平均夏普：{_fmt(agg.get('mean_out_sharpe'))}   最差窗口回撤%：{_fmt(agg.get('worst_window_drawdown'))}"]
    if wfo.get("optimized"):
        chosen = [f"{w['index']}→{w['train'].get('chosen_params')}" for w in wfo.get("windows", [])]
        if chosen:
            lines.append("各窗最优参数：" + ", ".join(chosen))
    scan = report.get("param_scan")
    if scan:
        view = from_report(report)
        hm = view.get("heatmap") or {}
        lines += ["", f"— 参数热力图 ({scan['metric']}) —"]
        if hm.get("best") is not None:
            lines.append(f"最优参数格：{hm['best']} → {hm['value']:.4f}")
    return "\n".join(lines)


def from_text(text: str) -> dict | None:
    """旧记录：解析文字报告（解析不到的部分留空，原文一并保留）。"""
    if not text or not isinstance(text, str):
        return None
    out = {"available": True, "raw": text, "split": None, "is_pct": None, "is_oos": [], "red_flags": [],
           "optimized": False, "wfo": {}, "wfo_windows": [], "wfo_params": [], "heatmap": None}
    if not text.lstrip().startswith("【"):
        # 失败 / 不可用时文字报告只有一行原因
        return {"available": False, "reason": text.strip()[:300], "raw": text}
    m = re.search(r"IS\s*(\d+)%\)\s*·\s*切分点\s*([\d\- :]+)", text)
    if m:
        out["is_pct"] = int(m.group(1))
        out["split"] = m.group(2).strip()

    pct_names = {label for _, label, pct in METRIC_LABELS if pct}
    section = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("— 样本内"):
            section = "isoos"
            continue
        if s.startswith("过拟合红线"):
            section = "flags"
            continue
        if s.startswith("— Walk-Forward"):
            section = "wfo"
            out["optimized"] = "WFO" in s and "传统" in s
            continue
        if s.startswith("— 参数热力图"):
            section = "heat"
            hm = re.search(r"\(([^)]+)\)", s)
            out["heatmap"] = {"metric": hm.group(1) if hm else None, "best": None, "value": None}
            continue
        if s.startswith("图表文件"):
            section = None
            continue
        if not s:
            continue
        if section == "isoos":
            if "样本内" in s and "样本外" in s:
                continue
            parts = s.rsplit(maxsplit=3)
            if len(parts) == 4 and all(_num(p) is not None for p in parts[1:]):
                out["is_oos"].append({"key": None, "name": parts[0], "pct": parts[0] in pct_names,
                                      "is": _num(parts[1]), "oos": _num(parts[2]), "ratio": _num(parts[3])})
        elif section == "flags":
            if s.startswith("·") and "未触发" not in s:
                out["red_flags"].append(s.lstrip("· ").strip())
        elif section == "wfo":
            if s.startswith("各窗最优参数"):
                body = s.split("：", 1)[1] if "：" in s else ""
                for wm in re.finditer(r"(\d+)→(\{[^}]*\})", body):
                    try:
                        params = json.loads(wm.group(2).replace("'", '"'))
                    except json.JSONDecodeError:
                        continue
                    out["wfo_params"].append({"window": int(wm.group(1)), "params": params})
            else:
                for km in re.finditer(r"([^\s：]+)：\s*([-\d.]+%?)", s):
                    out["wfo"][km.group(1)] = km.group(2)
        elif section == "heat" and out["heatmap"] is not None:
            hm = re.search(r"最优参数格：(\{[^}]*\})\s*→\s*([-\d.]+)", s)
            if hm:
                try:
                    out["heatmap"]["best"] = json.loads(hm.group(1).replace("'", '"'))
                except json.JSONDecodeError:
                    out["heatmap"]["best"] = hm.group(1)
                out["heatmap"]["value"] = _num(hm.group(2))
    return out


# ---------------------------------------------------------------- 统一成前端可翻译的结构
_NAME_TO_KEY = {label: key for key, label, _ in METRIC_LABELS}
_FLAG_KEYS = {
    "OOS 夏普不足 IS 的 50%（过拟合嫌疑）": "sharpe",
    "IS 显著正收益但 OOS 非正（过拟合嫌疑）": "return",
    "存在空窗口（某段无交易），对比仅供参考": "empty",
}
_WFO_LABEL_TO_KEY = {
    "窗口数": "total_windows", "有效窗口": "valid_windows", "正收益窗口占比": "positive_window_ratio",
    "样本外平均收益%": "mean_out_return", "样本外收益波动": "std_out_return",
    "样本外平均夏普": "mean_out_sharpe", "最差窗口回撤%": "worst_window_drawdown",
}
_REASON_KEYS = {"样本不足，无法对比": "insufficient"}


def normalize(view: dict | None) -> dict | None:
    """补齐前端翻译需要的键：is_oos 行的 key、红线的 key、walk-forward 聚合的数值版。
    兼容旧记录（文字报告解析出来的、或早期存下的视图模型）。"""
    if not view:
        return view
    v = dict(view)
    if not v.get("available"):
        reason = v.get("reason") or ""
        v.setdefault("reason_key", "stopped" if "手动停止" in reason else None)
        return v
    rows = []
    for r in v.get("is_oos") or []:
        r = dict(r)
        r["key"] = r.get("key") or _NAME_TO_KEY.get(r.get("name"))
        rows.append(r)
    v["is_oos"] = rows
    v["red_flag_keys"] = [_FLAG_KEYS.get(f) for f in v.get("red_flags") or []]
    if not v.get("wfo_agg") and v.get("wfo"):
        agg = {}
        for label, text in v["wfo"].items():
            key = _WFO_LABEL_TO_KEY.get(label)
            if not key:
                continue
            s = str(text).strip()
            num = _num(s.rstrip("%"))
            if num is not None and s.endswith("%") and key == "positive_window_ratio":
                num /= 100
            agg[key] = num
        v["wfo_agg"] = agg
    if v.get("degradation_reason"):
        v["degradation_reason_key"] = _REASON_KEYS.get(v["degradation_reason"])
    return v
