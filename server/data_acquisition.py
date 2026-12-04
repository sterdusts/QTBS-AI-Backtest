"""Bounded downloads share the existing single-writer market queue."""
from dataclasses import dataclass, field, replace
import threading
import time
from uuid import uuid4

from module.modules import fetch_queue
from module.modules.Load_real_kline import kline_market_type
from server.data_catalog import MINUTE, interval_ms, merge_ranges, native_target, subtract_ranges


def _download(symbol, start, end, folder):
    from cryptocurrency_data.obtain_K_data import fetch_and_merge_range
    return fetch_and_merge_range(symbol, start, end - 1, save_dir=str(folder),
                                 market_type=kline_market_type(str(folder)))


@dataclass
class Pull:
    id: str
    key: object
    folder: object
    pending: list = field(default_factory=list)
    reserved: list = field(default_factory=list)
    requested: list = field(default_factory=list)
    queries: list = field(default_factory=list)
    waiting_on_claims: list = field(default_factory=list)
    attempted: list = field(default_factory=list)
    deferred: list = field(default_factory=list)
    retry_empty: bool = False
    errors: list = field(default_factory=list)
    status: str = "queued"
    result: list = field(default_factory=list)

    def snapshot(self):
        return {
            "id": self.id, "status": self.status, "key": self.key.__dict__,
            "requested": list(self.requested), "attempted": list(self.attempted), "errors": list(self.errors),
            "recently_empty": list(self.deferred), "waiting_on_claims": list(self.waiting_on_claims),
            "result": list(self.result),
        }


class DataAcquisition:
    def __init__(self, catalog, downloader=None, clock=None):
        self.catalog = catalog
        self.downloader = downloader or _download
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._active = {}
        self._jobs = {}

    def get(self, job_id):
        with self._lock:
            return self._jobs[job_id].snapshot()

    def request(self, key, start, end, retry_empty=False):
        resolution = self.catalog.resolve(key, start, end)
        if resolution["status"] == "complete":
            return {"status": "reused", "resolution": resolution}

        folder = native_target(key)
        step = interval_ms(key.interval)
        if not folder or not step or step % MINUTE or start % step or end % step:
            return {"status": "manual", "resolution": resolution,
                    "reason": "内置拉取支持 Binance 现货和 USDT 永续 K 线。其他数据可使用任意工具拉取后登记。"}
        native_key = replace(key, interval="1m")
        windows = list(map(tuple, resolution["missing"]))
        with self._lock:
            job = self._active.get(native_key)
            if job:
                if (key, start, end) not in job.queries:
                    job.queries.append((key, start, end))
                if (start, end) not in job.requested:
                    job.requested.append((start, end))
                uncovered = subtract_ranges(windows, job.reserved)
                if retry_empty and not job.retry_empty:
                    uncovered = merge_ranges(uncovered + job.deferred)
                job.pending.extend(uncovered)
                job.reserved = merge_ranges(job.reserved + windows)
                job.retry_empty = job.retry_empty or retry_empty
                return {"status": "joined", "job": job.snapshot(), "resolution": resolution}
            job = Pull(uuid4().hex, native_key, folder, pending=windows, reserved=list(windows),
                       requested=[(start, end)], queries=[(key, start, end)], retry_empty=retry_empty)
            self._jobs[job.id] = job
            self._active[native_key] = job
            if len(self._jobs) > 256:
                self._jobs = {j.id: j for j in self._jobs.values() if j.status in {"queued", "running"}}
        fetch_queue.enqueue_bounded(key.symbol, str(folder), job.id, lambda: self._run(job))
        return {"status": "queued", "job": job.snapshot(), "resolution": resolution}

    def _run(self, job):
        try:
            while True:
                with self._lock:
                    job.status = "running"
                    windows = merge_ranges(job.pending)
                    job.pending.clear()
                    queries = list(job.queries)
                    retry_empty = job.retry_empty
                if not windows:
                    validated = self.catalog.resolve_many(queries)
                    with self._lock:
                        if job.pending or job.queries != queries:
                            continue
                        job.result = validated
                        job.status = ("complete" if all(r["status"] == "complete" for r in validated)
                                      else "failed" if job.errors else "partial")
                        self._active.pop(job.key, None)
                        return "；".join(error["message"] for error in job.errors) if job.status == "failed" else ""
                closed_end = int(self.clock() * 1000) // MINUTE * MINUTE
                missing = merge_ranges(
                    (a, min(b, closed_end))
                    for start, end in windows
                    for a, b in self.catalog.resolve(job.key, start, end)["missing"]
                )
                empty = [] if retry_empty else self.catalog.recently_empty(job.key)
                with self._lock:
                    needed = subtract_ranges(missing, job.attempted + empty)
                    job.deferred = merge_ranges(job.deferred + subtract_ranges(missing, needed + job.attempted))
                if not needed:
                    continue
                grant, blocked = self.catalog.reserve_download(job.key, needed, "QTBS", 24 * 3600)
                with self._lock:
                    job.waiting_on_claims.extend(blocked)
                if grant is None:
                    continue
                try:
                    # A collector may have registered these ranges immediately before releasing its claim.
                    remaining = merge_ranges(
                        (a, b) for start, end in grant["ranges"]
                        for a, b in self.catalog.resolve(job.key, start, end)["missing"]
                    )
                    for start, end in remaining:
                        with self._lock:
                            job.attempted.append((start, end))
                        try:
                            downloaded = self.downloader(job.key.symbol, start, end, job.folder)
                            if downloaded is None:
                                raise OSError("上游未返回可确认的结果。")
                            if downloaded == 0:
                                self.catalog.mark_empty(job.key, start, end)
                        except Exception as error:
                            with self._lock:
                                job.errors.append({"start_ms": start, "end_ms": end, "message": str(error)})
                finally:
                    self.catalog.release_download(grant["id"])
        except Exception as error:
            with self._lock:
                job.status = "failed"
                job.errors.append({"message": str(error)})
                self._active.pop(job.key, None)
            raise
