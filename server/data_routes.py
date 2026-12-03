"""Shared entry points for the data page and local agents."""
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse, Response

from server.data_acquisition import DataAcquisition
from server.data_catalog import DatasetKey, request_range


def _call(operation, *args):
    try:
        return operation(*args)
    except KeyError:
        raise HTTPException(404, "数据记录或任务不可用。") from None
    except (ImportError, OSError, ValueError) as error:
        raise HTTPException(400, str(error)) from error


def data_router(catalog):
    router = APIRouter(prefix="/api/data")
    acquisition = DataAcquisition(catalog)

    def with_link(item):
        return {**item, "file_url": f"/api/data/datasets/{item['id']}/file"}

    def parsed(body):
        key = _call(DatasetKey.from_obj, body)
        start, end = _call(request_range, body.get("start"), body.get("end"))
        return key, start, end

    def links(resolution):
        resolution["datasets"] = [with_link(item) for item in resolution["datasets"]]
        return resolution

    @router.get("/catalog")
    def catalog_items():
        return {"root": str(catalog.root), "datasets": [with_link(item) for item in _call(catalog.datasets)]}

    @router.post("/datasets")
    def register(body: dict = Body(...)):
        return with_link(_call(catalog.register, body))

    @router.get("/datasets/{dataset_id}/file")
    def open_file(dataset_id: str):
        item = _call(catalog.dataset, dataset_id)
        if item["state"] != "ready":
            raise HTTPException(409, "数据文件已移动或改变，请重新登记。")
        return FileResponse(Path(item["path"]), filename=item["name"])

    @router.get("/datasets/{dataset_id}/series")
    def series(dataset_id: str, start: str, end: str):
        window = _call(request_range, start, end)
        return Response(_call(catalog.normalized_csv, dataset_id, *window), media_type="text/csv")

    @router.post("/import-research")
    def import_research(body: dict = Body(...)):
        result = _call(catalog.import_research, body.get("path"))
        result["datasets"] = [with_link(item) for item in result["datasets"]]
        return result

    @router.post("/resolve")
    def resolve(body: dict = Body(...)):
        return links(_call(catalog.resolve, *parsed(body)))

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
