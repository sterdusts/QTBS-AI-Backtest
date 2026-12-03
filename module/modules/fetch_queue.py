"""
K 线数据拉取队列：统一所有拉取路径的串行化、进度状态与显示。

三条拉取路径**共用同一条队列、同一份去重、同一进度计数**：
1. 启动自动更新（webUI demo.load）：扫描本地交易对依次更新（首次为空则拉默认币种）
2. 手动更新按钮（webUI）：更新本地全部交易对
3. 回测按需拉取（data_panel）：fetch_blocking 把所需币种认领/插队到队首后
   阻塞等待 worker 拉完，自己绝不另起一次下载

并发模型（持久 worker + Condition + generation）：
- 单一**持久** worker 线程：队列空时在 Condition 上 wait，被 enqueue/
  fetch_blocking/reset notify 唤醒，绝不自然退出。消除了「worker 退出与
  重启之间的 lost-wakeup / 双 worker / 批次边界 TOCTOU」一整类竞态。
- 所有共享状态读写都在 _COND（同一把 RLock）内；改状态后 notify_all。
- generation（_GEN）：reset / 开新批时自增。worker 拿任务时记下 gen，下载
  完仅当 gen 未变才计数——in-flight 下载被 reset 作废时不污染新批计数。
- 回测按需拉取（fetch_blocking）：把币种插到队首优先拉、阻塞等它拉完。
  **不再暂停后台批量**——下载器用原子写（atomic_write_csv）保证回测读文件
  永远完整，更新与回测可安全并行，无需暂停。

当前币种进度：Binance get_historical_klines 是阻塞黑盒、无中途回调，
所以「当前币种」只做活动指示（脉冲），总进度 = 已完成/总数（精确）。
"""

from contextlib import contextmanager
import errno
from collections import Counter
import hashlib
import os
import threading
import time

from module.modules import data_integrity
from module.modules.Load_real_kline import (
    Obtain_K,
    has_kline_data,
    kline_market_type,
    normalize_symbol,
)


# 首次使用（本地无任何数据）时默认初次拉取的币种
DEFAULT_INITIAL_SYMBOLS = ["BTCUSDT", "ETHUSDT"]

# 后台「先检查/修复缺口、再增量更新」总开关（默认开）。检查走白名单（只查未白名单月
# + 最新月），开销随检查轮次收敛；修复仅在确有缺口时拉对应区间。
_INTEGRITY_ENABLED = True


def set_integrity_enabled(enabled: bool) -> None:
    global _INTEGRITY_ENABLED
    _INTEGRITY_ENABLED = bool(enabled)

# 一批任务完成后，进度区保留"全部完成"显示的秒数
_FINISHED_HOLD_SECONDS = 6.0

# 回测按需拉取的最长等待（秒）：超时则放行回测，用现有数据
_BLOCKING_TIMEOUT = 900.0

_LOCK = threading.RLock()
_COND = threading.Condition(_LOCK)

_QUEUE: list = []          # 待拉币种（FIFO，回测按需插队首）
_QUEUED: set = set()       # 在队列中或正在拉取的币种（去重用）
_MODE: dict = {}           # symbol -> "initial" | "update"
_DIR_OF: dict = {}         # (symbol, normalized directory, request id) -> pull directory
_WORK_OF: dict = {}        # 同一个 worker 执行有边界的拉取，避免和增量更新交叉写入
_ALL: list = []            # 本批登记过的全部币种（顺序，供悬停清单）
_ERRORS: list = []         # 失败币种
_ERROR_MSG: dict = {}       # 失败币种 -> 失败原因（异常类型 + 信息，给界面展示）
_CURRENT = None            # 正在拉取的币种
_TOTAL = 0                 # 本批总数
_DONE = 0                  # 已完成数（成功+失败）
_FINISHED_AT = None        # 本批完成时间戳
_GEN = 0                   # 批次代号：reset/开新批自增，作废 in-flight 计数
_WORKER = None             # 持久后台 worker 线程
_FORCE_INTEGRITY: set = set()   # 本轮需【强制全量】完整性检查的币种（手动检查按钮）


