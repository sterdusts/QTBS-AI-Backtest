"""Local API for registering folders, opening reports and choosing save paths."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from server.record_import import attachments, report_detail
from server.strategy_library import browse_paths


class SourceRequest(BaseModel):
    kind: Literal["folder", "file"]
    path: str


class PathRequest(BaseModel):
    path: str


class StrategyRequest(BaseModel):
    title: str
    parent: str | None = None


def _call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except KeyError:
        raise HTTPException(404, "该来源或报告已不可用。") from None
    except (OSError, RuntimeError, ValueError) as error:
        raise HTTPException(400, str(error)) from error


def library_router(library):
    router = APIRouter(prefix="/api/library")

    @router.get("/browse")
    def browse(path: str | None = None, kind: Literal["folder", "file", "data"] = "folder"):
        return _call(browse_paths, path, files=kind != "folder", any_file=kind == "data")

    @router.get("/sources")
    def sources():
        return {"sources": _call(library.sources), "default_destination": str(library.default_destination)}

    @router.post("/sources")
    def add_source(body: SourceRequest):
        return _call(library.add_source, body.kind, body.path)

    @router.put("/sources/{source_id}")
    def relink(source_id: str, body: PathRequest):
        return _call(library.relink, source_id, body.path)

    @router.delete("/sources/{source_id}")
    def remove(source_id: str):
        _call(library.remove, source_id)
        return {"removed": True}

    @router.get("/reports")
    def report_index():
        return {"runs": _call(library.report_summaries)}

    @router.get("/sources/{source_id}")
    def source_reports(source_id: str):
        return _call(library.list_reports, source_id)

    @router.get("/sources/{source_id}/reports/{report_id}")
    def source_report(source_id: str, report_id: str):
        entry = _call(library.report, source_id, report_id)
        result = _call(report_detail, entry, report_id)
        result["source_title"] = _call(library.source, source_id)["title"]
        result["artifacts"] = [
            {**item, "url": f"/api/library/sources/{source_id}/reports/{report_id}/files/{item['key']}"}
            for item in result["artifacts"]
        ]
        return result

    @router.get("/sources/{source_id}/reports/{report_id}/files/{key}")
    def source_attachment(source_id: str, report_id: str, key: str):
        entry = _call(library.report, source_id, report_id)
        path = _call(attachments, entry).get(key)
        if path is None:
            raise HTTPException(404, "附带文件不可用。")
        return FileResponse(path, filename=path.name)

    @router.post("/strategies", status_code=201)
    def create_strategy(body: StrategyRequest):
        return _call(library.create_strategy, body.title, body.parent)

    return router
