"""Local data catalog: shared references, content-addressed files and exact time coverage."""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from uuid import uuid4

import numpy as np
import pandas as pd

from module.modules.Load_real_kline import DEFAULT_FUNDING_DIR, get_funding_file_path, get_kline_file_path
from module.modules.data_panel import DEFAULT_DATA_DIR
from server import market

VERSION = "qtbs-data-v1"
FORMATS = {"csv", "csv.gz", "parquet", "json", "jsonl", "jsonl.gz", "zip", "binary"}
TIME_UNITS = {"s", "ms", "us", "ns", "iso"}
MINUTE = 60_000


@dataclass(frozen=True)
class DatasetKey:
    venue: str
    market: str
    symbol: str
    kind: str
    interval: str
    variant: str = "exchange"

    @classmethod
    def from_obj(cls, obj):
        if not isinstance(obj, dict):
            raise ValueError("数据请求需要是对象。")
        fields = [obj.get(k) for k in ("venue", "market", "symbol", "kind", "interval")]
        fields.append(obj.get("variant", "exchange"))
        if not all(isinstance(v, str) and 0 < len(v.strip()) <= 120 for v in fields):
            raise ValueError("需要 venue、market、symbol、kind、interval 和有效的 variant。")
        venue, market_type, symbol, kind, interval, variant = (v.strip() for v in fields)
        return cls(venue.lower(), market_type.lower(), symbol.upper(), kind.lower(), interval.lower(), variant)

    @property
    def token(self):
        return json.dumps(asdict(self), sort_keys=True, ensure_ascii=False)


_NATIVE_COLUMNS = {
    "timestamp": "open_time", "open": "open", "high": "high", "low": "low", "close": "close",
    "volume": "volume", "close_time": "close_time", "quote_volume": "qav", "trade_count": "nt",
    "taker_buy_base_volume": "tbv", "taker_buy_quote_volume": "tqv",
}


def interval_ms(value):
    match = re.fullmatch(r"([1-9][0-9]{0,5})(s|m|h|d)", value)
    if not match:
        return None
    return int(match[1]) * {"s": 1000, "m": MINUTE, "h": 3600000, "d": 86400000}[match[2]]