def _reset_locked():
    """在锁内重置一批的计数与队列；自增 _GEN 作废 in-flight 下载的计数。"""
    global _TOTAL, _DONE, _FINISHED_AT, _GEN
    _QUEUE.clear()
    _QUEUED.clear()
    _MODE.clear()
    _DIR_OF.clear()
    _WORK_OF.clear()
    _ALL.clear()
    _ERRORS.clear()
    _ERROR_MSG.clear()
    _FORCE_INTEGRITY.clear()
    _TOTAL = 0
    _DONE = 0
    _FINISHED_AT = None
    _GEN += 1


def _maybe_start_new_batch_locked():
    """上一批已完成且处于空闲态时，开新批前清零计数。"""
    if not _QUEUE and _CURRENT is None and _FINISHED_AT is not None:
        _reset_locked()


def _classify_mode(symbol: str, data_dir: str) -> str:
    return "update" if has_kline_data(symbol, data_dir=data_dir) else "initial"


def _key(symbol, data_dir, request_id=""):
    return normalize_symbol(symbol), os.path.normcase(os.path.abspath(data_dir)), request_id


def _register_locked(key, data_dir, front=False, force_integrity=False, work=None):
    global _TOTAL, _FINISHED_AT

    if key == _CURRENT:
        return
    if force_integrity:
        _FORCE_INTEGRITY.add(key)
    if key in _QUEUED:
        if front and key in _QUEUE:
            _QUEUE.remove(key)
            _QUEUE.insert(0, key)
        return

    _DIR_OF[key] = data_dir
    if work is not None:
        _WORK_OF[key] = work
    _QUEUED.add(key)
    _MODE[key] = _classify_mode(key[0], data_dir)
    _ALL.append(key)
    _TOTAL += 1
    _FINISHED_AT = None
    if front:
        _QUEUE.insert(0, key)
    else:
        _QUEUE.append(key)


@contextmanager
def _write_slot(symbol, data_dir):
    # OS locks are released when the writer exits. Staging and output remain on the same volume.
    root = os.path.join(data_dir, ".staging")
    os.makedirs(root, exist_ok=True)
    suffix = hashlib.sha256(symbol.encode()).hexdigest()[:24]
    with open(os.path.join(root, f"pull-{suffix}.lock"), "a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            expires = time.monotonic() + _BLOCKING_TIMEOUT
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLOCK) or time.monotonic() >= expires:
                        raise
                    time.sleep(.15)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


def _ensure_worker_locked():
    """启动持久 worker（仅首次 / 崩溃恢复）。"""
    global _WORKER
    if _WORKER is not None and _WORKER.is_alive():
        return
    _WORKER = threading.Thread(target=_run, name="qtbs-fetch-worker", daemon=True)
    _WORKER.start()


def enqueue(symbols, data_dir, force_integrity: bool = False) -> list:
    """批量登记币种并确保 worker 运行。返回真正新入队的币种。
    force_integrity=True：本批强制全量完整性检查（手动「检查并修复」按钮用）。"""
    with _COND:
        _maybe_start_new_batch_locked()
        added = []
        for raw in symbols:
            key = _key(raw, data_dir)
            if key not in _QUEUED and key != _CURRENT:
                added.append(key[0])
            _register_locked(key, data_dir, force_integrity=force_integrity)
        _ensure_worker_locked()
        _COND.notify_all()
        return added


def enqueue_bounded(symbol, data_dir, request_id, work) -> None:
    """Share the writer with normal updates and on-demand backtests."""
    with _COND:
        _maybe_start_new_batch_locked()
        _register_locked(_key(symbol, data_dir, request_id), data_dir, work=work)
        _ensure_worker_locked()
        _COND.notify_all()


def fetch_blocking(symbol, data_dir, timeout: float = _BLOCKING_TIMEOUT) -> None:
    """回测按需拉取（仅用于本地完全无该币种数据时）：把币种插到队首优先拉，
    阻塞等 worker 拉完。

    自己绝不另起下载——与批量更新共用队列/去重/计数，不会重复拉、计数也
    只由 worker 加一次。不暂停后台批量（原子写保证读写并行安全）。
    超时后放行回测（用现有数据，见模块文档与契约）。
    """
    key = _key(symbol, data_dir)

    with _COND:
        _maybe_start_new_batch_locked()
        _register_locked(key, data_dir, front=True)
        _ensure_worker_locked()
        _COND.notify_all()

    deadline = time.time() + timeout
    with _COND:
        while key in _QUEUE or _CURRENT == key:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            _COND.wait(remaining)


