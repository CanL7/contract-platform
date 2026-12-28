"""HTTP 接口与页面入口。"""

from __future__ import annotations

import collections
import io
import json
import re
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook

from . import api_checks
from . import api_packs
from . import knowledge_base
from . import packs
from . import queue
from . import review
from . import rule_history
from . import rules as rule_engine
from . import store
from . import templates
from .config import (BASE, CONFIG, EXPORT_DIR, UPLOAD_DIR, model_list,
                     provider_key, save_settings, settings,
                     ollama_installed_models, local_model_name)
from .errors import PlatformError
from .fields import FIELD_HINTS, FIELD_LABELS
from .parsers import parse_document


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.init_db()
    rule_engine.seed_defaults()
    queue.recover()
    queue.start()
    try:
        yield
    finally:
        queue.stop()


app = FastAPI(title="合同抽取平台", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(PlatformError)
async def platform_error_handler(_request: Request, exc: PlatformError):
    return JSONResponse(
        status_code=exc.status,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


async def read_json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise PlatformError(400, "invalid_json", "请求体必须是 UTF-8 编码的 JSON")
    if not isinstance(body, dict):
        raise PlatformError(400, "invalid_json", "请求体必须是 JSON 对象")
    return body


async def read_json_optional(request: Request) -> dict[str, Any]:
    """解析 JSON 请求体；body 为空或未提供时返回空字典（兼容不带 body 的旧调用方式）。"""
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = await request.json()
    except Exception:
        raise PlatformError(400, "invalid_json", "请求体必须是 UTF-8 编码的 JSON")
    if not isinstance(body, dict):
        raise PlatformError(400, "invalid_json", "请求体必须是 JSON 对象")
    return body


@app.get("/api/templates")
async def list_templates():
    return {"templates": store.list_templates()}


@app.post("/api/templates")
async def create_template(request: Request):
    body = await read_json(request)
    name = str(body.get("name") or "").strip()
    if not name:
        raise PlatformError(400, "invalid_template_name", "模板名称不能为空")
    fields = templates.normalize_fields(body.get("fields"))
    created = store.create_template(name, fields)
    return JSONResponse(status_code=201, content={"ok": True, "template": created})


@app.put("/api/templates/{template_id}")
async def update_template(template_id: str, request: Request):
    body = await read_json(request)
    current = store.get_template(template_id)
    if not current:
        raise PlatformError(404, "template_not_found", "字段模板不存在")
    name = str(body["name"] if "name" in body else current["name"]).strip()
    if not name:
        raise PlatformError(400, "invalid_template_name", "模板名称不能为空")
    raw_fields = body["fields"] if "fields" in body else current["fields"]
    fields = templates.normalize_fields(raw_fields)
    updated = store.update_template(template_id, name, fields)
    return {"ok": True, "template": updated}


@app.delete("/api/templates/{template_id}")
async def delete_template(template_id: str):
    current = store.get_template(template_id)
    if not current:
        raise PlatformError(404, "template_not_found", "字段模板不存在")
    if current["builtin"]:
        raise PlatformError(400, "builtin_template", "内置模板不能删除")
    store.delete_template(template_id)
    return {"ok": True}


def _kb_stats() -> dict[str, Any] | None:
    """本地知识库只读统计；目录缺失或索引异常时返回 None，绝不让健康检查失败。"""
    try:
        return knowledge_base.stats()
    except Exception:  # noqa: BLE001 - 知识库异常不得拖垮健康检查
        return None


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "name": CONFIG["name"],
        "models": model_list(),
        "defaultModel": CONFIG["defaultModel"],
        "fallbackModel": CONFIG.get("fallbackModel"),
        "defaultPack": packs.DEFAULT_PACK_ID,
        "packs": [packs.pack_summary(item) for item in packs.list_packs()],
        "fields": [{"key": key, "label": label, "hint": FIELD_HINTS[key]} for key, label in FIELD_LABELS.items()],
        "queueConcurrency": queue.concurrency(),
        "queuePollSeconds": CONFIG.get("queuePollSeconds", 1),
        # 只读统计，放线程池：首次调用要建 BM25 索引，不能卡住事件循环
        "kbStats": await run_in_threadpool(_kb_stats),
    }


@app.get("/api/models")
async def models():
    return {"models": model_list(), "defaultModel": CONFIG["defaultModel"]}


@app.get("/api/settings")
async def get_settings():
    providers = {}
    for name, provider in CONFIG["providers"].items():
        key, source = provider_key(provider)
        providers[name] = {
            "configured": bool(key) or not provider.get("requiresKey"),
            "source": source,
            "requiresKey": bool(provider.get("requiresKey")),
            "baseUrl": provider["baseUrl"],
        }
    return {
        "providers": providers,
        "models": model_list(),
        "defaultModel": CONFIG["defaultModel"],
        "fallbackModel": CONFIG.get("fallbackModel"),
        "hasSavedSettings": bool(settings()),
        "ollamaModels": ollama_installed_models(),
        "localModel": local_model_name(),
    }


@app.post("/api/settings/provider")
async def set_provider_key(request: Request):
    body = await read_json(request)
    name = str(body.get("provider") or "")
    provider = CONFIG["providers"].get(name)
    if not provider:
        raise PlatformError(404, "provider_not_found", f"未知渠道：{name}")
    key = str(body.get("apiKey") or "").strip()
    save_settings({"providers": {name: {"apiKey": key}}})
    return {"ok": True, "provider": name, "configured": bool(key)}


@app.post("/api/settings/local-model")
async def set_local_model(request: Request):
    body = await read_json(request)
    raw = body.get("model")
    if not isinstance(raw, str):
        raise PlatformError(400, "invalid_model", "模型名必须是字符串")
    name = raw.strip()
    if not name:
        raise PlatformError(400, "invalid_model", "本地模型名不能为空")
    if len(name) > 128 or "\x00" in name:
        raise PlatformError(400, "invalid_model", "模型名长度或内容非法")
    # 仅允许 Ollama 模型名的合法字符：字母、数字、冒号、点、下划线、连字符
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", name):
        raise PlatformError(400, "invalid_model", "模型名格式非法")
    save_settings({"localModel": name})
    return {"ok": True, "localModel": name}


@app.get("/api/documents")
async def list_documents():
    return {"documents": store.list_documents()}


@app.post("/api/documents")
async def upload_document(file: UploadFile = File(...)):
    data = await file.read()
    parsed = parse_document(file.filename or "contract", data)
    suffix = Path(file.filename or "").suffix.lower() or ".txt"
    target = UPLOAD_DIR / f"{uuid.uuid4().hex}{suffix}"
    target.write_bytes(data)
    document = store.create_document(
        file.filename or target.name, parsed.kind, len(parsed.pages), parsed.chars, str(target)
    )
    return {"ok": True, "document": document, "warnings": parsed.warnings}


@app.get("/api/documents/{document_id}")
async def document_detail(document_id: str):
    document = store.get_document(document_id)
    if not document:
        raise PlatformError(404, "document_not_found", "文档不存在")
    document.pop("storedPath", None)
    runs = store.list_extractions(document_id)
    total = len(runs)
    extractions = []
    for index, run in enumerate(runs):
        item = {key: value for key, value in run.items()}
        item["version"] = total - index  # V1 最早 ... V{total} 最新
        item["latest"] = index == 0
        extractions.append(item)
    return {"document": document, "extractions": extractions}


# 页文本缓存：每份文档解析后的 pages 较大（单文档可达 20MB 文本），按条目数做 LRU 上限，
# 避免长时间运行、大量文档上传后内存无界增长。键为 document_id，值为 (mtime_ns, pages)。
_TEXT_CACHE_MAX = 32
_TEXT_CACHE: collections.OrderedDict[str, tuple[int, list[Any]]] = collections.OrderedDict()
_TEXT_CACHE_LOCK = threading.Lock()


def _cached_pages(document_id: str, document: dict[str, Any]) -> list[Any]:
    """按 document_id 缓存解析后的页列表，文件 mtime 变化时失效。

    读字节 + 解析是同步 IO/CPU 重活，必须放在全局锁外执行，否则不同文档的首次解析
    会被串行化、互相阻塞。锁只保护缓存字典的短读改写；同一文档并发首次请求可能各自
    解析一次，代价远低于全局串行。文件在检查后被删除时统一转成 410。
    """
    path = Path(document["storedPath"])
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        raise PlatformError(410, "file_missing", "原始文件已被删除，请重新上传")

    with _TEXT_CACHE_LOCK:
        cached = _TEXT_CACHE.get(document_id)
        if cached and cached[0] == mtime:
            _TEXT_CACHE.move_to_end(document_id)
            return cached[1]

    try:
        data = path.read_bytes()
    except OSError:
        raise PlatformError(410, "file_missing", "原始文件已被删除，请重新上传")
    parsed = parse_document(document["filename"], data)

    with _TEXT_CACHE_LOCK:
        cached = _TEXT_CACHE.get(document_id)
        if cached and cached[0] == mtime:
            # 等待解析期间已有并发请求写入了同版本结果，直接复用。
            _TEXT_CACHE.move_to_end(document_id)
            return cached[1]
        _TEXT_CACHE[document_id] = (mtime, parsed.pages)
        _TEXT_CACHE.move_to_end(document_id)
        while len(_TEXT_CACHE) > _TEXT_CACHE_MAX:
            _TEXT_CACHE.popitem(last=False)
    return parsed.pages


@app.get("/api/documents/{document_id}/text")
def document_text(document_id: str, page: int = 1):
    # 普通 def（非 async）：FastAPI 会把它放进线程池，避免阻塞事件循环。
    document = store.get_document(document_id)
    if not document:
        raise PlatformError(404, "document_not_found", "文档不存在")
    path = Path(document["storedPath"])
    if not path.exists():
        raise PlatformError(410, "file_missing", "原始文件已被删除，请重新上传")
    pages = _cached_pages(document_id, document)
    page_obj = next((item for item in pages if item.number == page), None)
    if page_obj is None:
        raise PlatformError(404, "page_not_found", f"第 {page} 页不存在或没有可提取文字")
    return {"page": page_obj.number, "text": page_obj.text, "total": len(pages)}


@app.delete("/api/documents/{document_id}")
async def delete_document(document_id: str):
    document = store.get_document(document_id)
    if not document:
        raise PlatformError(404, "document_not_found", "文档不存在")
    Path(document["storedPath"]).unlink(missing_ok=True)
    store.delete_document(document_id)
    with _TEXT_CACHE_LOCK:
        _TEXT_CACHE.pop(document_id, None)
    return {"ok": True}


@app.post("/api/documents/{document_id}/extract")
async def run_extraction(request: Request, document_id: str):
    body = await read_json(request)
    if not store.get_document(document_id):
        raise PlatformError(404, "document_not_found", "文档不存在")
    if queue.active_job(document_id):
        raise PlatformError(409, "extraction_in_progress", "该文档已在抽取队列中，请等待当前任务完成")
    template_id = body.get("templateId")
    if template_id and not store.get_template(str(template_id)):
        raise PlatformError(404, "template_not_found", "字段模板不存在")
    jobs = queue.enqueue(
        [document_id], body.get("model"), str(body.get("scope") or "general"),
        str(template_id) if template_id else None,
    )
    if not jobs:
        raise PlatformError(409, "extraction_in_progress", "该文档已在抽取队列中，请等待当前任务完成")
    return JSONResponse(status_code=202, content={"ok": True, "job": jobs[0]})


@app.post("/api/jobs")
async def create_jobs(request: Request):
    body = await read_json(request)
    ids = body.get("documentIds")
    if not isinstance(ids, list) or not ids:
        raise PlatformError(400, "invalid_document_ids", "documentIds 必须是非空数组")
    document_ids = [str(item) for item in ids]
    if len(document_ids) > store.MAX_JOBS_PER_BATCH:
        raise PlatformError(
            400, "too_many_documents",
            f"一次最多入队 {store.MAX_JOBS_PER_BATCH} 份，当前 {len(document_ids)} 份",
        )
    names = store.document_names(document_ids)
    missing = [document_id for document_id in document_ids if document_id not in names]
    if missing:
        raise PlatformError(404, "document_not_found", f"文档不存在：{missing[0]}")
    template_id = body.get("templateId")
    if template_id and not store.get_template(str(template_id)):
        raise PlatformError(404, "template_not_found", "字段模板不存在")
    jobs = queue.enqueue(
        document_ids, body.get("model"), str(body.get("scope") or "general"),
        str(template_id) if template_id else None,
    )
    return JSONResponse(
        status_code=202,
        content={"ok": True, "jobs": jobs, "skipped": len(document_ids) - len(jobs)},
    )


@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": queue.list_jobs(), "concurrency": queue.concurrency()}


@app.delete("/api/jobs")
async def clear_finished_jobs():
    return {"ok": True, "removed": queue.clear_finished()}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    job = queue.get_job(job_id)
    if not job:
        raise PlatformError(404, "job_not_found", "任务不存在")
    return {"job": job}


@app.post("/api/jobs/{job_id}/retry")
async def retry_job(job_id: str, request: Request):
    body = await read_json_optional(request)
    model = body.get("model")
    if model is not None and not isinstance(model, str):
        raise PlatformError(400, "invalid_model", "模型名必须是字符串")
    model = str(model).strip() if model else None
    job = queue.retry_job(job_id, model)
    if not job:
        raise PlatformError(409, "job_not_retryable", "只有失败的任务可以重试")
    return {"ok": True, "job": job}


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = queue.cancel_job(job_id)
    if not job:
        raise PlatformError(409, "job_not_cancellable", "只有未开始的任务可以取消")
    return {"ok": True, "job": job}


@app.get("/api/extractions/{extraction_id}")
async def extraction_detail(extraction_id: str):
    extraction = store.get_extraction(extraction_id)
    if not extraction:
        raise PlatformError(404, "extraction_not_found", "抽取结果不存在")
    return {"extraction": extraction, "reviews": store.list_reviews(extraction_id)}


@app.post("/api/extractions/{extraction_id}/review")
async def review_extraction(request: Request, extraction_id: str):
    extraction = store.get_extraction(extraction_id)
    if not extraction:
        raise PlatformError(404, "extraction_not_found", "抽取结果不存在")
    fields_spec = _extraction_fields(extraction)
    labels = {item["key"]: item["label"] for item in fields_spec}
    body = await read_json(request)
    raw = body.get("corrections") if isinstance(body.get("corrections"), dict) else {}
    corrections: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in labels:
            continue
        text = "" if value is None else str(value).strip()
        if not text:
            extraction["fields"].pop(key, None)
            continue
        previous = extraction["fields"].get(key) or {}
        extraction["fields"][key] = {
            "label": labels[key],
            "value": text,
            "page": previous.get("page"),
            "reviewed": True,
        }
        corrections[key] = text
    extraction["missing"] = [key for key in labels if key not in extraction["fields"]]
    store.save_extraction(extraction)
    review = store.add_review(extraction_id, corrections, str(body.get("note") or ""))
    return {"ok": True, "extraction": extraction, "review": review}


def _extraction_fields(extraction: dict[str, Any]) -> list[dict[str, Any]]:
    """取该次抽取使用的模板字段；找不到模板时退回内置字段。"""
    template_id = extraction.get("templateId")
    template = store.get_template(template_id) if template_id else None
    if template:
        return template["fields"]
    # 模板已被删除时，按结果里已有的字段恢复，保证复核与导出不丢自定义字段
    existing = extraction.get("fields") or {}
    if existing:
        return [
            {"key": key, "label": (value or {}).get("label", key), "hint": "",
             "multi": False, "order": index}
            for index, (key, value) in enumerate(existing.items())
        ]
    return templates.default_fields()


def _review_contract_text(body: dict[str, Any]) -> str:
    """从请求解析待审合同正文：优先 documentId（后端解析并缓存原文），否则用 text。"""
    document_id = str(body.get("documentId") or "").strip()
    if document_id:
        document = store.get_document(document_id)
        if not document:
            raise PlatformError(404, "document_not_found", "文档不存在")
        text = "\n\n".join(page.text for page in _cached_pages(document_id, document)).strip()
        if not text:
            raise PlatformError(422, "empty_document", "文档没有可审查的正文")
        return text
    text = str(body.get("text") or "").strip()
    if not text:
        raise PlatformError(400, "invalid_text", "需要提供 documentId 或 text 作为待审合同")
    return text


@app.post("/api/review")
async def run_review(request: Request):
    body = await read_json(request)
    party = str(body.get("party") or "").strip()
    if party not in review.PARTIES:
        raise PlatformError(400, "invalid_party", "立场只能是 " + " 或 ".join(review.PARTIES))
    question = str(body.get("question") or "").strip() or None
    history = body.get("history")
    if history is None:
        history = []
    if not isinstance(history, list):
        raise PlatformError(400, "invalid_history", "history 必须是数组")
    if any(not isinstance(item, dict) or str(item.get("role") or "").lower() not in ("user", "assistant")
           for item in history):
        raise PlatformError(400, "invalid_history", "history 每项必须是 {role: user|assistant, content}")

    document_id = str(body.get("documentId") or "").strip() or None
    
    def _run() -> dict[str, Any]:
        return review.review_contract(
            _review_contract_text(body), party, question, history, body.get("model"),
        )

    # 文档解析（_cached_pages）与模型调用均为阻塞式同步 IO，放线程池避免卡住事件循环
    result = await run_in_threadpool(_run)

    # #57：对话持久化（按文档保存；审查耗时期间若文档已被删则跳过落库，避免外键报错）
    if document_id and store.get_document(document_id):
        store.add_review_message(
            document_id,
            party,
            question or "整体风险审查",
            str(result.get("answer") or ""),
            result.get("modelUsed"),
            bool(result.get("truncated")),
        )

    return result

@app.get("/api/documents/{document_id}/reviews")
async def list_review_messages(document_id: str):
    if not store.get_document(document_id):
        raise PlatformError(404, "document_not_found", "文档不存在")
    return {"messages": store.list_review_messages(document_id)}

@app.delete("/api/documents/{document_id}/reviews")
async def clear_review_messages(document_id: str):
    if not store.get_document(document_id):
        raise PlatformError(404, "document_not_found", "文档不存在")
    removed = store.clear_review_messages(document_id)
    return {"ok": True, "removed": removed}

def _export_rows(document: dict[str, Any], extraction: dict[str, Any]) -> list[list[Any]]:
    rows: list[list[Any]] = [["字段", "取值", "页码", "人工复核"]]
    for spec in _extraction_fields(extraction):
        key, label = spec["key"], spec["label"]
        cell = extraction["fields"].get(key)
        if not cell:
            rows.append([label, "", "", ""])
            continue
        rows.append([label, cell.get("value", ""), cell.get("page") or "",
                     "是" if cell.get("reviewed") else ""])
    return rows


@app.get("/api/extractions/{extraction_id}/export")
async def export_extraction(extraction_id: str, format: str = "xlsx"):
    extraction = store.get_extraction(extraction_id)
    if not extraction:
        raise PlatformError(404, "extraction_not_found", "抽取结果不存在")
    document = store.get_document(extraction["documentId"]) or {"filename": "contract"}

    if format == "json":
        payload = json.dumps({"document": document, "extraction": extraction}, ensure_ascii=False, indent=2)
        headers = {"Content-Disposition": f'attachment; filename="{extraction_id}.json"'}
        return Response(payload, media_type="application/json; charset=utf-8", headers=headers)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "抽取结果"
    for row in _export_rows(document, extraction):
        sheet.append(row)
    widths = [18, 52, 8, 10]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width
    buffer = io.BytesIO()
    workbook.save(buffer)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    return Response(
        buffer.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{extraction_id}.xlsx"'},
    )


@app.get("/api/rules")
async def list_rules(scope: str | None = None, status: str | None = None):
    rules = store.list_rules(scope=scope, status=status)
    versions = rule_history.current_versions([rule["id"] for rule in rules])
    for rule in rules:
        rule["version"] = versions.get(rule["id"], 1)
    return {"rules": rules}


@app.post("/api/rules")
async def create_rule(request: Request):
    body = await read_json(request)
    return {"ok": True, "rule": rule_engine.create(body)}


@app.put("/api/rules/{rule_id}")
async def update_rule(request: Request, rule_id: str):
    body = await read_json(request)
    return {"ok": True, "rule": rule_engine.update(rule_id, body)}


@app.delete("/api/rules/{rule_id}")
async def delete_rule(rule_id: str):
    rule_engine.delete(rule_id)
    return {"ok": True}


@app.get("/api/rules/{rule_id}/versions")
async def list_rule_versions(rule_id: str):
    if not store.get_rule(rule_id):
        raise PlatformError(404, "rule_not_found", "规则不存在")
    return {"versions": rule_history.list_versions(rule_id)}


@app.post("/api/rules/split")
async def split_rules(request: Request):
    """#21 文档导入：把规范文档拆成规则候选，仅预览不入库。"""
    body = await read_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise PlatformError(400, "invalid_text", "text 不能为空")
    # 模型调用是阻塞式同步客户端（timeout 可达 240s），放线程池执行以免卡住事件循环
    return await run_in_threadpool(
        rule_engine.split_candidates,
        text,
        body.get("source") or {"type": "import", "note": "文档导入"},
        body.get("model"),
    )


@app.post("/api/rules/import")
async def import_rules(request: Request):
    body = await read_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise PlatformError(400, "invalid_text", "text 不能为空")
    created = rule_engine.import_text(
        text, str(body.get("scope") or "general"), body.get("fields") or [],
        body.get("source") or {"type": "manual"},
    )
    return {
        "ok": True,
        "count": len(created),
        "rules": created,
        "skipped": created.skipped,
        "conflicts": created.conflicts,
    }


@app.post("/api/rules/search")
async def search_rules(request: Request):
    body = await read_json(request)
    return {"rules": rule_engine.search(
        str(body.get("text") or ""), body.get("scope"), body.get("fields") or [],
        int(body.get("limit") or 8),
    )}


app.include_router(api_packs.router)
app.include_router(api_checks.router)
app.mount("/", StaticFiles(directory=str(BASE / "web"), html=True), name="web")
