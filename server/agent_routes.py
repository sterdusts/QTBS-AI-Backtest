"""Stable local entry points for agents and external engines."""
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from module.Strategy.strategy_loader import validate_strategy_code
from server.catalog_backtest import pin_inputs
from server.data_catalog import request_range
from server.jobs import JobError, _validate_cfg


class DataInput(BaseModel):
    dataset_id: str = Field(min_length=1)
    sha256: str | None = None
    revision: str | None = None


class BoundWindow(BaseModel):
    start: str | int
    end: str | int
    inputs: list[DataInput] = Field(min_length=1)
    funding: Literal["none"] | None = None


class BacktestRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1)
    description: str = ""
    cfg: dict = Field(default_factory=dict)
    thread_id: str | None = None
    parent: str | None = None
    data: BoundWindow | None = None


class PublishRequest(BaseModel):
    path: str = Field(min_length=1)


def _utc_day(stamp):
    return datetime.fromtimestamp(stamp / 1000, timezone.utc).date().isoformat()


def agent_router(catalog, library, jobs):
    router = APIRouter(prefix="/api/agent")

    @router.get("")
    def discovery():
        return {
            "version": "qtbs-agent-v1",
            "schema": "/api/openapi.json",
            "write_header": {"X-QTBS": "1"},
            "data": {"catalog": "/api/data/catalog", "resolve": "/api/data/resolve",
                     "acquire": "/api/data/acquire", "register": "/api/data/datasets"},
            "backtests": {"submit": "/api/agent/backtests", "status": "/api/jobs/{id}"},
            "reports": {"publish": "/api/agent/reports", "format": "qtbs-report-v1"},
            "bound_engine": {"kind": "kline", "markets": ["spot", "perpetual"], "perpetual_funding": "none"},
        }

    @router.post("/backtests", status_code=202)
    def submit(body: BacktestRequest):
        cfg = dict(body.cfg)
        try:
            validate_strategy_code(body.code)
            binding = None
            if body.data:
                start, end = request_range(body.data.start, body.data.end)
                pins = pin_inputs(catalog, [item.model_dump() for item in body.data.inputs])
                cfg.update(start=_utc_day(start), end=_utc_day(end - 1))
                binding = {"start_ms": start, "end_ms": end, "pins": pins, "funding": body.data.funding}
            _validate_cfg(cfg)
            if body.thread_id:
                strategy = next((item for item in library.strategies() if item["id"] == body.thread_id), None)
                if not strategy:
                    raise ValueError("找不到已登记的策略编号。")
                library.destination(strategy["id"])
            else:
                strategy = library.create_strategy(body.title, body.parent)
            job = jobs.submit("rerun", {
                "code": body.code, "description": body.description, "cfg": cfg,
                "thread_id": strategy["id"], "thread_title": strategy["title"],
                "data_binding": binding, "turn_text": "@@pasted",
            })
        except JobError as error:
            raise HTTPException(400, error.text()) from error
        except (OSError, ValueError, SyntaxError) as error:
            raise HTTPException(400, str(error)) from error
        return {**job.to_dict(), "thread_id": strategy["id"], "folder": strategy["folder"]}

    @router.post("/reports", status_code=201)
    def publish(body: PublishRequest):
        try:
            source = library.add_source("file", body.path)
            entry = library.report(source["id"], "file")
        except (OSError, ValueError) as error:
            raise HTTPException(400, str(error)) from error
        source_id = quote(source["id"], safe="")
        return {
            "status": "registered", "title": entry.title, "source_id": source["id"], "report_id": "file",
            "report_url": f"/#/studio?source={source_id}&report=file",
            "report_api_url": f"/api/library/sources/{source_id}/reports/file",
        }

    return router
