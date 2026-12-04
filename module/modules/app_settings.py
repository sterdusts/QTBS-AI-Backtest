"""本机设置：AI 各环节用的模型名、新会话的默认运行配置（设置页可改）。

存在 Past_data/settings.json（已在 .gitignore 里，只属于这台电脑）。读的时候和默认值合并，
文件不存在或某项写坏了就用默认值，不会让生成 / 审查因为设置文件出错而跑不起来。
API Key 不放这里：仍在项目根目录的 .env（见 module/AI/api_config.py 的 set_api_key）。
"""

from __future__ import annotations

import json
import os
import re
import threading

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SETTINGS_PATH = os.path.join(BASE_DIR, "Past_data", "settings.json")

MODEL_ROLES = ("generate", "review", "interpret", "inquiry")
MODEL_DEFAULTS = {"generate": "deepseek-v4-flash", "review": "deepseek-v4-pro",
                  "interpret": "deepseek-v4-flash", "inquiry": "deepseek-v4-pro"}
# 设置页的下拉建议；也可以直接输入列表外的模型名
MODEL_SUGGESTIONS = ["deepseek-v4-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-reasoner"]
TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"]
RUN_DEFAULTS = {"symbol": "BTCUSDT", "timeframe": "4h", "start": "2017-01-01", "initial_cash": 1000,
                "leverage": 1, "position_size_percent": 100, "fee_rate_percent": 0.05, "slippage_percent": 0}

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}USDT$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LOCK = threading.Lock()


def _read() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _number(value, lo, hi, *, integer=False, name):
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是数字") from None
    if integer and float(value) != number:
        raise ValueError(f"{name} 必须是整数")
    if not lo <= number <= hi:
        raise ValueError(f"{name} 应在 {lo} 到 {hi} 之间")
    return number


def clean_models(models: dict) -> dict:
    out = {}
    for role, name in (models or {}).items():
        if role not in MODEL_ROLES:
            raise ValueError(f"未知的模型用途：{role}")
        name = str(name or "").strip()
        if not _MODEL_RE.match(name):
            raise ValueError(f"模型名格式不对：{name or '（空）'}")
        out[role] = name
    return out


def clean_defaults(defaults: dict) -> dict:
    d = defaults or {}
    out = {}
    if "symbol" in d:
        symbol = str(d["symbol"] or "").strip().upper()
        if not _SYMBOL_RE.match(symbol):
            raise ValueError("交易标的应是 USDT 交易对，例如 BTCUSDT")
        out["symbol"] = symbol
    if "timeframe" in d:
        if d["timeframe"] not in TIMEFRAMES:
            raise ValueError("K 线周期只能是 " + " / ".join(TIMEFRAMES))
        out["timeframe"] = d["timeframe"]
    if "start" in d:
        start = str(d["start"] or "").strip()
        if not _DATE_RE.match(start) or not "2009-01-01" <= start <= "2100-01-01":
            raise ValueError("开始日期格式应为 YYYY-MM-DD")
        out["start"] = start
    if "initial_cash" in d:
        out["initial_cash"] = _number(d["initial_cash"], 1, 1e12, name="初始资金")
    if "leverage" in d:
        out["leverage"] = _number(d["leverage"], 1, 200, integer=True, name="杠杆")
    if "position_size_percent" in d:
        out["position_size_percent"] = _number(d["position_size_percent"], 1, 100, name="仓位比例")
    if "fee_rate_percent" in d:
        out["fee_rate_percent"] = _number(d["fee_rate_percent"], 0, 5, name="手续费率")
    if "slippage_percent" in d:
        out["slippage_percent"] = _number(d["slippage_percent"], 0, 5, name="滑点")
    for key in d:
        if key not in RUN_DEFAULTS:
            raise ValueError(f"未知的配置项：{key}")
    return out


def load_settings() -> dict:
    """{"models": {...}, "defaults": {...}}，已和默认值合并；文件里写坏的项忽略。"""
    raw = _read()
    models = dict(MODEL_DEFAULTS)
    for role, name in (raw.get("models") or {}).items():
        try:
            models.update(clean_models({role: name}))
        except ValueError:
            pass
    defaults = dict(RUN_DEFAULTS)
    for key, value in (raw.get("defaults") or {}).items():
        try:
            defaults.update(clean_defaults({key: value}))
        except ValueError:
            pass
    return {"models": models, "defaults": defaults}


def model_for(role: str) -> str:
    return load_settings()["models"].get(role) or MODEL_DEFAULTS[role]


def save_settings(*, models: dict | None = None, defaults: dict | None = None) -> dict:
    """校验后合并写入（原子替换）；返回合并后的完整设置。校验不过抛 ValueError，什么都不写。"""
    new_models = clean_models(models) if models is not None else {}
    new_defaults = clean_defaults(defaults) if defaults is not None else {}
    with _LOCK:
        raw = _read()
        raw["models"] = {**(raw.get("models") or {}), **new_models}
        raw["defaults"] = {**(raw.get("defaults") or {}), **new_defaults}
        os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    return load_settings()
