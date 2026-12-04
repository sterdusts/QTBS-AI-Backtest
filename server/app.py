"""FastAPI 应用：/api/* 接口 + 托管 frontend/ 静态页面。"""

import os
from pathlib import Path
import threading
from contextlib import asynccontextmanager

import pandas as pd

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from module.AI import api_config
from module.AI.api_config import ENV_PATH
from module.modules import app_settings
from module.AI.deepseek_strategy_interpreter import interpret_strategy_with_deepseek
from module.modules import fetch_queue
from module.modules.data_panel import DEFAULT_DATA_DIR, list_local_symbols

from server import market, records, run_audit
from server.i18n import msg
from server.jobs import JobError, JobManager
from server.agent_routes import agent_router
from server.data_catalog import DataCatalog
from server.data_routes import data_router
from server.inquiry import InquiryService
from server.inquiry_routes import inquiry_router
from server.inquiry_store import InquiryStore
from server.library_routes import library_router
from server.strategy_library import StrategyLibrary

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(ROOT, "frontend")

# 只接受本机访问：Host 头白名单挡 DNS 重绑定；写操作要求自定义头，
# 跨站页面发不出带自定义头的请求（预检过不了），本机服务不会被别的网页驱动去跑代码。
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
_WRITE_HEADER = "x-qtbs"


def _host_of(header: str) -> str:
    """Host 头去掉端口：127.0.0.1:7861 → 127.0.0.1；[::1]:7861 → [::1]。"""
    if header.startswith("["):
        return header.split("]")[0] + "]"
    return header.split(":")[0]


def _lang(request) -> str:
    return request.headers.get("x-qtbs-lang") or "zh"


def _enqueue_update(force_integrity=False, include_futures=False):
    local = list_local_symbols(DEFAULT_DATA_DIR)
    targets = local if local else fetch_queue.DEFAULT_INITIAL_SYMBOLS
    fetch_queue.enqueue(targets, DEFAULT_DATA_DIR, force_integrity=force_integrity)
    if include_futures:
        futures = list_local_symbols(market.FUTURES_DATA_DIR)
        if futures:
            fetch_queue.enqueue(futures, market.FUTURES_DATA_DIR, force_integrity=force_integrity)


def _api_key_configured() -> bool:
    if os.getenv("DEEPSEEK_API_KEY"):
        return True
    try:
        with open(ENV_PATH, encoding="utf-8") as fh:
            return any(line.strip().startswith("DEEPSEEK_API_KEY=") and line.split("=", 1)[1].strip()
                       for line in fh)
    except OSError:
        return False


