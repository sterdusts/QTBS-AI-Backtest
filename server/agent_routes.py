"""Stable local entry points for agents and external engines."""
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from module.Strategy.strategy_loader import validate_strategy_code
from server.catalog_backtest import pin_inputs
from server.data_catalog import request_range
from server.jobs import JobError, _validate_cfg
from server.record_import import attachments, file_fingerprints, report_detail, single_file_reports
from server.portfolio_report import VERSION as PORTFOLIO_VERSION


class DataInput(BaseModel):
    dataset_id: str = Field(min_length=1)
    sha256: str | None = None
    revision: str | None = None


class BoundWindow(BaseModel):
    start: str | int
    end: str | int
    inputs: list[DataInput] = Field(min_length=1)
    funding: Literal["none"] | None = None


class StrategyFactor(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1200)
    weight: float | None = Field(default=None, allow_inf_nan=False)


class BacktestRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1)
    description: str = ""
    cfg: dict = Field(default_factory=dict)
    thread_id: str | None = None
    parent: str | None = None
    data: BoundWindow | None = None
    data_policy: Literal["local_only", "auto"] = "local_only"
    factors: list[StrategyFactor] = Field(default_factory=list, max_length=100)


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
            "data": {"catalog": "/api/data/catalog", "resolve": "/api/data/resolve", "plan": "/api/data/plan",
                     "acquire": "/api/data/acquire", "acquisition_status": "/api/data/acquisitions/{id}",
                     "register": "/api/data/datasets", "claims": "/api/data/claims",
                     "claim": "/api/data/claims/{id}"},
            "backtests": {"submit": "/api/agent/backtests", "status": "/api/jobs/{id}",
                          "default_data_policy": "local_only"},
            "reports": {"publish": "/api/agent/reports", "format": "qtbs-report-v1",
                        "portfolio_format": PORTFOLIO_VERSION,
                        "accepts": ["qtbs-report-v1", "run_v1", "run_v2", "run_v3", "research-json"]},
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
                "local_only": body.data_policy == "local_only",
                "factors": [factor.model_dump(exclude_none=True) for factor in body.factors],
            })
        except JobError as error:
            raise HTTPException(400, error.text()) from error
        except (OSError, ValueError, SyntaxError) as error:
            raise HTTPException(400, str(error)) from error
        return {**job.to_dict(), "thread_id": strategy["id"], "folder": strategy["folder"]}

    @router.post("/reports", status_code=201)
    def publish(body: PublishRequest):
        try:
            entries = single_file_reports(Path(body.path).expanduser().resolve())
            def fingerprints(entry):
                return file_fingerprints(attachments(entry), research=entry.format_hint == "research-json")

            proofs = {key: fingerprints(entry) for key, entry in entries.items()}
            validation = {key: report_detail(entry, key, strict=True, catalog=catalog).get("external_validation")
                          for key, entry in entries.items()}
            if any(proofs[key] != fingerprints(entry) for key, entry in entries.items()):
                raise ValueError("文件在核验期间发生改变，请重新提交。")
            primary = "full" if "full" in entries else next(iter(entries))
            checks = (validation[primary] or {}).get("checks", [])
            if any(entry.format_hint for entry in entries.values()):
                publication = {"reports": {
                    key: {"title": entry.title, "kind": entry.kind, "phase": entry.phase,
                          "format_hint": entry.format_hint, "fingerprints": proofs[key],
                          "checks": (validation[key] or {}).get("checks", [])}
                    for key, entry in entries.items()
                }}
            else:
                publication = proofs[primary]
            source = library.add_source("file", body.path, publication=publication, publication_checks=checks)
        except (OSError, ValueError) as error:
            raise HTTPException(400, str(error)) from error
        source_id = quote(source["id"], safe="")
        reports = {
            key: {"title": entry.title, "kind": entry.kind, "report_id": key,
                  "validation": {**validation[key], "published": True} if validation[key] else None,
                  "report_url": f"/#/studio?source={source_id}&report={key}",
                  "report_api_url": f"/api/library/sources/{source_id}/reports/{key}"}
            for key, entry in entries.items()
        }
        return {"status": "registered", "source_id": source["id"], **reports[primary], "reports": list(reports.values())}

    return router