def request_range(start, end):
    def parse(value):
        try:
            if isinstance(value, str) and not re.fullmatch(r"-?[0-9]+", value.strip()):
                when = pd.to_datetime(value, utc=True)
            else:
                when = pd.to_datetime(int(value), unit="ms", utc=True)
            if pd.isna(when):
                raise ValueError
            return int((when - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(milliseconds=1))
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("时间用 UTC ISO 8601 或 Unix 毫秒。") from error
    start_ms, end_ms = parse(start), parse(end)
    if start_ms >= end_ms:
        raise ValueError("结束时间必须晚于开始时间。")
    return start_ms, end_ms


def merge_ranges(ranges):
    merged = []
    for start, end in sorted(ranges):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def intersect(left, right):
    return [(max(a, c), min(b, d)) for a, b in left for c, d in right if max(a, c) < min(b, d)]


def subtract_ranges(windows, covered):
    missing = []
    ranges = merge_ranges(covered)
    for start, end in windows:
        pos = start
        for left, right in ranges:
            if right <= pos:
                continue
            if left >= end:
                break
            if pos < left:
                missing.append((pos, left))
            pos = min(end, max(pos, right))
        if pos < end:
            missing.append((pos, end))
    return missing


def _ceil(stamp, step):
    return -(-stamp // step) * step


def _stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _file_format(path):
    for name in ("csv.gz", "jsonl.gz", "csv", "parquet", "json", "jsonl", "zip"):
        if path.name.lower().endswith("." + name):
            return name
    return "binary"


def _time_ms(series, unit):
    if unit == "iso":
        values = pd.to_datetime(series, utc=True, errors="coerce").dropna()
        return (values - pd.Timestamp("1970-01-01", tz="UTC")).floordiv(pd.Timedelta(milliseconds=1)).to_numpy(dtype=np.int64)
    values = pd.to_numeric(series, errors="coerce").dropna().to_numpy(dtype="float64")
    values = values[np.isfinite(values)]
    return np.floor(values * {"s": 1000, "ms": 1, "us": 0.001, "ns": 0.000001}[unit]).astype(np.int64)


@lru_cache(maxsize=128)
def _scan(path, stamp, file_format, column, unit, step):
    if not column or file_format not in {"csv", "csv.gz", "parquet"}:
        return None, None, ()
    if file_format == "parquet":
        try:
            series = pd.read_parquet(path, columns=[column])[column]
        except (ImportError, OSError, ValueError, KeyError):
            return None, None, ()
    else:
        series = pd.read_csv(path, usecols=[column], compression="gzip" if file_format == "csv.gz" else None)[column]
    ticks = np.unique(_time_ms(series, unit))
    ticks = ticks[(ticks >= -2208988800000) & (ticks <= 4102444800000)]
    if not len(ticks):
        return None, None, ()
    first, last = int(ticks[0]), int(ticks[-1])
    if not step:
        return first, last, ()
    aligned = ticks[ticks % step == 0]
    if not len(aligned):
        return first, last, ()
    cuts = np.flatnonzero(np.diff(aligned) != step)
    starts = np.concatenate((aligned[:1], aligned[cuts + 1]))
    ends = np.concatenate((aligned[cuts], aligned[-1:])) + step
    return first, last, tuple((int(a), int(b)) for a, b in zip(starts, ends))


def _observations(item):
    path = Path(item["path"])
    stamp = _stamp(path)
    if item.get("stamp") is not None and list(stamp) != item["stamp"]:
        raise ValueError("数据引用已改变。")
    if item.get("mutable") and item.get("revision") != f"{stamp[1]}:{stamp[0]}":
        raise ValueError("本地数据正在更新。")
    step = interval_ms(item["key"]["interval"]) if item.get("regular") else None
    when = item.get("timestamp") or {}
    result = _scan(str(path), stamp, item["format"], when.get("column"), when.get("unit", "ms"), step)
    if _stamp(path) != stamp:
        raise ValueError("扫描期间文件发生变化。")
    return result


def native_target(key):
    if not re.fullmatch(r"[A-Z0-9]{2,32}USDT", key.symbol):
        return None
    if key.venue != "binance" or key.variant != "exchange":
        return None
    if key.kind == "kline" and key.market in {"spot", "perpetual"}:
        return Path(DEFAULT_DATA_DIR if key.market == "spot" else market.FUTURES_DATA_DIR).resolve()
    return None


def native_id(key):
    return "native-" + hashlib.sha256(key.token.encode()).hexdigest()[:22]


def _native(item, key, path, columns, timestamp, regular):
    stat = path.stat()
    return {
        "id": native_id(key),
        "key": asdict(key), "path": str(path), "name": path.name, "format": "csv",
        "storage": "native", "source": "Binance public market data", "size": stat.st_size,
        "timestamp": timestamp, "columns": columns, "regular": regular,
        "first_ms": item["first"] * 1000 if item.get("first") is not None else None,
        "last_ms": item["last"] * 1000 if item.get("last") is not None else None,
        "state": "ready", "mutable": True, "revision": f"{stat.st_mtime_ns}:{stat.st_size}",
        "known_holes": item.get("known_holes"),
    }


class DataCatalog:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.objects = self.root / "objects"
        self.database = self.root / "catalog.sqlite3"

    @contextmanager
    def _connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS datasets (
                id TEXT PRIMARY KEY, key TEXT NOT NULL, digest TEXT NOT NULL, manifest TEXT NOT NULL,
                UNIQUE (key, digest)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS empty_probes (
                key TEXT NOT NULL, first_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, expires REAL NOT NULL,
                PRIMARY KEY(key, first_ms, end_ms)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS download_claims (
                id TEXT PRIMARY KEY, key TEXT NOT NULL, owner TEXT NOT NULL, ranges TEXT NOT NULL, expires REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS download_claims_key ON download_claims(key, expires)")
            yield db

    @staticmethod
    def _claims(db, key, windows, now):
        claims = []
        for identifier, owner, ranges, expires in db.execute(
            "SELECT id, owner, ranges, expires FROM download_claims WHERE key=? AND expires>? ORDER BY rowid",
            (key.token, now),
        ):
            overlaps = merge_ranges(intersect(windows, json.loads(ranges)))
            if overlaps:
                claims.append({"id": identifier, "owner": owner, "ranges": overlaps, "expires_ms": int(expires * 1000)})
        return claims

    def active_claims(self, key, windows):
        if not windows or not self.database.is_file():
            return []
        with self._connect() as db:
            return self._claims(db, key, windows, time.time())

    def reserve_download(self, key, windows, owner, ttl_seconds):
        windows = merge_ranges(windows)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("DELETE FROM download_claims WHERE expires<=?", (now,))
            claims = self._claims(db, key, windows, now)
            available = subtract_ranges(windows, [part for claim in claims for part in claim["ranges"]])
            grant = None
            if available:
                identifier = uuid4().hex
                expires = now + ttl_seconds
                db.execute("INSERT INTO download_claims VALUES (?, ?, ?, ?, ?)",
                           (identifier, key.token, owner, json.dumps(available), expires))
                grant = {"id": identifier, "owner": owner, "ranges": available, "expires_ms": int(expires * 1000)}
        return grant, claims

    def release_download(self, claim_id):
        with self._connect() as db:
            return bool(db.execute("DELETE FROM download_claims WHERE id=?", (claim_id,)).rowcount)

    def renew_download(self, claim_id, ttl_seconds):
        now = time.time()
        expires = now + ttl_seconds
        with self._connect() as db:
            result = db.execute("UPDATE download_claims SET expires=? WHERE id=? AND expires>?",
                                (expires, claim_id, now))
            if not result.rowcount:
                raise KeyError(claim_id)
        return {"id": claim_id, "expires_ms": int(expires * 1000)}

    def recently_empty(self, key):
        if not self.database.is_file():
            return []
        with self._connect() as db:
            return list(db.execute("SELECT first_ms, end_ms FROM empty_probes WHERE key=? AND expires>?",
                                   (key.token, time.time())))

    def mark_empty(self, key, start, end):
        with self._connect() as db:
            db.execute("DELETE FROM empty_probes WHERE expires<=?", (time.time(),))
            db.execute("INSERT OR REPLACE INTO empty_probes VALUES (?, ?, ?, ?)",
                       (key.token, start, end, time.time() + 24 * 3600))

    def _native_entries(self):
        for item in market.datasets():
            market_type = "spot" if item["market"] == "spot" else "perpetual"
            key = DatasetKey("binance", market_type, item["symbol"], "kline", "1m")
            folder = native_target(key)
            if folder:
                path = folder / Path(get_kline_file_path(key.symbol)).name
                try:
                    yield _native(item, key, path, _NATIVE_COLUMNS, {"column": "open_time", "unit": "ms"}, True)
                except OSError:
                    continue
        root = Path(DEFAULT_FUNDING_DIR).resolve()
        for path in sorted(root.glob("*_FUNDING.csv")):
            key = DatasetKey("binance", "perpetual", path.name.removesuffix("_FUNDING.csv"), "funding", "event")
            try:
                yield _native({}, key, path, {"timestamp": "funding_time", "funding_rate": "funding_rate"},
                              {"column": "funding_time", "unit": "ms"}, False)
            except OSError:
                continue

    @staticmethod
    def _state(item):
        try:
            stamp = list(_stamp(Path(item["path"])))
        except OSError:
            return {**item, "state": "missing"}
        if stamp != item["stamp"]:
            return {**item, "state": "changed"}
        return {**item, "state": "ready"}

    def datasets(self):
        out = list(self._native_entries())
        if self.database.is_file():
            with self._connect() as db:
                out += [self._state(json.loads(row[0])) for row in db.execute("SELECT manifest FROM datasets ORDER BY rowid")]
        return out

    def dataset(self, dataset_id):
        for item in self.datasets():
            if item["id"] == dataset_id:
                return item
        raise KeyError(dataset_id)

    def register(self, manifest):
        key = DatasetKey.from_obj(manifest)
        raw_path = manifest.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            raise ValueError("需要数据文件路径。")
        path = Path(raw_path).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("请选择数据文件。")
        storage = manifest.get("storage", "reference")
        file_format = manifest.get("format") or _file_format(path)
        if (not isinstance(storage, str) or storage not in {"reference", "managed"}
                or not isinstance(file_format, str) or file_format not in FORMATS):
            raise ValueError("数据格式或保存方式不受支持。")
        timestamp = manifest.get("timestamp") or {}
        if not isinstance(timestamp, dict) or (timestamp and
            (not isinstance(timestamp.get("column"), str) or not isinstance(timestamp.get("unit"), str)
             or timestamp["unit"] not in TIME_UNITS)):
            raise ValueError("timestamp 需要包含 column 和 s/ms/us/ns/iso 单位。")
        columns = manifest.get("columns", {})
        if not isinstance(columns, dict) or any(not isinstance(v, str) for v in columns.values()):
            raise ValueError("columns 需要是从标准名到原列名的对象。")
        provenance = manifest.get("provenance", {})
        if not isinstance(provenance, dict):
            raise ValueError("provenance 需要是 JSON 对象。")
        regular = manifest.get("regular", False)
        if not isinstance(regular, bool) or (regular and (not timestamp or not interval_ms(key.interval))):
            raise ValueError("规则时间序列需要时间列、单位和固定间隔。")
        source_stamp = _stamp(path)
        digest = hashlib.sha256()
        scratch = None
        try:
            with path.open("rb") as reader:
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    digest.update(chunk)
            if _stamp(path) != source_stamp:
                raise ValueError("数据文件在登记期间发生变化，请重新登记。")
            sha256 = digest.hexdigest()
            destination = self.objects / f"{sha256}.{file_format}"
            if storage == "managed" and not destination.is_file():
                self.objects.mkdir(parents=True, exist_ok=True)
                verified = hashlib.sha256()
                with tempfile.NamedTemporaryFile(dir=self.objects, prefix=".incoming-", suffix=".tmp", delete=False) as writer:
                    scratch = Path(writer.name)
                    with path.open("rb") as reader:
                        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                            verified.update(chunk)
                            writer.write(chunk)
                if verified.hexdigest() != sha256:
                    raise ValueError("数据文件在复制时发生变化，请重新登记。")
                try:
                    os.link(scratch, destination)
                except FileExistsError:
                    pass
                except OSError:
                    if not destination.exists():
                        os.replace(scratch, destination)
            current = destination if storage == "managed" else path
            item = {
                "version": VERSION, "id": "ds-" + hashlib.sha256((key.token + sha256).encode()).hexdigest()[:32],
                "key": asdict(key), "path": str(current), "name": path.name, "origin_path": str(path),
                "sha256": sha256, "stamp": list(_stamp(current)), "size": source_stamp[0],
                "format": file_format, "storage": storage, "source": str(manifest.get("source") or ""),
                "timestamp": timestamp, "columns": columns, "regular": regular, "mutable": False,
                "provenance": provenance,
            }
            try:
                first, last, _ = _observations(item)
            except (OSError, ValueError, KeyError) as error:
                raise ValueError(f"读取时间列失败：{error}") from error
            item.update(first_ms=first, last_ms=last)
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT manifest FROM datasets WHERE id=?", (item["id"],)).fetchone()
                if previous:
                    old = self._state(json.loads(previous[0]))
                    if any(item[key] != old.get(key) for key in ("format", "timestamp", "columns", "regular")):
                        raise ValueError("同一数据内容已登记不同的列映射或时间口径，请用不同的 variant。")
                    if old["state"] == "ready" and (storage == old["storage"] or old["storage"] == "managed"):
                        return {**old, "reused": True}
                db.execute("INSERT OR REPLACE INTO datasets VALUES (?, ?, ?, ?)",
                           (item["id"], key.token, sha256, json.dumps(item, ensure_ascii=False)))
            return {**item, "state": "ready", "reused": False}
        finally:
            if scratch:
                scratch.unlink(missing_ok=True)

    def normalized_csv(self, dataset_id, start, end):
        return self.normalized_frame(self.dataset(dataset_id), start, end).to_csv(index=False)

    def normalized_frame(self, item, start, end):
        timestamp = item.get("timestamp") or {}
        if item["state"] != "ready" or not timestamp:
            raise ValueError("数据文件或已声明时间列不可用。")
        path = Path(item["path"])
        stamp = _stamp(path)
        if item.get("stamp") is not None and list(stamp) != item["stamp"]:
            raise ValueError("数据文件已经改变。")
        if item.get("mutable") and item.get("revision") != f"{stamp[1]}:{stamp[0]}":
            raise ValueError("原生行情版本已经改变。")
        columns = {**item.get("columns", {}), "timestamp": timestamp["column"]}
        names = list(dict.fromkeys(columns.values()))
        fmt = item["format"]
        if fmt in {"csv", "csv.gz"}:
            frames = pd.read_csv(path, usecols=names, chunksize=250_000,
                                 compression="gzip" if fmt == "csv.gz" else None)
        elif fmt == "parquet":
            frames = (pd.read_parquet(path, columns=names),)
        else:
            raise ValueError("标准 CSV 导出支持带映射的 CSV、压缩 CSV 和可读取的 Parquet。")
        pieces = []
        unit = timestamp["unit"]
        for frame in frames:
            when = frame[timestamp["column"]]
            if unit == "iso":
                parsed = pd.to_datetime(when, errors="coerce", utc=True)
                times = (parsed - pd.Timestamp("1970-01-01", tz="UTC")).floordiv(pd.Timedelta(milliseconds=1))
            else:
                times = np.floor(pd.to_numeric(when, errors="coerce") * {"s": 1000, "ms": 1, "us": .001, "ns": .000001}[unit])
            mask = times.ge(start) & times.lt(end)
            if not mask.any():
                continue
            output = pd.DataFrame({"timestamp": times[mask].astype("int64")})
            for standard, original in columns.items():
                if standard != "timestamp":
                    output[standard] = frame.loc[mask, original]
            pieces.append(output)
        if _stamp(path) != stamp:
            raise ValueError("文件正在更新，请重新查询。")
        if not pieces:
            return pd.DataFrame(columns=["timestamp", *(name for name in columns if name != "timestamp")])
        return pd.concat(pieces, ignore_index=True).sort_values("timestamp", kind="stable")

    def import_research(self, directory):
        if not isinstance(directory, (str, Path)) or not str(directory).strip():
            raise ValueError("请选择现有的研究数据目录。")
        root = Path(directory).expanduser().resolve(strict=True)
        folder = root / "normalized" if (root / "normalized").is_dir() else root
        bars = {**_NATIVE_COLUMNS, "timestamp": "timestamp", "quote_volume": "quote_volume",
                "trade_count": "trades", "taker_buy_base_volume": "taker_base", "taker_buy_quote_volume": "taker_quote"}
        targets = {
            "klines": ("binance", "perpetual", "kline", "1h", "timestamp", "ms", bars, True),
            "spot": ("binance", "spot", "kline", "1h", "timestamp", "ms", bars, True),
            "markPriceKlines": ("binance", "perpetual", "mark_price", "1h", "timestamp", "ms", bars, True),
            "fundingRate": ("binance", "perpetual", "funding", "event", "timestamp", "ms",
                            {"timestamp": "timestamp", "funding_rate": "rate", "interval_hours": "interval_hours"}, False),
            "us": ("yahoo", "us_equity", "kline", "1d", "date", "iso",
                   {c: c for c in ("date", "open", "high", "low", "close", "volume", "adjclose")}, False),
            "onchain": ("coinmetrics", "blockchain", "network_metrics", "1d", "time", "iso", {}, False),
        }
        results, errors = [], []
        for file in sorted(folder.glob("*.csv.gz")):
            prefix, separator, symbol = file.name.removesuffix(".csv.gz").partition("_")
            if not separator or prefix not in targets:
                continue
            venue, market_type, kind, interval, column, unit, columns, regular = targets[prefix]
            try:
                available = pd.read_csv(file, nrows=0).columns
                mapping = {standard: original for standard, original in columns.items() if original in available}
                options = {}
                if prefix == "onchain":
                    symbol, _, snapshot = symbol.partition("_")
                    options = {"variant": snapshot or "community-snapshot"}
                    mapping = {name: name for name in available if name != column}
                if column not in available:
                    raise ValueError("缺时间列")
                results.append(self.register({
                    "path": str(file), "venue": venue, "market": market_type, "kind": kind,
                    "symbol": symbol, "interval": interval, "storage": "reference",
                    "source": "Research normalized archive", "timestamp": {"column": column, "unit": unit},
                    "columns": mapping, "regular": regular, **options,
                }))
            except (OSError, ValueError) as error:
                errors.append({"path": str(file), "message": str(error)})
        if not results and not errors:
            raise ValueError("目录内没有可识别的研究规范化数据。")
        return {"datasets": results, "errors": errors}

    def resolve_many(self, requests, *, prefer_immutable=False):
        inventory = self.datasets()
        return [self.resolve(key, start, end, inventory=inventory, prefer_immutable=prefer_immutable)
                for key, start, end in requests]

    def resolve(self, key, start, end, *, dataset_ids=None, inventory=None, prefer_immutable=False):
        step = interval_ms(key.interval)
        match = asdict(key)
        selected, plan = [], []
        needed = [(_ceil(start, step), _ceil(end, step))] if step else [(start, end)]
        needed = [(a, b) for a, b in needed if a < b]
        if inventory is None:
            inventory = self.datasets()
        if dataset_ids is not None:
            inventory = [item for item in inventory if item["id"] in dataset_ids]
        candidates = sorted(inventory, key=lambda item: (
            item["key"]["interval"] != key.interval,
            item.get("mutable", True) if prefer_immutable else item["storage"] != "native",
        ))
        for source in candidates:
            item = dict(source)
            candidate = item["key"]
            same = candidate == match
            finer = (not same and key.kind == "kline" and step and
                     all(candidate[k] == v for k, v in match.items() if k != "interval") and
                     (source_step := interval_ms(candidate["interval"])) and not step % source_step and
                     start % step == 0 and end % step == 0)
            if not same and not finer:
                continue
            selected.append(item)
            if item["state"] != "ready" or not item.get("regular") or not needed:
                continue
            try:
                first, last, coverage = _observations(item)
            except (OSError, ValueError, KeyError):
                continue
            item.update(first_ms=first, last_ms=last)
            if finer:
                coverage = [(_ceil(a, step), b // step * step) for a, b in coverage]
            spans = intersect(needed, coverage)
            if spans:
                plan.append({"dataset_id": item["id"], "ranges": spans, "aggregate_to": key.interval if finer else None})
                needed = subtract_ranges(needed, spans)
        usable = any(item["state"] == "ready" for item in selected)
        status = "complete" if not needed else "partial" if plan else "unverified" if usable else "missing"
        return {
            "key": match, "start_ms": start, "end_ms": end, "status": status,
            "parts": plan, "missing": needed, "datasets": selected, "range_semantics": "[start, end) UTC",
        }
