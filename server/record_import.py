"""Read-only report adapters for the strategy library."""
from dataclasses import dataclass
from datetime import datetime, timezone
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import re

from module.modules.run_history import _json_safe
from server import records
from server.research_notes import render_notes

VERSIONS = {"run_v1", "run_v2", "run_v3", "qtbs-report-v1"}
STUDY = re.compile(r"^A\d+[_-]")
PHASES = {"cycle": "完整牛熊", "full": "主期"}
NOTE = "研究记录.md"
PROJECT_INDEX = "qtbs-report-index.json"
PROJECT_VERSION = "qtbs-project-v1"

# The frozen research writers used different names for the primary account
# files. Pair only the known primary layout, never a control or no-cost run.
_STUDY_FILES = {
    **{code: ("b02_{phase}_equity", "b02_{phase}_transactions")
       for code in ("A11", "A12", "A13", "A14", "A15", "A17", "A18")},
    **{code: ("b03_{phase}_equity", "b03_{phase}_orders")
       for code in ("A19", "A20", "A21", "A22", "A23")},
    **{code: (code.lower() + "_{phase}_strategy_equity", code.lower() + "_{phase}_strategy_trades")
       for code in ("A26", "A27", "A30", "A31", "A33")},
    "A08": ("M01_{phase}_primary_equity", "M01_{phase}_primary_trades"),
    "A25": ("a25_{phase}_daily_equity", "a25_{phase}_transactions"),
    "A28": ("a28_{phase}_conservative_equity", "a28_{phase}_conservative_orders"),
    "A29": ("a29_f01_{phase}_strategy_equity", "a29_f01_{phase}_strategy_trades"),
    "A37": ("M02_M01_{phase}_cash_equity", None),
    "A39": ("M01_{phase}_primary_equity", "M01_{phase}_primary_trades"),
    "A40": ("M01_{phase}_primary_equity", "M01_{phase}_primary_trades"),
}


@dataclass(frozen=True)
class ReportFile:
    path: Path
    title: str
    kind: str
    phase: str = ""
    project_root: Path | None = None

    @property
    def is_standard(self):
        return self.kind == "report" or self.project_root is not None or (
            self.kind == "evidence" and self.path.suffix.lower() == ".json")

    def key(self, root: Path) -> str:
        name = self.path.relative_to(root).as_posix() if self.path != root else "."
        return hashlib.sha256(f"{name}|{self.phase}".encode()).hexdigest()[:24]


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("回测报告需要一个 JSON 对象。")
    return value


def read_native(path: Path) -> dict:
    value = read_json(path)
    version = value.get("record_version")
    if not isinstance(version, str) or version not in VERSIONS:
        raise ValueError("未识别报告版本，请选择 QTBS 回测 JSON 或 qtbs-report-v1 清单。")
    for field in ("params", "metrics", "artifacts", "project_artifacts", "artifact_sha256", "review", "robustness_report", "research", "research_metrics"):
        if value.get(field) is not None and not isinstance(value[field], dict):
            raise ValueError(f"{field} 需要是 JSON 对象。")
    for field in ("trades", "equity", "equity_series", "drawdown_series", "rules", "data_sources"):
        if value.get(field) is not None and not isinstance(value[field], list):
            raise ValueError(f"{field} 需要是 JSON 数组。")
    return value


def describe_file(path: Path) -> ReportFile:
    record = read_native(path)
    title = record.get("title") or record.get("thread_title")
    if not title:
        title = records.title_from_prompt(str(record.get("prompt") or "")) if record.get("prompt") else path.stem
    kind = "evidence" if record.get("report_type") == "evidence" else "report"
    return ReportFile(path, str(title), kind)


def project_reports(root: Path):
    """Read a registered folder's standard report index, with project-local references."""
    root = root.resolve()
    index = root / PROJECT_INDEX
    if not index.is_file():
        return None
    if not index.resolve().is_relative_to(root):
        raise ValueError("QTBS 项目索引需在已登记的目录内。")
    document = read_json(index)
    references = document.get("reports")
    if document.get("version") != PROJECT_VERSION or not isinstance(references, list):
        raise ValueError("QTBS 项目索引版本或 reports 列表无效。")
    reports = {}
    for item in references:
        if not isinstance(item, dict):
            raise ValueError("QTBS 项目索引的每一项需要是对象。")
        key = item.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key) or key in reports:
            raise ValueError("QTBS 项目索引含无效或重复的报告编号。")
        path = _relative_file(root, item.get("path"))
        if path is None or path.suffix.lower() != ".json":
            raise ValueError(f"QTBS 项目报告路径无效：{key}")
        record = read_native(path)
        if record["record_version"] != "qtbs-report-v1":
            raise ValueError(f"项目索引要求报告采用 qtbs-report-v1：{key}")
        title = record.get("title")
        report_type = record.get("report_type", "backtest")
        if not isinstance(title, str) or not title.strip() or report_type not in ("backtest", "evidence"):
            raise ValueError(f"项目报告标题或类型无效：{key}")
        reports[key] = ReportFile(path, title, "evidence" if report_type == "evidence" else "report",
                                  project_root=root)
    return reports


