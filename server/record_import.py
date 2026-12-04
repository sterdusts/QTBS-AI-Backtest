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
from server.portfolio_report import check_catalog_prices, read_portfolio, summarize_portfolio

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
    publication: dict | None = None
    publication_checks: tuple = ()
    format_hint: str = ""

    @property
    def is_standard(self):
        if self.format_hint == "research-json":
            return False
        return self.kind == "report" or self.project_root is not None or (
            self.kind == "evidence" and self.path.suffix.lower() == ".json")

    def key(self, root: Path) -> str:
        name = self.path.relative_to(root).as_posix() if self.path != root else "."
        return hashlib.sha256(f"{name}|{self.phase}".encode()).hexdigest()[:24]


def _read_document(path: Path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def read_json(path: Path) -> dict:
    value = _read_document(path)
    if not isinstance(value, dict):
        raise ValueError("回测报告需要一个 JSON 对象。")
    return value


def read_native(path: Path, *, strict=False, unversioned=False) -> dict:
    value = read_json(path)
    if unversioned and "record_version" not in value:
        value["record_version"] = "qtbs-report-v1"
    version = value.get("record_version")
    if not isinstance(version, str) or version not in VERSIONS:
        raise ValueError("未识别报告版本，请选择 QTBS 回测 JSON 或 qtbs-report-v1 清单。")
    for field in ("params", "metrics", "artifacts", "project_artifacts", "artifact_sha256", "review", "robustness_report", "research", "research_metrics"):
        if value.get(field) is not None and not isinstance(value[field], dict):
            raise ValueError(f"{field} 需要是 JSON 对象。")
    for field in ("trades", "equity", "equity_series", "drawdown_series", "rules", "data_sources"):
        if value.get(field) is not None and not isinstance(value[field], list):
            raise ValueError(f"{field} 需要是 JSON 数组。")
    if strict:
        params, metrics = value.get("params") or {}, value.get("metrics") or {}
        for field in ("title", "prompt", "strategy_code", "thread_title", "timestamp_utc"):
            if value.get(field) is not None and not isinstance(value[field], str):
                raise ValueError(f"{field} 需要是文本。")
        for field in ("symbol", "currency", "timeframe", "benchmark_id"):
            if params.get(field) is not None and not isinstance(params[field], str):
                raise ValueError(f"params.{field} 需要是文本。")
        if (symbols := params.get("route_symbols")) is not None and (
                not isinstance(symbols, list) or any(not isinstance(s, str) or not s.strip() for s in symbols)
                or len(symbols) != len(set(symbols))):
            raise ValueError("params.route_symbols 需要是互异的标的编号数组。")
        for field in ("final_equity", "total_return_pct", "max_drawdown_pct", "annual_return_pct", "sharpe_ratio"):
            if (v := metrics.get(field)) is not None and (not records._finite(v) or field == "max_drawdown_pct" and v > 0):
                raise ValueError(f"metrics.{field} 的数值无效。")
        for field in ("trade_count", "fill_count"):
            if (v := metrics.get(field)) is not None and (type(v) is not int or v < 0):
                raise ValueError(f"metrics.{field} 需要是非负整数。")
    return value


def describe_file(path: Path, *, unversioned=False) -> ReportFile:
    record = read_native(path, unversioned=unversioned)
    title = record.get("title") or record.get("thread_title")
    if not title:
        title = records.title_from_prompt(str(record.get("prompt") or "")) if record.get("prompt") else path.stem
    kind = "evidence" if record.get("report_type") == "evidence" else "report"
    return ReportFile(path, str(title), kind, format_hint="unversioned" if unversioned else "")


def single_file_reports(path: Path):
    """Classify an explicitly selected file. Folder discovery still filters for known reports."""
    if path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError("请选择存在的 JSON 结果文件。")
    raw = _read_document(path)
    if not isinstance(raw, (dict, list)):
        raise ValueError("研究 JSON 需要是对象或数组。")
    if isinstance(raw, dict):
        version = raw.get("record_version")
        if isinstance(version, str) and (version in VERSIONS or version.startswith("qtbs-") or re.fullmatch(r"run_v\d+", version)):
            return {"file": describe_file(path)}
        # These are the exact standard fields. No field-name aliases or unit inference.
        if ("record_version" not in raw and isinstance(raw.get("params"), dict) and isinstance(raw.get("metrics"), dict)
                and ("equity_series" in raw or raw.get("artifacts") or
                     {"total_return_pct", "final_equity"} <= raw["metrics"].keys())):
            return {"file": describe_file(path, unversioned=True)}
        alpha = raw.get("id")
        if (path.name == "results.json" and isinstance(alpha, str) and re.fullmatch(r"A\d+", alpha)
                and path.parent.name.startswith((alpha + "_", alpha + "-"))
                and raw.get("financial_backtest") is not False
                and "not_actual" not in str(raw.get("financial_result_kind", ""))):
            windows = _study_windows(raw, path)
            title = _study_title(raw, path.parent.name.replace("_", " ", 1))
            phases = _study_phases(windows)
            if phases:
                return {phase: ReportFile(path, f"{title} · {PHASES[phase]}", "study", phase,
                                          format_hint="research-json") for phase in phases}
    default_title = (path.parent.name.replace("_", " ", 1) if path.name == "results.json" and
                     STUDY.match(path.parent.name) else path.stem)
    return {"file": ReportFile(path, _study_title(raw, default_title), "evidence", format_hint="research-json")}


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


def _study_title(raw, default):
    if not isinstance(raw, dict):
        return default
    title = raw.get("title") or raw.get("name")
    if not isinstance(title, str) or not title.strip():
        return default
    identifier = raw.get("id")
    return f"{identifier} {title.strip()}" if isinstance(identifier, str) and identifier else title.strip()


def _study_phases(windows):
    return [phase for phase in PHASES if isinstance(windows.get(phase), dict)
            and _number(windows[phase].get("net_return")) is not None]


def describe_study(path: Path):
    title = path.name.replace("_", " ", 1)
    summary = path / "results.json"
    try:
        result = read_json(summary)
    except (OSError, ValueError):
        result = {}
    title = f"{result['id']} {result['name']}" if result.get("id") and result.get("name") else title
    windows = _study_windows(result, summary)
    phases = _study_phases(windows)
    if phases:
        for phase in phases:
            yield ReportFile(summary, f"{title} · {PHASES[phase]}", "study", phase)
    elif summary.is_file() or (path / NOTE).is_file():
        yield ReportFile(summary if summary.is_file() else path / NOTE, title, "evidence",
                         format_hint="research-json" if summary.is_file() else "")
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


def _series(rows, *, strict=False):
    points = {}
    for row in rows:
        if isinstance(row, (tuple, list)) and len(row) == 2:
            stamp, value = _seconds(row[0]), _number(row[1])
            if stamp is not None and value is not None:
                if strict and (stamp in points or points and stamp <= next(reversed(points))):
                    raise ValueError("权益或回撤序列含有重复或乱序时间。")
                points[stamp] = value
                continue
        if strict:
            raise ValueError("权益或回撤序列含有无效时间或数值。")
    return [[stamp, points[stamp]] for stamp in sorted(points)]


def _equity_file(path: Path, *, strict=False):
    if path.name.endswith((".csv", ".csv.gz")):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            stamp = next((key for key in ("timestamp", "time", "ts") if key in (rows.fieldnames or [])), None)
            value = next((key for key in ("equity", "equity_close", "value") if key in (rows.fieldnames or [])), None)
            if not stamp or not value:
                raise ValueError("权益 CSV 需要时间和权益列。")
            return _series(((row.get(stamp), row.get(value)) for row in rows), strict=strict)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        rows = json.load(stream)
    if not isinstance(rows, list):
        raise ValueError("权益附件必须是数组。")
    return _series(rows, strict=strict)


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
        record = read_native(entry.path, unversioned=entry.format_hint == "unversioned")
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


def _json_preview(document, limit=24000):
    chunks, length = [], 0
    for chunk in json.JSONEncoder(indent=2, ensure_ascii=False).iterencode(document):
        if length + len(chunk) > limit:
            chunks.append(chunk[:limit - length] + "…")
            break
        chunks.append(chunk)
        length += len(chunk)
    return "".join(chunks)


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


def _window_research_metrics(window):
    if not window:
        return {}
    fields = ("max_drawdown_bound", "fees", "slippage", "funding_paid", "unknown_held_hours",
              "unknown_held_days", "unfilled_targets_missing_data", "rebalances", "economic_pass",
              "required_net_return", "return_gate_pass", "risk_bound_gate_pass")
    return {key: window[key] for key in fields if key in window}


def _research_reasons(raw):
    reasons = raw.get("rejection_reasons")
    if not isinstance(reasons, list):
        return []
    return [reason for reason in reasons if isinstance(reason, str) and reason.strip()][:12]


def _enrich_project_research(detail, files):
    """Reuse the matching original research window for already archived reports."""
    research = detail["research"]
    mechanism, phase = research.get("mechanism_id"), research.get("phase")
    path = files.get("original_result")
    if not path or not mechanism or not isinstance(phase, str) or phase not in PHASES:
        return
    try:
        raw = read_json(path)
        window = _study_windows(raw, path).get(phase)
        if raw.get("id") != mechanism or not isinstance(window, dict):
            return
        m = detail.get("metrics") or {}
        returns = _number(window.get("net_return")), _number(m.get("total_return_pct"))
        accounts = _number(window.get("final_equity")), _number(m.get("final_equity"))
        if (None in returns or None in accounts or not math.isclose(returns[0] * 100, returns[1], abs_tol=1e-7)
                or not math.isclose(*accounts, rel_tol=1e-9, abs_tol=1e-6)):
            return
    except (OSError, ValueError):
        return
    detail["research_metrics"] = {**_window_research_metrics(window), **detail["research_metrics"]}
    research.setdefault("qualified", raw.get("qualified"))
    research.setdefault("rejection_reasons", _research_reasons(raw))


def _read_held_unknown_times(path, equity, metrics):
    """Only use flags at exact timestamps of this report's published equity."""
    if path is None or not equity or not path.name.lower().endswith((".csv", ".csv.gz")):
        return []
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    available = {t for t, _ in equity}
    unknown = set()
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        names = rows.fieldnames or []
        stamp = next((k for k in ("timestamp", "time", "ts") if k in names), None)
        if not stamp or "held_unknown" not in names:
            return []
        for row in rows:
            if str(row.get("held_unknown") or "").strip().lower() in {"true", "1"}:
                when = _seconds(row.get(stamp))
                if when is None or when not in available or when in unknown:
                    raise ValueError("未知持仓标记无法与本报告权益时间轴逐点对应。")
                unknown.add(when)
    daily = _number(metrics.get("unknown_held_days"))
    hourly = _number(metrics.get("unknown_held_hours"))
    if ((daily is not None and len({t // 86400 for t in unknown}) != daily) or
            (daily is None and hourly is not None and len({t // 3600 for t in unknown}) != hourly)):
        raise ValueError("权益账本的未知持仓日期与报告记录的计数不一致。")
    return sorted(unknown)


def file_fingerprints(files, *, research=False):
    """Stable content identity for the agent-published manifest and numerical attachments."""
    hashes = {}
    roles = ("record", "equity", "portfolio", "trades", "fills", "drawdown", "ledger")
    for key in (*roles, "experiment") if research else roles:
        if path := files.get(key):
            with path.open("rb") as stream:
                hashes[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def publication_matches(entry, files):
    try:
        return entry.publication is None or entry.publication == file_fingerprints(files, research=entry.format_hint == "research-json")
    except OSError:
        return False


def report_summary(entry, report_id):
    """Index source records without reading full charts, ledgers, or notes."""
    raw = (read_native(entry.path, unversioned=entry.format_hint == "unversioned") if entry.is_standard
           else _read_document(entry.path))
    record = {**raw, "thread_title": entry.title, "audit": None} if entry.is_standard else _study_record(raw, entry)[0]
    files = attachments(entry)
    available = entry.kind != "evidence" and publication_matches(entry, files)
    if not available:
        record = {**record, "metrics": {}, "bh_return_pct": None, "equity": [], "equity_series": []}
    summary = records.summarize(record, report_id)
    summary["has_detail"] = summary["has_detail"] or available and "equity" in files
    return _json_safe(summary)


def report_detail(entry: ReportFile, report_id: str, *, strict=False, catalog=None):
    files = attachments(entry)
    issues = []
    if entry.is_standard:
        raw = read_native(entry.path, strict=strict or entry.publication is not None,
                          unversioned=entry.format_hint == "unversioned")
        checks = []
        params = dict(raw.get("params") or {})
        metrics = dict(raw.get("metrics") or {})
        portfolio_declared = raw.get("portfolio") is not None or "portfolio" in files
        verified_file = strict or entry.publication is not None
        if verified_file or portfolio_declared or entry.project_root is not None:
            required = (raw.get("project_artifacts") or {}).keys()
            if verified_file or portfolio_declared:
                required = required | (raw.get("artifacts") or {}).keys()
            missing = required - files.keys()
            issues.extend(f"声明的附件不可用：{key}" for key in sorted(missing))
        if verified_file:
            for key, expected in (raw.get("artifact_sha256") or {}).items():
                if not isinstance(expected, str) or key not in files:
                    issues.append(f"附件无法核验：{key}")
                    continue
                with files[key].open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected.lower():
                        issues.append(f"附件哈希不一致：{key}")
        try:
            equity = _series(raw.get("equity_series") or [], strict=verified_file or portfolio_declared)
            if "equity" in files and (not equity or verified_file or portfolio_declared):
                full = _equity_file(files["equity"], strict=verified_file or portfolio_declared)
                full_by_time = dict(full)
                if equity and (not full or equity[0] != full[0] or equity[-1] != full[-1] or
                               any(full_by_time.get(t) != v for t, v in equity)):
                    raise ValueError("报告内联的权益与附件不一致。")
                equity = full
        except (OSError, ValueError) as exc:
            equity = []
            issues.append(f"权益文件无法读取：{exc}")
        curve_conflict = False
        if equity:
            final = _number((raw.get("metrics") or {}).get("final_equity"))
            if final is not None and not math.isclose(equity[-1][1], final, rel_tol=1e-9, abs_tol=1e-6):
                issues.append("报告的期末权益与权益曲线不一致，已隐藏冲突曲线。")
                equity = []
                curve_conflict = True
        if entry.kind != "evidence" and (verified_file or portfolio_declared) and equity and not curve_conflict:
            for key, point in (("actual_start", equity[0]), ("actual_end", equity[-1])):
                if key in params and _seconds(params[key]) != point[0]:
                    issues.append(f"{key} 与权益曲线时间不一致。")
                    curve_conflict = True
                else:
                    params[key] = datetime.fromtimestamp(point[0], timezone.utc).isoformat()
            if not curve_conflict:
                checks.append("equity")
            if params.get("return_basis") == "simple_no_flows":
                initial, reported = _number(params.get("initial_cash")), _number(metrics.get("total_return_pct"))
                if initial is None or initial <= 0 or reported is None or not math.isclose(
                        (equity[-1][1] / initial - 1) * 100, reported, rel_tol=1e-8, abs_tol=1e-7):
                    issues.append("总收益与期初、期末权益不一致。")
                    curve_conflict = True
                else:
                    checks.append("return")
        try:
            dd = _series(raw.get("drawdown_series") or [], strict=verified_file or portfolio_declared)
            declared = _number(metrics.get("max_drawdown_pct"))
            if equity and (verified_file or portfolio_declared):
                if dd and (dd[0][0] < equity[0][0] or dd[-1][0] > equity[-1][0] or any(v > 0 for _, v in dd)
                           or declared is not None and not math.isclose(min(v for _, v in dd), declared, abs_tol=1e-7)):
                    raise ValueError("回撤曲线窗口或谷底与报告指标不一致。")
                if params.get("drawdown_basis") == "close" and declared is not None:
                    peak = _number(params.get("initial_cash"))
                    if peak is None or peak <= 0:
                        raise ValueError("收盘回撤复核需要正的初始资金。")
                    expected = 0.0
                    for _, value in equity:
                        peak = max(peak, value)
                        expected = min(expected, (value / peak - 1) * 100)
                    if not math.isclose(declared, expected, rel_tol=1e-8, abs_tol=1e-7):
                        raise ValueError("收盘最大回撤与权益曲线不一致。")
                    checks.append("drawdown")
        except ValueError as exc:
            issues.append(str(exc))
            dd = []
            metrics.pop("max_drawdown_pct", None)
        record = {**raw, "params": params, "metrics": metrics, "thread_title": entry.title, "equity_series": equity,
                  "audit": None, "drawdown_series": dd}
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
        portfolio = None
        if entry.kind != "evidence" and portfolio_declared:
            try:
                if raw.get("portfolio") is not None and "portfolio" in files:
                    raise ValueError("组合内容请只提供内联或附件中的一种。")
                payload = raw.get("portfolio") if raw.get("portfolio") is not None else read_portfolio(files["portfolio"])
                portfolio = summarize_portfolio(payload, record["equity_series"], params)
                params["route_symbols"] = list(portfolio["assets"])
                if len(params["route_symbols"]) > 1:
                    params.setdefault("symbol", " + ".join(params["route_symbols"]))
                    params.setdefault("contract_version", 2)
                declared_benchmark = _number(raw.get("bh_return_pct"))
                if portfolio["benchmark_return_pct"] is not None:
                    if not params.get("benchmark_id") or declared_benchmark is None or not math.isclose(
                            portfolio["benchmark_return_pct"], declared_benchmark, abs_tol=1e-7):
                        raise ValueError("基准曲线需要声明一致的基准 ID 和收益。")
                if params.get("price_basis") == "catalog_close":
                    if strict:
                        check_catalog_prices(catalog, payload, portfolio, params, raw.get("data_sources") or [])
                        checks.append("catalog_prices")
                    elif "catalog_prices" in entry.publication_checks:
                        checks.append("catalog_prices")
                checks.append("portfolio")
            except (KeyError, OSError, ValueError, ArithmeticError) as exc:
                issues.append(f"组合数据无法核验：{exc}")
                portfolio = None
        if verified_file and entry.kind != "evidence":
            rows = record.get("trades") or []
            count = metrics.get("trade_count")
            if "trades" in files or raw.get("trades") is not None:
                symbols = set(params.get("route_symbols") or [])
                valid = all(isinstance(row, dict) and (
                    row.get("symbol") is None or isinstance(row["symbol"], str) and
                    (not symbols or row["symbol"] in symbols)) and (
                    len(symbols) < 2 or row.get("symbol") is not None) for row in rows)
                if not valid or count is not None and count != len(rows):
                    issues.append("成交表的标的或笔数与报告声明不一致。")
                    record["trades"] = []
                else:
                    checks.append("trades")
                if valid and portfolio and portfolio["net_pnl"] is not None and params.get("trade_basis") == "position_episodes":
                    sums = dict.fromkeys(symbols, 0.0)
                    for row in rows:
                        amount = _number(row.get("net_pnl"))
                        if amount is None or row.get("symbol") not in sums:
                            sums = {}
                            break
                        sums[row["symbol"]] += amount
                    if any(s not in sums or not math.isclose(sums[s], value, rel_tol=1e-8, abs_tol=1e-7)
                           for s, value in portfolio["net_pnl"].items()):
                        issues.append("逐标的净盈亏无法与完整持仓片段对账。")
                        portfolio = {**portfolio, "net_pnl": None}
                    else:
                        checks.append("leg_pnl")
        fills = None
        if "fills" in files and entry.kind != "evidence":
            try:
                known = params.get("route_symbols") or ([params["symbol"]] if params.get("symbol") else [])
                fills = records.read_fills(files["fills"], metrics.get("fill_count"), known)
                times = [_seconds(row["time"]) for row in fills]
                if any(stamp is None for stamp in times) or times != sorted(times) or (
                    times and equity and (times[0] < equity[0][0] or times[-1] > equity[-1][0] +
                                         ((portfolio or {}).get("interval_seconds") or 1) - 1)
                ):
                    raise ValueError("逐笔成交时间乱序或超出报告区间。")
                checks.append("fills")
            except (OSError, ValueError) as exc:
                issues.append(str(exc))
                fills = None
        has_publication = publication_matches(entry, files)
        if not has_publication:
            issues.append("发布后的报告或数值附件已经改变。请以新版本发布。")
            portfolio = None
            record.update(metrics={}, bh_return_pct=None, equity=[], equity_series=[], drawdown_series=[], trades=[])
        if strict and issues:
            raise ValueError("；".join(issues))
        detail = records.format_detail(record, report_id)
        if portfolio:
            detail["portfolio"] = portfolio
        if entry.kind != "evidence":
            detail["external_validation"] = {"status": "failed" if issues else "consistent" if checks else "partial",
                                             "checks": checks, "published": entry.publication is not None}
        checked_files = {k: v for k, v in files.items() if k != "fills"}
        if has_publication:
            records.fill_cost_totals(detail, checked_files, fills=fills)
        detail["market"] = raw.get("market")
        detail["summary_text"] = str(raw.get("summary") or "")
        detail["research"] = raw.get("research") or {}
        detail["research_metrics"] = raw.get("research_metrics") or {}
        if has_publication and entry.project_root is not None:
            _enrich_project_research(detail, files)
        if not has_publication:
            detail["research"], detail["research_metrics"] = {}, {}
        if isinstance(raw.get("benchmark_symbol"), str):
            detail["benchmark_symbol"] = raw["benchmark_symbol"]
    else:
        try:
            source_document = _read_document(entry.path) if entry.path.suffix.lower() == ".json" else None
        except (OSError, ValueError) as exc:
            issues.append(f"研究文件无法读取：{exc}")
            source_document = None
        raw = source_document if isinstance(source_document, dict) else {}
        record, window = _study_record(raw, entry)
        if strict and entry.phase and not window:
            raise ValueError("所选研究分期没有可读取的结果。")
        equity = []
        if "equity" in files:
            try:
                equity = _equity_file(files["equity"], strict=strict or entry.publication is not None)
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
        if not publication_matches(entry, files):
            issues.append("发布后的研究文件或数值附件已经改变。请以新版本发布。")
            record.update(metrics={}, bh_return_pct=None)
            equity, window, source_document, raw = [], None, None, {}
        if strict and issues:
            raise ValueError("；".join(issues))
        record["equity_series"] = equity
        detail = records.format_detail(record, report_id)
        status = raw.get("status") or raw.get("conclusion")
        detail["summary_text"] = ("M02 牛熊期条件账本，按小时标记价与换汇代理估值。"
                                  if _conditional_a09_cycle(entry, window) else status if isinstance(status, str) else "")
        if entry.format_hint == "research-json" and source_document is not None:
            detail["json_preview"] = _json_preview(source_document)
        if entry.kind == "study":
            result_kind = ("cash_only" if raw.get("financial_result_kind") == "exact_cash_account_no_entries" else
                           "conditional_replay" if raw.get("conditional") or _conditional_a09_cycle(entry, window) else
                           "historical_model")
            if raw:
                detail["research"] = {"mechanism_id": raw.get("id"), "phase": entry.phase,
                                      "qualified": raw.get("qualified"), "result_kind": result_kind,
                                      "rejection_reasons": _research_reasons(raw)}
            verified = bool(equity and record["metrics"].get("final_equity") is not None)
            detail["external_validation"] = {"status": "failed" if issues else "consistent" if verified else "partial",
                                             "checks": ["equity"] if verified else [],
                                             "published": entry.publication is not None}
        if record["bh_return_pct"] is not None:
            detail["benchmark_symbol"] = "BTC"
        detail["research_metrics"] = _window_research_metrics(window)
    if detail.get("research") and detail.get("equity_series"):
        try:
            times = _read_held_unknown_times(files.get("equity"), detail["equity_series"], detail["research_metrics"])
            if times:
                detail["research_coverage"] = {"held_unknown_times": times}
        except (OSError, ValueError, csv.Error) as exc:
            issues.append(f"研究覆盖标记无法核验：{exc}")
            if strict:
                raise ValueError(issues[-1]) from exc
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
