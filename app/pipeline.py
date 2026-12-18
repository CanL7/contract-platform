"""抽取编排：读取文档 → 分块 → 规则检索 → 并行抽取 → 合并校验 → 落库。"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import rules as rule_engine
from . import store
from .chunking import split_pages
from .config import CONFIG, resolve_model
from .errors import PlatformError
from .extraction import Extractor, merge, validate
from .llm import build_llm
from .parsers import parse_document


def extract_document(
    document_id: str,
    model_alias: str | None,
    scope: str = "general",
    template_id: str | None = None,
) -> dict[str, Any]:
    started = time.time()
    document = store.get_document(document_id)
    if not document:
        raise PlatformError(404, "document_not_found", "文档不存在")

    template = store.get_template(template_id) if template_id else store.default_template()
    if not template:
        raise PlatformError(404, "template_not_found", "字段模板不存在")
    fields_spec = template["fields"]

    path = Path(document["storedPath"])
    if not path.exists():
        raise PlatformError(410, "file_missing", "原始文件已被删除，请重新上传")

    parsed = parse_document(document["filename"], path.read_bytes())
    chunks = split_pages(
        parsed.pages,
        int(CONFIG["chunkChars"]),
        int(CONFIG["chunkOverlap"]),
        int(CONFIG["maxChunks"]),
    )

    pages_by_number = {page.number: page.text for page in parsed.pages}
    choice = resolve_model(model_alias)
    extractor = Extractor(
        build_llm(choice, int(CONFIG["maxTokens"])),
        pages_by_number,
        fields_spec,
    )

    per_chunk_rules: dict[int, list[dict[str, Any]]] = {}
    rule_index: dict[str, dict[str, Any]] = {}
    for chunk in chunks:
        hits = rule_engine.search(chunk.text, scope=scope, limit=int(CONFIG["rulesPerChunk"]))
        per_chunk_rules[chunk.index] = hits
        for rule in hits:
            rule_index[rule["id"]] = rule

    def run(chunk):
        return extractor.extract_chunk(chunk, per_chunk_rules[chunk.index])

    warnings: list[str] = list(parsed.warnings)
    if getattr(parsed, "table_count", 0):
        warnings.append(f"已识别并还原 {parsed.table_count} 处表格为行结构")
    hits: list[dict[str, Any]] = []
    failures: list[str] = []
    workers = max(1, int(CONFIG["concurrency"]))
    if workers == 1 or len(chunks) == 1:
        outcomes = []
        for chunk in chunks:
            try:
                outcomes.append((chunk, run(chunk)))
            except Exception as exc:  # noqa: BLE001 - 单块失败不影响其他块
                outcomes.append((chunk, exc))
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as pool:
            futures = [(chunk, pool.submit(run, chunk)) for chunk in chunks]
            outcomes = []
            for chunk, future in futures:
                try:
                    outcomes.append((chunk, future.result()))
                except Exception as exc:  # noqa: BLE001
                    outcomes.append((chunk, exc))

    for chunk, outcome in outcomes:
        if isinstance(outcome, Exception):
            failures.append(f"{chunk.page_label}：{type(outcome).__name__} {str(outcome)[:100]}")
        else:
            hits.extend(outcome)
    if len(failures) == len(chunks):
        raise PlatformError(502, "extraction_failed", "所有片段抽取失败：" + "；".join(failures[:3]))
    if failures:
        warnings.append(f"{len(failures)}/{len(chunks)} 个片段抽取失败，结果可能不完整")

    fields, rejected, missing = merge(hits, fields_spec)
    warnings.extend(validate(fields))

    record = store.create_extraction({
        "documentId": document_id,
        "modelRequested": model_alias or CONFIG["defaultModel"],
        "modelUsed": choice.alias,
        "provider": choice.provider_name,
        "fallback": choice.fallback,
        "fields": fields,
        "missing": missing,
        "warnings": warnings,
        "rejected": rejected,
        "stats": {
            "chunks": len(chunks),
            "hits": len(hits),
            "failedChunks": len(failures),
        },
        "rules": [{"id": rule["id"], "title": rule["title"]} for rule in list(rule_index.values())[:20]],
        "templateId": template["id"],
        "templateName": template["name"],
        "templateVersion": template["version"],
        "latencyMs": int((time.time() - started) * 1000),
    })
    return record