def create_app(*, start_background: bool = False, extra_hosts: tuple = (), library_path=None, data_root=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        if start_background:
            # 与旧界面 on_app_start 一致：启动时扫描本地标的后台增量更新（首次使用拉默认币种）
            if not fetch_queue.is_running():
                _enqueue_update()
            threading.Thread(target=records.compute_missing_benchmarks, daemon=True, name="qtbs-bh").start()
        yield

    app = FastAPI(title="QTBS", docs_url=None, redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan)
    library = StrategyLibrary(library_path or Path(records.runs_dir()).parent / "strategy_library.json")
    catalog = DataCatalog(data_root or os.getenv("QTBS_DATA_ROOT") or Path(records.runs_dir()).parent / "data_library")
    jobs = JobManager(destination=library.destination, catalog=catalog)
    inquiries = InquiryService(InquiryStore(library.index_file.parent / "inquiry.sqlite3"), library, jobs)
    allowed = _ALLOWED_HOSTS | set(extra_hosts)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = _host_of(request.headers.get("host") or "")
        lang = request.headers.get("x-qtbs-lang")
        if host not in allowed:
            return JSONResponse({"detail": msg("forbidden_host", lang)}, status_code=403)
        if request.method not in ("GET", "HEAD") and request.headers.get(_WRITE_HEADER) != "1":
            return JSONResponse({"detail": msg("missing_header", lang)}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:
            # 前端是不打包的原生 ES 模块：不带缓存头时浏览器会按经验规则直接用旧文件，
            # 升级后页面拿到新旧混搭的模块。no-cache = 每次带 ETag 重新验证（没变就 304）。
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ------------------------------------------------------------ 配置
    @app.get("/api/config")
    def config():
        settings = app_settings.load_settings()   # 设置页改过的模型名 / 默认运行配置（存在本机 Past_data/settings.json）
        return {
            "api_key_configured": _api_key_configured(),
            "auto_update_on_start": start_background,
            "models": settings["models"],
            "model_suggestions": app_settings.MODEL_SUGGESTIONS,
            "defaults": settings["defaults"],
            "timeframes": app_settings.TIMEFRAMES,
            "symbols": list_local_symbols(DEFAULT_DATA_DIR),
        }

    @app.put("/api/config")
    def update_config(body: dict = Body(...)):
        """设置页保存：models / defaults 校验后写入本机设置文件；api_key 只写进 .env，不回传。"""
        try:
            # 先把各项都校验一遍，任何一项不对就什么都不写（不会出现 Key 改了、模型没改上的半截状态）
            app_settings.clean_models(body.get("models") or {})
            app_settings.clean_defaults(body.get("defaults") or {})
            if body.get("api_key"):
                api_config.set_api_key(body["api_key"])
            app_settings.save_settings(models=body.get("models"), defaults=body.get("defaults"))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return config()

    # ------------------------------------------------------------ 留档 / 会话
    @app.get("/api/runs")
    def list_runs():
        return {"runs": records.list_summaries(library.folders())}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, request: Request):
        try:
            return records.detail(run_id, library.folders())
        except KeyError:
            raise HTTPException(404, msg("run_not_found", _lang(request)))

    @app.post("/api/runs/{run_id}/audit")
    def audit_run(run_id: str, request: Request):
        """给旧记录补做二次审核：本机行情上重跑同一窗口再核一遍，结果写回记录。"""
        try:
            audit = run_audit.audit_record(run_id, library.folders(), catalog=catalog)
        except KeyError:
            raise HTTPException(404, msg("run_not_found", _lang(request))) from None
        return {"audit": audit}

    @app.get("/api/runs/{run_id}/files/{key}")
    def get_run_file(run_id: str, key: str, request: Request):
        try:
            source = Path(records.path_of(run_id, library.folders())).resolve()
            path = records.record_files(source, records.load(run_id, library.folders()))[key]
        except (KeyError, OSError, ValueError):
            raise HTTPException(404, msg("run_not_found", _lang(request))) from None
        return FileResponse(path, filename=path.name)

    @app.get("/api/threads")
    def list_threads():
        strategies = library.strategies()
        groups = {thread["id"]: thread for thread in records.list_threads(s["folder"] for s in strategies)}
        for strategy in strategies:
            thread = groups.setdefault(strategy["id"], {"runs": [], "last_ts": ""})
            thread.update(strategy)
        return {"threads": list(groups.values())}

    @app.get("/api/threads/{thread_id}")
    def get_thread(thread_id: str, request: Request):
        strategies = library.strategies()
        strategy = next((s for s in strategies if s["id"] == thread_id), None)
        try:
            result = records.thread_detail(thread_id, tuple(s["folder"] for s in strategies))
        except KeyError:
            if not strategy:
                raise HTTPException(404, msg("thread_not_found", _lang(request))) from None
            result = {"id": thread_id, "runs": []}
        return {**result, **(strategy or {})}

    # ------------------------------------------------------------ AI 理解
    @app.post("/api/interpret")
    def interpret(request: Request, body: dict = Body(...)):
        lang = body.get("language") or _lang(request)
        message = str(body.get("message") or "").strip()
        if not message:
            raise HTTPException(400, msg("empty_message", lang))
        if len(message) > 8000:
            raise HTTPException(400, msg("message_too_long", lang))
        try:
            return interpret_strategy_with_deepseek(
                message,
                language=str(lang),
                current_description=str(body.get("current_description") or ""),
                run_config=body.get("run_config") if isinstance(body.get("run_config"), dict) else {},
                symbols_locked=bool(body.get("symbols_locked")),
                run_context=str(body.get("run_context") or "")[:4000],
            )
        except ValueError as e:
            raise HTTPException(422, msg("ai_bad_output", lang, e=e))
        except RuntimeError:   # 缺 API Key 等配置问题
            raise HTTPException(503, msg("ai_not_configured", lang))
        except Exception as e:
            raise HTTPException(502, msg("ai_failed", lang, e=e))

    # ------------------------------------------------------------ 任务
    @app.post("/api/jobs")
    def submit_job(request: Request, body: dict = Body(...)):
        lang = body.get("language") or _lang(request)
        kind = body.get("kind")
        if kind not in ("full", "rerun"):
            raise HTTPException(400, msg("bad_kind", lang))
        payload = {k: body.get(k) for k in ("thread_id", "thread_title", "turn_text", "description",
                                            "rules", "cfg", "code", "review")}
        if isinstance(body.get("lineage"), dict):   # 派生关系（问询草稿、按新口径重跑的修正版）
            payload["lineage"] = body["lineage"]
            if body["lineage"].get("reason") == "trigger_timing_v2.3":
                try:
                    parent_id = body["lineage"]["parent"]["ref"]["run_id"]
                    if kind != "rerun" or not isinstance(parent_id, str):
                        raise ValueError()
                    parent = records.load(parent_id, library.folders())
                    params = parent["params"]
                    lo = pd.to_datetime(params["actual_start"], utc=True)
                    hi = pd.to_datetime(params.get("input_end") or params["actual_end"], utc=True)
                    count = params.get("input_kline_count", params.get("kline_count"))
                    if (pd.isna(lo) or pd.isna(hi) or hi < lo or not isinstance(count, int) or count < 100
                            or params.get("data_binding_version") or payload["code"] != parent["strategy_code"]):
                        raise ValueError()
                    payload["replay_window"] = {"start": lo, "end": hi, "count": count,
                        "futures": (parent.get("metrics") or {}).get("price_market") == "perpetual"}
                    payload["cfg"] = {**params, "start": lo.date().isoformat(), "end": hi.date().isoformat(),
                                      "symbol": (params.get("route_symbols") or [params.get("symbol")])[0]}
                except (AttributeError, KeyError, OSError, TypeError, ValueError):
                    raise HTTPException(422, msg("replay_window_missing", lang)) from None
        payload["language"] = lang
        try:
            job = jobs.submit(kind, payload)
        except JobError as e:
            raise HTTPException(400, e.text(lang))
        return job.to_dict()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, request: Request):
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, msg("job_not_found", _lang(request)))
        return job.to_dict()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        return {"cancelled": jobs.cancel(job_id)}

    @app.get("/api/jobs")
    def active_jobs():
        return {"jobs": jobs.active()}

    @app.post("/api/runs/{run_id}/robustness/stop")
    def stop_robustness(run_id: str):
        return {"stopped": jobs.stop_robustness(run_id)}

    # ------------------------------------------------------------ 数据
    @app.get("/api/data/status")
    def data_status():
        return {"queue": fetch_queue.snapshot(), "datasets": market.datasets()}

    @app.post("/api/data/update")
    def data_update():
        if not fetch_queue.is_running():
            _enqueue_update(include_futures=True)
        return {"queue": fetch_queue.snapshot()}

    @app.post("/api/data/integrity")
    def data_integrity():
        if not fetch_queue.is_running():
            _enqueue_update(force_integrity=True, include_futures=True)
        return {"queue": fetch_queue.snapshot()}

    @app.get("/api/kline")
    def kline(request: Request, symbol: str, timeframe: str, start: str | None = None, end: str | None = None,
              market_type: str = "spot"):
        try:
            return market.klines(symbol, timeframe, start, end, "futures" if market_type == "futures" else "spot")
        except FileNotFoundError:
            raise HTTPException(404, msg("no_local_data", _lang(request), symbol=symbol))
        except ValueError as e:
            raise HTTPException(400, str(e))

    app.include_router(library_router(library))
    app.include_router(data_router(catalog))
    app.include_router(agent_router(catalog, library, jobs))
    app.include_router(inquiry_router(inquiries))

    # ------------------------------------------------------------ 静态页面（必须最后挂：兜住其余路径）
    if os.path.isdir(FRONTEND_DIR):
        app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

    app.state.jobs = jobs
    return app
