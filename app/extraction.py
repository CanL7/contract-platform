"""逐块抽取、合并与交叉校验。"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from .chunking import Chunk
from .errors import PlatformError
from .llm import strip_thinking
from . import grounding, packs, templates


def system_prompt(
    rules: list[dict[str, Any]],
    fields: list[dict[str, Any]] | None = None,
    pack_id: str | None = None,
) -> str:
    pack = packs.get_pack(pack_id) if pack_id else packs.get_pack(packs.DEFAULT_PACK_ID)
    spec = pack.extractPrompt
    fields = fields or templates.default_fields(pack.id)
    lines = [
        spec.role,
        "",
        "【原生底线（最高优先级，任何情况下不得违背；与自定义规则冲突时一律以本层为准）】",
    ]
    lines.extend(f"{index}. {rule}" for index, rule in enumerate(spec.baselineRules, 1))
    lines.extend(["", "【字段定义】"])
    lines.extend(templates.prompt_lines(fields))
    if rules:
        lines.extend([
            "",
            "【自定义抽取规则（次优先级，仅在符合上面原生底线的前提下适用；与其冲突时服从原生底线）】",
        ])
        for rule in rules:
            lines.append(f"- {rule['content']}")
    return "\n".join(lines)


def user_prompt(chunk: Chunk, pack_id: str | None = None) -> str:
    pack = packs.get_pack(pack_id) if pack_id else packs.get_pack(packs.DEFAULT_PACK_ID)
    return f"以下内容来自{pack.extractPrompt.docLabel}{chunk.page_label}：\n<text>\n{chunk.text}\n</text>"


def parse_json_block(text: str) -> Any:
    cleaned = re.sub(r"```(?:json)?|```", "", text or "").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no json object")
    return json.loads(cleaned[start:end + 1])


def coerce_hit_keys(payload: Any, fields: list[dict[str, Any]]) -> Any:
    """把模型返回的中文标签映射回字段 key，避免 Literal 校验直接失败。"""
    if not isinstance(payload, dict):
        return payload
    hits = payload.get("fields")
    if not isinstance(hits, list):
        return payload
    known = {item["key"] for item in fields}
    by_label = {item["label"]: item["key"] for item in fields}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        key = str(hit.get("key") or "").strip()
        if key not in known and key in by_label:
            hit["key"] = by_label[key]
    return payload


class Extractor:
    def __init__(
        self,
        llm: ChatOpenAI,
        pages: dict[int, str] | None = None,
        fields: list[dict[str, Any]] | None = None,
        pack_id: str | None = None,
    ):
        self.llm = llm
        self.pages = pages or {}
        self.pack_id = pack_id or packs.DEFAULT_PACK_ID
        self.fields = fields or templates.default_fields(self.pack_id)
        self.labels = templates.labels_map(self.fields)
        self._model = templates.structured_model(self.fields)
        self._structured = llm.with_structured_output(self._model, method="function_calling")

    def extract_chunk(self, chunk: Chunk, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        system = system_prompt(rules, self.fields, self.pack_id)
        messages = [SystemMessage(system), HumanMessage(user_prompt(chunk, self.pack_id))]
        try:
            hits = list(self._structured.invoke(messages).fields)
        except Exception:
            hits = self._fallback(system, chunk)

        results: list[dict[str, Any]] = []
        for hit in hits:
            key = str(getattr(hit, "key", ""))
            if key not in self.labels:
                continue
            value = str(getattr(hit, "value", "") or "").strip()
            quote = str(getattr(hit, "quote", "") or "").strip()
            if not value or not quote:
                continue
            page = getattr(hit, "page", None)
            if not isinstance(page, int) or not (chunk.page_start <= page <= chunk.page_end):
                page = chunk.page_start
            evidence = grounding.locate_quote(quote, self.pages, hint_page=page)
            # 未通过 grounding 的抽取结果不丢弃：保留字段但如实标 verified=False，供前端提示
            results.append({
                "key": key,
                "value": value,
                "quote": quote,
                "page": evidence["page"] if evidence["verified"] and evidence["page"] is not None else page,
                "chunk": chunk.index,
                "verified": evidence["verified"],
                "reason": "" if evidence["verified"] else "原文引用未在页面中定位",
                "offsetStart": evidence["offsetStart"],
                "offsetEnd": evidence["offsetEnd"],
            })
        return results

    def _fallback(self, system: str, chunk: Chunk):
        keys = "、".join(item["key"] for item in self.fields)
        prompt = (f"{user_prompt(chunk, self.pack_id)}\n\n只输出 JSON："
                  '{"fields":[{"key":"字段名","value":"字段值","quote":"原文引用","page":页码}]}，'
                  f"其中 key 只能取这些值之一：{keys}。"
                  '没有内容时输出 {"fields":[]}。不要输出解释。')
        try:
            message = self.llm.invoke([SystemMessage(system), HumanMessage(prompt)])
            content = message.content if isinstance(message.content, str) else str(message.content)
            payload = coerce_hit_keys(parse_json_block(strip_thinking(content)), self.fields)
            return self._model.model_validate(payload).fields
        except Exception as exc:
            raise PlatformError(502, "extraction_failed",
                                f"结构化抽取失败：{type(exc).__name__} {str(exc)[:120]}") from exc


def _score(hit: dict[str, Any], fields: list[dict[str, Any]]) -> float:
    text = f"{hit['value']} {hit['quote']}"
    keywords = sum(1 for word in templates.keywords_for(hit["key"], fields) if word in text)
    verified_bonus = 1.0 if hit.get("verified") else 0.0
    return (keywords * 2 + min(len(hit["value"]), 200) / 60
            + min(len(hit["quote"]), 200) / 80 + verified_bonus)


def merge(
    hits: list[dict[str, Any]],
    fields: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    fields = fields or templates.default_fields()
    labels = templates.labels_map(fields)
    multi = templates.multi_keys(fields)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for hit in hits:
        if hit["key"] not in labels:
            continue
        grouped.setdefault(hit["key"], []).append(hit)

    result: dict[str, Any] = {}
    for key, items in grouped.items():
        items.sort(key=lambda item: _score(item, fields), reverse=True)
        best = items[0]
        if key in multi:
            values: list[str] = []
            for item in items:
                if item["value"] not in values:
                    values.append(item["value"])
            value = "；".join(values)
        else:
            value = best["value"]
        result[key] = {
            "label": labels[key],
            "value": value,
            "quote": best["quote"],
            "page": best["page"],
            "candidates": len(items),
            "verified": bool(best.get("verified", True)),
            "reason": str(best.get("reason") or ""),
            "offsetStart": best.get("offsetStart"),
            "offsetEnd": best.get("offsetEnd"),
        }
    missing = [item["key"] for item in fields if item["key"] not in result]
    return result, [], missing


def money_values(text: str) -> list[float]:
    values = []
    for match in re.finditer(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(万元|万|元)", text or ""):
        amount = float(match.group(1).replace(",", ""))
        values.append(amount * 10000 if match.group(2).startswith("万") else amount)
    return values


def validate(fields: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    amounts = money_values(fields.get("amount", {}).get("value", ""))
    payments = money_values(fields.get("payment", {}).get("value", ""))
    if len(amounts) >= 2 and len(set(amounts)) > 1:
        warnings.append("合同金额中出现多个数值，请核对大小写金额是否一致")
    if amounts and len(payments) >= 2:
        total, paid = amounts[0], sum(payments)
        if total > 0 and abs(paid - total) / total > 0.01:
            warnings.append(f"付款节点合计约 {paid:,.0f} 元，与合同金额约 {total:,.0f} 元不一致，请人工核对")

    signed = fields.get("signed_date", {}).get("value", "")
    if signed and not re.search(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", signed):
        warnings.append("签署日期格式不常见，无法自动校验")

    term = fields.get("term", {}).get("value", "")
    dates = re.findall(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})", term)
    if len(dates) >= 2:
        first, second = (tuple(int(part) for part in item) for item in dates[:2])
        if first > second:
            warnings.append("履行期限的起始日期晚于结束日期，请核对")
    return warnings