def _run():
    """持久 worker：串行消费队列（FIFO，回测插队首优先），绝不自然退出。"""
    global _CURRENT, _DONE, _FINISHED_AT

    while True:
        with _COND:
            while not _QUEUE:
                _COND.wait()
            cand = _QUEUE.pop(0)
            _CURRENT = cand
            gen = _GEN
            data_dir = _DIR_OF.get(cand)
            work = _WORK_OF.pop(cand, None)
            symbol = cand[0]
            force_integrity = cand in _FORCE_INTEGRITY
            _FORCE_INTEGRITY.discard(cand)

        ok = False
        err_msg = ""
        try:
            with _write_slot(symbol, data_dir):
                if work is not None:
                    err_msg = work() or ""
                    ok = not err_msg
                else:
                    if _INTEGRITY_ENABLED and data_dir:
                        try:
                            data_integrity.check_and_repair(
                                symbol, data_dir, force=force_integrity, market_type=kline_market_type(data_dir),
                            )
                        except Exception:
                            pass
                    result = Obtain_K(symbol, save_dir=data_dir)
                    ok = bool(has_kline_data(symbol, data_dir=data_dir)) and not getattr(result, "empty", False)
                    if not ok:
                        err_msg = "未取得可确认的更新（交易对不可用或网络错误）。已有本地文件保留。"
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}"[:300]
            # 注：原子写在重试预算耗尽时会抛 Load_real_kline.AtomicWriteConflict
            # （OSError 子类，代表「数据其实已下好、只是 os.replace 被读句柄
            # 长期占用」），语义上应可重试而非永久失败。但「冲突标的免疫去重
            # 抑制并重排队」需改动 data_panel._REFRESHED_SYMBOLS（非本文件归属），
            # 故此处暂统一记为失败；指数退避预算（~45s）已让正常并发读期间的
            # 写入几乎总能成功，把冲突落到这里的概率压到极低。
            ok = False

        with _COND:
            # 仅当本批未被 reset（gen 未变）才计数，避免作废批污染
            if gen == _GEN:
                _QUEUED.discard(cand)
                _DONE += 1
                if not ok and cand not in _ERRORS:
                    _ERRORS.append(cand)
                if not ok:
                    _ERROR_MSG[cand] = err_msg
                if _CURRENT == cand:
                    _CURRENT = None
                # 在同一锁块内同时清 _CURRENT 与设 _FINISHED_AT，
                # 不留「_CURRENT 已清但 _FINISHED_AT 未设」的对外窗口
                if not _QUEUE and _CURRENT is None:
                    _FINISHED_AT = time.time()
            _COND.notify_all()


# ---------------------------------------------------------
# 状态查询
# ---------------------------------------------------------

def is_running() -> bool:
    with _LOCK:
        return bool(_QUEUE) or (_CURRENT is not None)


def snapshot() -> dict:
    """线程安全的状态快照，供 webUI Timer 轮询渲染。"""
    with _LOCK:
        running = bool(_QUEUE) or (_CURRENT is not None)
        recently_done = (
            not running
            and _FINISHED_AT is not None
            and (time.time() - _FINISHED_AT) < _FINISHED_HOLD_SECONDS
        )
        repeated = {symbol for symbol, count in Counter(key[0] for key in _ALL).items() if count > 1}

        def label(key):
            if key is None:
                return None
            symbol, directory, request_id = key
            if request_id:
                return f"{symbol} ({request_id[:8]})"
            if symbol in repeated:
                return f"{symbol} ({kline_market_type(directory)})"
            return symbol

        return {
            "running": running,
            "recently_done": recently_done,
            "total": _TOTAL,
            "done": _DONE,
            "current": label(_CURRENT),
            "current_mode": _MODE.get(_CURRENT) if _CURRENT else None,
            "symbols": [(label(key), _MODE.get(key, "update")) for key in _ALL],
            "errors": [label(key) for key in _ERRORS],
            "error_messages": {label(key): error for key, error in _ERROR_MSG.items()},
        }


def reset() -> None:
    """清空全部状态（主要用于测试隔离）。

    不停止/join 持久 worker（它在 Condition 上 wait）：清状态 + 自增 _GEN
    作废任何 in-flight 下载的计数，再 notify 让 worker 重新评估（队列已空则
    继续 wait）。下一次 enqueue 复用同一 worker，单 worker 不变式不破。
    """
    global _CURRENT
    with _COND:
        _reset_locked()
        _CURRENT = None
        _COND.notify_all()