def _primary_branch(summary, raw):
    pointer = _relative_file(summary.parent.resolve(), raw.get("branch_result"))
    if pointer is None:
        return None, None
    try:
        nested = read_json(pointer)
    except (OSError, ValueError):
        return None, None
    primary = nested.get("primary")
    if (nested.get("id") != raw.get("id") or
            nested.get("financial_result_kind") != raw.get("financial_result_kind") or
            not isinstance(primary, dict) or not isinstance(raw.get("full"), dict) or
            primary.get("full") != raw["full"]):
        return None, None
    return pointer, primary


def _study_windows(raw, summary):
    _, primary = _primary_branch(summary, raw)
    if primary is not None:
        return primary
    windows = raw.get("results")
    if raw.get("financial_result_kind") == "exact_cash_account_no_entries":
        branch = raw.get("M02")
        cash = branch.get("results") if isinstance(branch, dict) else None
        if isinstance(cash, dict):
            return cash
    return windows if isinstance(windows, dict) else raw


def describe_study(path: Path):
    title = path.name.replace("_", " ", 1)
    summary = path / "results.json"
    try:
        result = read_json(summary)
    except (OSError, ValueError):
        result = {}
    title = f"{result['id']} {result['name']}" if result.get("id") and result.get("name") else title
    windows = _study_windows(result, summary)
    phases = [phase for phase in PHASES if isinstance(windows.get(phase), dict)
              and _number(windows[phase].get("net_return")) is not None]
    if phases:
        for phase in phases:
            yield ReportFile(summary, f"{title} · {PHASES[phase]}", "study", phase)
    elif summary.is_file() or (path / NOTE).is_file():
        yield ReportFile(summary if summary.is_file() else path / NOTE, title, "evidence")
    for child in sorted(path.iterdir()):
        if child.is_dir() and not child.is_symlink() and (child / NOTE).is_file():
            yield ReportFile(child / NOTE, f"{title} · {child.name}", "evidence")


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and not isinstance(value, bool) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _seconds(value):
    numeric = _number(value)
    if numeric is not None:
        if abs(numeric) >= 1e14:
            numeric /= 1e6
        elif abs(numeric) >= 1e11:
            numeric /= 1e3
        # Lightweight Charts consumes Unix seconds and requires civil dates.
        return int(numeric) if -62135596800 <= numeric < 253402300800 else None
    try:
        stamp = datetime.fromisoformat(str(value).replace(" UTC", "+00:00").replace("Z", "+00:00"))
        return int((stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp())
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _series(rows):
    points = {}
    for row in rows:
        if isinstance(row, (tuple, list)) and len(row) == 2:
            stamp, value = _seconds(row[0]), _number(row[1])
            if stamp is not None and value is not None:
                points[stamp] = value
    return [[stamp, points[stamp]] for stamp in sorted(points)]


def _equity_file(path: Path):
    if path.name.endswith((".csv", ".csv.gz")):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            stamp = next((key for key in ("timestamp", "time", "ts") if key in (rows.fieldnames or [])), None)
            value = next((key for key in ("equity", "equity_close", "value") if key in (rows.fieldnames or [])), None)
            if not stamp or not value:
                raise ValueError("权益 CSV 需要时间和权益列。")
            return _series((row.get(stamp), row.get(value)) for row in rows)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        rows = json.load(stream)
    return _series(rows) if isinstance(rows, list) else []


def _relative_file(root: Path, value):
    if isinstance(value, str) and value and not Path(value).is_absolute():
        path = (root / value).resolve()
        if path.is_relative_to(root) and path.is_file() and not any(
            part.startswith(".") for part in path.relative_to(root).parts
        ):
            return path
    return None


def _conditional_a09_cycle(entry, window):
    if (entry.phase != "cycle" or not entry.path.parent.name.startswith("A09_") or
            entry.path.parent.parent.name != "alphas"):
        return None
    research = entry.path.parent.parent.parent.resolve()
    result = _relative_file(research, "批次11_融资现金流准入/m02_conditional_results.json")
    if result is None:
        return None
    try:
        archive = read_json(result)
    except (OSError, ValueError):
        return None
    windows = archive.get("results")
    return result if isinstance(windows, dict) and windows.get("cycle") == window else None


def attachments(entry: ReportFile):
    root = entry.path.parent.resolve()
    files = {"record": entry.path}
    if entry.is_standard:
        record = read_native(entry.path)
        artifact_groups = [(root, record.get("artifacts") or {})]
        if entry.project_root is not None:
            artifact_groups.append((entry.project_root, record.get("project_artifacts") or {}))
        for base, group in artifact_groups:
            for label, value in group.items():
                if re.fullmatch(r"[a-z][a-z0-9_-]{0,35}", label) and label not in files:
                    path = _relative_file(base, value)
                    if path:
                        files[label] = path
        if "chart" not in files:
            chart = _relative_file(root, record.get("chart_file"))
            if chart:
                files["chart"] = chart
        return files

    if notes := _relative_file(root, NOTE):
        files["notes"] = notes
    if entry.phase:
        raw = read_json(entry.path)
        window = _study_windows(raw, entry.path).get(entry.phase)
        source_root = root
        branch, _ = _primary_branch(entry.path, raw)
        if branch:
            files["experiment"] = branch
            source_root = branch.parent
        conditional = _conditional_a09_cycle(entry, window)
        if conditional:
            files["experiment"] = conditional
            for role, filename in (("equity", "m02_cycle_hourly.csv.gz"), ("ledger", "m02_cycle_orders.csv.gz")):
                if path := _relative_file(conditional.parent, filename):
                    files[role] = path
            return files
        alpha = re.split(r"[_-]", root.name, maxsplit=1)[0]
        legacy_equity, legacy_ledger = _STUDY_FILES.get(alpha, (None, None))
        for role, stems, legacy in (
            ("equity", ("{phase}_equity",), legacy_equity),
            ("ledger", ("{phase}_transactions", "{phase}_orders"), legacy_ledger),
        ):
            if legacy:
                stems = (legacy, *stems)
            for stem in stems:
                path = next((path for suffix in (".csv.gz", ".csv")
                             if (path := _relative_file(source_root, stem.format(phase=entry.phase) + suffix))), None)
                if path:
                    files[role] = path
                    break
    return files


def _preview(path: Path | None):
    if not path or path.suffix.lower() not in {".md", ".txt"}:
        return ""
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        text = stream.read(24001)
    return text[:24000] + ("…" if len(text) > 24000 else "")


def _study_record(raw, entry):
    window = _study_windows(raw, entry.path).get(entry.phase) if entry.phase else None
    metrics, params = {}, {}
    if window:
        for source, target in {
            "net_return": "total_return_pct", "cagr": "annual_return_pct",
            "annualized_daily_sharpe": "sharpe_ratio",
        }.items():
            if (value := _number(window.get(source))) is not None:
                metrics[target] = value * (1 if target == "sharpe_ratio" else 100)
        for field in ("close_max_drawdown", "day_close_max_drawdown", "observed_hourly_drawdown"):
            if (drawdown := _number(window.get(field))) is not None:
                metrics["max_drawdown_pct"] = -abs(drawdown) * 100
                break
        if raw.get("financial_result_kind") == "exact_cash_account_no_entries" and window.get("trades") == 0:
            metrics["trade_count"] = 0
        metrics["final_equity"] = _number(window.get("final_equity"))
        params["initial_cash"] = _number(window.get("initial_equity"))
        net_return = _number(window.get("net_return"))
        if net_return is not None and _conditional_a09_cycle(entry, window):
            params["initial_cash"] = 100000.0
            metrics["final_equity"] = 100000.0 * (1 + net_return)
        if params["initial_cash"] is None and metrics["final_equity"] is not None and net_return is not None and net_return > -1:
            params["initial_cash"] = round(metrics["final_equity"] / (1 + net_return), 8)
        params["currency"] = "USDT"
        params["drawdown_basis"] = "close"
    benchmark = window.get("btc_benchmark") if window else None
    bh = _number(benchmark.get("net_return")) if isinstance(benchmark, dict) else None
    return {
        "record_version": "research", "thread_title": entry.title, "params": params, "metrics": metrics,
        "bh_return_pct": bh * 100 if bh is not None else None,
    }, window


def report_summary(entry, report_id):
    """Index source records without reading full charts, ledgers, or notes."""
    raw = read_native(entry.path) if entry.is_standard else read_json(entry.path)
    record = {**raw, "thread_title": entry.title, "audit": None} if entry.is_standard else _study_record(raw, entry)[0]
    if entry.kind == "evidence":
        record = {**record, "metrics": {}, "bh_return_pct": None, "equity": [], "equity_series": []}
    summary = records.summarize(record, report_id)
    summary["has_detail"] = summary["has_detail"] or "equity" in attachments(entry)
    return _json_safe(summary)


def report_detail(entry: ReportFile, report_id: str):
    files = attachments(entry)
    issues = []
    if entry.is_standard:
        raw = read_native(entry.path)
        if entry.project_root is not None:
            missing = (raw.get("project_artifacts") or {}).keys() - files.keys()
            issues.extend(f"项目附件不可用：{key}" for key in sorted(missing))
        equity = _series(raw.get("equity_series") or [])
        if not equity and "equity" in files:
            try:
                equity = _equity_file(files["equity"])
            except (OSError, ValueError) as exc:
                issues.append(f"权益文件无法读取：{exc}")
        curve_conflict = False
        if equity:
            final = _number((raw.get("metrics") or {}).get("final_equity"))
            if final is not None and not math.isclose(equity[-1][1], final, rel_tol=1e-9, abs_tol=1e-6):
                issues.append("报告的期末权益与权益曲线不一致，已隐藏冲突曲线。")
                equity = []
                curve_conflict = True
        record = {**raw, "thread_title": entry.title, "equity_series": equity, "audit": None,
                  "drawdown_series": _series(raw.get("drawdown_series") or [])}
        if curve_conflict:
            record.update(equity=[], drawdown_series=[])
        if entry.kind == "evidence":
            record.update(metrics={}, bh_return_pct=None, equity=[], equity_series=[], drawdown_series=[], trades=[])
        if entry.kind != "evidence" and not record.get("trades") and "trades" in files:
            path = files["trades"]
            if path.name.endswith((".json", ".json.gz")):
                try:
                    opener = gzip.open if path.suffix == ".gz" else open
                    with opener(path, "rt", encoding="utf-8-sig") as stream:
                        trades = json.load(stream)
                    if isinstance(trades, list):
                        record["trades"] = trades
                except (OSError, ValueError) as exc:
                    issues.append(f"成交文件无法读取：{exc}")
        detail = records.format_detail(record, report_id)
        records.fill_cost_totals(detail, files)
        detail["market"] = raw.get("market")
        detail["summary_text"] = str(raw.get("summary") or "")
        detail["research"] = raw.get("research") or {}
        detail["research_metrics"] = raw.get("research_metrics") or {}
        if isinstance(raw.get("benchmark_symbol"), str):
            detail["benchmark_symbol"] = raw["benchmark_symbol"]
    else:
        try:
            raw = read_json(entry.path) if entry.path.suffix == ".json" else {}
        except (OSError, ValueError):
            raw = {}
        record, window = _study_record(raw, entry)
        equity = []
        if "equity" in files:
            try:
                equity = _equity_file(files["equity"])
                final = record["metrics"].get("final_equity")
                if equity and final is not None and not math.isclose(equity[-1][1], final, rel_tol=1e-9, abs_tol=1e-6):
                    issues.append(f"{files['equity'].name} 的期末权益与结果文件不一致。")
                    equity = []
            except (OSError, ValueError) as exc:
                issues.append(f"权益文件无法读取：{exc}")
        if equity:
            record["params"]["actual_start"], record["params"]["actual_end"] = [
                datetime.fromtimestamp(equity[i][0], timezone.utc).isoformat() for i in (0, -1)
            ]
        record["equity_series"] = equity
        detail = records.format_detail(record, report_id)
        detail["summary_text"] = ("M02 牛熊期条件账本，按小时标记价与换汇代理估值。"
                                  if _conditional_a09_cycle(entry, window) else str(raw.get("status") or ""))
        if record["bh_return_pct"] is not None:
            detail["benchmark_symbol"] = "BTC"
        detail["research_metrics"] = {k: window[k] for k in (
            "max_drawdown_bound", "fees", "slippage", "funding_paid",
            "unknown_held_hours", "unknown_held_days", "rebalances", "economic_pass",
        ) if window and k in window}
    detail["external"] = True
    detail["kind"] = entry.kind
    detail["source_path"] = str(entry.path)
    notes_file = files.get("notes", entry.path if entry.kind == "evidence" else None)
    detail["notes"] = _preview(notes_file)
    if detail["notes"] and notes_file.suffix.lower() == ".md":
        detail["notes_html"] = render_notes(detail["notes"])
    detail["import_issues"] = issues
    detail["artifacts"] = [{"key": key, "name": path.name} for key, path in files.items()]
    return _json_safe(detail)
