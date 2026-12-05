"""Shared entry points for the data page and local agents."""
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from server.data_acquisition import DataAcquisition
from server.data_catalog import DatasetKey, intersect, merge_ranges, native_target, request_range


class BatchDataRequest(BaseModel):
    requests: list[dict] = Field(min_length=1, max_length=120)
    acquire_missing: bool = False


class ClaimRequest(BaseModel):
    window: dict
    owner: str = Field(default="external-agent", min_length=1, max_length=120)
    ttl_seconds: int = Field(default=900, ge=1, le=86400)


class ClaimRenewal(BaseModel):
    ttl_seconds: int = Field(default=900, ge=1, le=86400)


def _call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except KeyError:
        raise HTTPException(404, "数据记录或任务不可用。") from None
    except (ImportError, OSError, ValueError) as error:
        raise HTTPException(400, str(error)) from error


def data_router(catalog):
    router = APIRouter(prefix="/api/data")
    acquisition = DataAcquisition(catalog)

    def version_params(item):
        return {key: item[key] for key in ("sha256", "revision") if item.get(key)}

    def with_link(item):
        query = urlencode(version_params(item))
        path = f"/api/data/datasets/{item['id']}/file"
        return {**item, "file_url": path + ("?" + query if query else "")}

    def ready_dataset(dataset_id, sha256, revision):
        item = _call(catalog.dataset, dataset_id)
        if item["state"] != "ready":
            raise HTTPException(409, "数据文件已移动或改变，请重新登记。")
        for key, expected in (("sha256", sha256), ("revision", revision)):
            if expected is not None and item.get(key) != expected:
                raise HTTPException(409, "数据版本已经改变，请重新查覆盖。")
        return item

    def parsed(body):
        key = _call(DatasetKey.from_obj, body)
        start, end = _call(request_range, body.get("start"), body.get("end"))
        return key, start, end

    def links(resolution, *, downloads=False):
        dataset_key = DatasetKey.from_obj(resolution["key"])
        datasets = {item["id"]: with_link(item) for item in resolution["datasets"]}
        claims = catalog.active_claims(dataset_key, resolution["missing"])
        if dataset_key.interval != "1m" and native_target(dataset_key):
            claims.extend(catalog.active_claims(replace(dataset_key, interval="1m"), resolution["missing"]))
        inputs = []
        parts = []
        for part in resolution["parts"]:
            identifier = part["dataset_id"]
            item = datasets[identifier]
            version = version_params(item)
            inputs.append({"dataset_id": identifier, **version})
            segment = dict(part)
            if downloads:
                segment["reads"] = [{"start_ms": start, "end_ms": end,
                    "series_url": f"/api/data/datasets/{identifier}/series?" + urlencode(
                        {"start": start, "end": end, **version})}
                    for start, end in part["ranges"]]
            parts.append(segment)
        return {**resolution, "datasets": list(datasets.values()), "parts": parts, "inputs": inputs,
                "waiting_on_claims": claims}

    @router.get("/catalog")
    def catalog_items():
        return {"root": str(catalog.root), "datasets": [with_link(item) for item in _call(catalog.datasets)]}

    @router.post("/datasets")
    def register(body: dict = Body(...)):
        return with_link(_call(catalog.register, body))

    @router.get("/datasets/{dataset_id}/file")
    def open_file(dataset_id: str, sha256: str | None = None, revision: str | None = None):
        item = ready_dataset(dataset_id, sha256, revision)
        return FileResponse(Path(item["path"]), filename=item["name"])

    @router.get("/datasets/{dataset_id}/series")
    def series(dataset_id: str, start: str, end: str, sha256: str | None = None, revision: str | None = None):
        window = _call(request_range, start, end)
        item = ready_dataset(dataset_id, sha256, revision)
        return Response(_call(catalog.normalized_frame, item, *window).to_csv(index=False), media_type="text/csv")

    @router.post("/import-research")
    def import_research(body: dict = Body(...)):
        result = _call(catalog.import_research, body.get("path"))
        result["datasets"] = [with_link(item) for item in result["datasets"]]
        return result

    @router.post("/resolve")
    def resolve(body: dict = Body(...)):
        return links(_call(catalog.resolve, *parsed(body)))

    @router.post("/plan")
    def plan(body: BatchDataRequest):
        queries = list(map(parsed, body.requests))
        resolutions = _call(catalog.resolve_many, queries, prefer_immutable=True)
        entries, job_ids = [], {}
        for query, resolution in zip(queries, resolutions):
            entry = {"resolution": links(resolution, downloads=True)}
            if body.acquire_missing and resolution["status"] != "complete":
                job = _call(acquisition.request, *query)
                entry["acquisition"] = {**job, "resolution": links(job["resolution"], downloads=True)}
                if job.get("job"):
                    job_ids[job["job"]["id"]] = None
            entries.append(entry)
        return {"requests": entries, "job_ids": list(job_ids),
                "status": "complete" if all(r["status"] == "complete" for r in resolutions) else "incomplete"}

    @router.post("/claims")
    def claim(body: ClaimRequest):
        key, start, end = parsed(body.window)
        coverage = _call(catalog.resolve, key, start, end, prefer_immutable=True)
        if not coverage["missing"]:
            return {"status": "reused", "claim": None, "waiting_on_claims": [], "resolution": links(coverage, downloads=True)}
        grant, busy = _call(catalog.reserve_download, key, coverage["missing"], body.owner.strip() or "external-agent",
                            body.ttl_seconds)
        if grant is not None:
            try:
                coverage = _call(catalog.resolve, key, start, end, prefer_immutable=True)
            except (HTTPException, OSError):
                catalog.release_download(grant["id"])
                raise
            grant["ranges"] = merge_ranges(intersect(grant["ranges"], coverage["missing"]))
            if not grant["ranges"]:
                catalog.release_download(grant["id"])
                grant = None
        state = "reused" if not coverage["missing"] else "claimed" if grant else "waiting"
        return {"status": state, "claim": grant, "waiting_on_claims": busy, "resolution": links(coverage, downloads=True)}

    @router.put("/claims/{claim_id}")
    def renew_claim(claim_id: str, body: ClaimRenewal):
        return _call(catalog.renew_download, claim_id, body.ttl_seconds)

    @router.delete("/claims/{claim_id}")
    def release_claim(claim_id: str):
        return {"released": catalog.release_download(claim_id)}

    @router.post("/acquire")
    def acquire(body: dict = Body(...)):
        out = _call(acquisition.request, *parsed(body), body.get("retry_empty") is True)
        out["resolution"] = links(out["resolution"])
        return out

    @router.get("/acquisitions/{job_id}")
    def get_acquisition(job_id: str):
        job = _call(acquisition.get, job_id)
        job["result"] = [links(item) for item in job["result"]]
        return job

    return router
