"""问询助手的本地接口：会话、材料、提问、实验草稿转回测。写操作沿用 X-QTBS 头。"""

from fastapi import APIRouter, Body, HTTPException, Request

from module.modules.app_settings import model_for
from server.i18n import msg
from server.inquiry import InquiryError, InquiryService
from server.jobs import JobError

_ERRORS = {"bad_ref": 400, "material_unavailable": 404, "draft_not_runnable": 400}


def _lang(request, body=None):
    return (body or {}).get("language") or request.headers.get("x-qtbs-lang") or "zh"


def inquiry_router(service: InquiryService):
    router = APIRouter(prefix="/api/inquiries")

    def call(request, fn, *args, body=None, **kwargs):
        lang = _lang(request, body)
        try:
            return fn(*args, **kwargs)
        except InquiryError as e:
            raise HTTPException(_ERRORS.get(e.key, 400), msg(e.key, lang, **e.params)) from None
        except KeyError:
            raise HTTPException(404, msg("inquiry_not_found", lang)) from None
        except JobError as e:
            raise HTTPException(400, e.text(lang)) from None

    @router.get("")
    def list_sessions(request: Request, ref: str | None = None):
        return {"sessions": call(request, service.store.list, ref_key=ref or None), "model": model_for("inquiry")}

    @router.post("")
    def create(request: Request, body: dict = Body(default={})):
        refs = body.get("refs") if isinstance(body.get("refs"), list) else []
        return call(request, service.create, refs[:12], scope=str(body.get("scope") or "attached"), body=body)

    @router.get("/materials")
    def materials(request: Request, q: str = ""):
        docs = call(request, service.reader.search, q[:200], limit=40)
        keys = ("title", "source_title", "report_type", "symbol", "timeframe", "start", "end",
                "total_return_pct", "max_drawdown_pct", "timestamp")
        return {"materials": [{"ref": d["ref"], **{k: d.get(k) for k in keys}} for d in docs]}

    @router.get("/{session_id}")
    def get(request: Request, session_id: str):
        return call(request, service.view, session_id)

    @router.patch("/{session_id}")
    def update(request: Request, session_id: str, body: dict = Body(...)):
        call(request, service.store.update, session_id, title=body.get("title"), scope=body.get("scope"))
        return call(request, service.view, session_id)

    @router.delete("/{session_id}")
    def delete(request: Request, session_id: str):
        call(request, service.store.delete, session_id)
        return {"deleted": True}

    @router.post("/{session_id}/refs")
    def add_ref(request: Request, session_id: str, body: dict = Body(...)):
        return call(request, service.add_ref, session_id, body.get("ref"), body=body)

    @router.delete("/{session_id}/refs/{key:path}")
    def remove_ref(request: Request, session_id: str, key: str):
        call(request, service.store.remove_ref, session_id, key)
        return call(request, service.view, session_id)

    @router.post("/{session_id}/messages")
    def ask(request: Request, session_id: str, body: dict = Body(...)):
        lang = _lang(request, body)
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, msg("empty_message", lang))
        if len(text) > 4000:
            raise HTTPException(400, msg("message_too_long", lang))
        try:
            focus = body.get("focus") if isinstance(body.get("focus"), str) else None
            trade = body.get("trade") if isinstance(body.get("trade"), dict) else None
            return call(request, service.ask, session_id, text, str(lang), focus=focus, trade=trade,
                        deep=body.get("deep") is True, body=body)
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(422, msg("ai_bad_output", lang, e=e)) from None
        except RuntimeError:   # 缺 API Key 等配置问题
            raise HTTPException(503, msg("ai_not_configured", lang)) from None
        except Exception as e:
            raise HTTPException(502, msg("ai_failed", lang, e=e)) from None

    @router.post("/{session_id}/messages/{message_id}/run")
    def run_draft(request: Request, session_id: str, message_id: str, body: dict = Body(default={})):
        return call(request, service.run_draft, session_id, message_id, str(_lang(request, body)), body=body)

    return router
