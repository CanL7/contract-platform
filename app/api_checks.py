"""核查清单接口骨架（PR-0 冻结路由与查询契约，PR-3 填充执行与导出逻辑）。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from . import packs, store
from .errors import PlatformError

router = APIRouter(tags=["checks"])


@router.get("/api/documents/{document_id}/checks")
async def list_document_checks(document_id: str):
    if not store.get_document(document_id):
        raise PlatformError(404, "document_not_found", "文档不存在")
    return {"runs": store.list_check_runs(document_id)}


@router.get("/api/checks/{run_id}")
async def check_run_detail(run_id: str):
    run = store.get_check_run(run_id)
    if not run:
        raise PlatformError(404, "check_run_not_found", "核查记录不存在")
    return {"run": run, "results": store.list_check_results(run_id)}


@router.post("/api/documents/{document_id}/checks")
async def trigger_document_check(document_id: str, request: Request):
    document = store.get_document(document_id)
    if not document:
        raise PlatformError(404, "document_not_found", "文档不存在")
    raw = await request.body()
    pack_id = document.get("packId") or packs.DEFAULT_PACK_ID
    if raw:
        try:
            body = await request.json()
        except Exception:
            raise PlatformError(400, "invalid_json", "请求体必须是 UTF-8 编码的 JSON")
        if not isinstance(body, dict):
            raise PlatformError(400, "invalid_json", "请求体必须是 JSON 对象")
        if body.get("packId"):
            pack_id = str(body["packId"]).strip()
    packs.get_pack(pack_id)
    raise PlatformError(501, "check_engine_not_ready", "核查清单执行引擎尚未接入（由 PR-3 实现）")
