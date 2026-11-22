"""逐块抽取、证据回查、合并与交叉校验。"""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from .chunking import Chunk
from .errors import PlatformError
from . import templates

MAX_QUOTE_CHARS = 400


def system_prompt(rules: list[dict[str, Any]], fields: list[dict[str, Any]] | None = None) -> str:
    fields = fields or templates.default_fields()
    lines = [
        "你是合同信息抽取助手。只从给定文本片段中抽取字段，严格遵守：",
        "1. 只输出片段中明确出现的信息，不得推测、补全、换算或改写金额与日期。",
        "2. quote 必须逐字复制片段中的原文，不得改写、概括或用省略号拼接不相邻内容。",
        "3. 片段中没有提到的字段一律不要输出，不要输出“未提及”“不详”之类的占位值。",
        "4. 同一字段出现多个取值时，选最明确、最完整的一个；付款方式按分期逐条输出。",
        "5. 主体名称必须照抄工商全称，不要简写。",
        "",
        "字段定义：",
    ]
    lines.extend(templates.prompt_lines(fields))
    if rules:
        lines.extend(["", "本次适用的抽取规则："])
        for rule in rules:
            lines.append(f"- {rule['content']}")
    return "\n".join(lines)


def user_prompt(chunk: Chunk) -> str:
    return f"以下内容来自合同{chunk.page_label}：\n<text>\n{chunk.text}\n</text>"


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


def verify_quote(quote: str, source: str) -> tuple[bool, str]:
    quote = (quote or "").strip().strip("“”\"'")
    if len(quote) < 4:
        return False, "引用过短"
    if len(quote) > MAX_QUOTE_CHARS:
        return False, "引用过长，无法核对"
    haystack = normalize(source)
    pieces = [piece for piece in re.split(r"…{1,3}|\.{3,}", quote) if normalize(piece)]
    if not pieces or any(normalize(piece) not in haystack for piece in pieces):
        return False, "引用在原文中找不到"
    return True, ""


_ELLIPSIS_RE = re.compile(r"…{1,3}|\.{3,}")
_WS_SPLIT_RE = re.compile(r"(\s+)")
# 省略号两端片段之间允许的最大间隔（字符数），避免跨条款/跨段落误匹配
_ELLIPSIS_MAX_GAP = 50


def _flexible_pattern(text: str) -> str:
    """把 text 转成正则片段：空白可匹配任意空白，其余字面匹配。"""
    return "".join(
        r"\s+" if part.isspace() else re.escape(part)
        for part in _WS_SPLIT_RE.split(text)
    )


@functools.lru_cache(maxsize=128)
def _compile_flexible(text: str) -> re.Pattern[str]:
    """编译空白弹性正则，缓存以避免逐字段重复 compile。"""
    return re.compile(_flexible_pattern(text))


@functools.lru_cache(maxsize=128)
def _compile_ellipsis(pieces: tuple[str, ...]) -> re.Pattern[str]:
    """编译省略号正则；gap 限定在单行内，避免跨段落/跨条款误匹配。"""
    gap = r"[^\r\n]{0,%d}?" % _ELLIPSIS_MAX_GAP
    return re.compile(gap.join(pieces))


@functools.lru_cache(maxsize=64)
def _utf16_offsets(text: str) -> tuple[int, ...]:
    """返回前缀 UTF-16 码元长度表：offsets[i] == _utf16_len(text[:i])。

    一次建表、多次 O(1) 取值，避免对整页前缀反复 encode；同一页多个字段命中时由
    lru_cache 复用。UTF-16 码元计数与前端 String.length / String.slice 一致。
    """
    offsets = [0]
    total = 0
    for ch in text:
        total += 1 + (1 if ord(ch) > 0xFFFF else 0)
        offsets.append(total)
    return tuple(offsets)


def locate_quote(page_text: str, quote: str) -> tuple[int, int] | None:
    """在页文本中定位 quote 的区间 [start, end)，按 UTF-16 码元返回；找不到返回 None。"""
    quote = (quote or "").strip().strip("“”\"'")
    if not quote:
        return None

    offsets = _utf16_offsets(page_text)

    index = page_text.find(quote)
    if index >= 0:
        return offsets[index], offsets[index + len(quote)]

    pieces = tuple(
        _flexible_pattern(piece.strip())
        for piece in _ELLIPSIS_RE.split(quote)
        if piece.strip()
    )
    if len(pieces) >= 2:
        match = _compile_ellipsis(pieces).search(page_text)
        if match:
            return offsets[match.start()], offsets[match.end()]

    match = _compile_flexible(quote).search(page_text)
    if match:
        return offsets[match.start()], offsets[match.end()]
    return None


def locate_in_pages(
    pages: dict[int, str],
    page_start: int,
    page_end: int,
    preferred_page: int,
    quote: str,
) -> tuple[int, int, int] | None:
    """跨页查找 quote，返回 (页码, start, end)；优先 LLM 给出的页。"""
    if not (page_start <= preferred_page <= page_end):
        preferred_page = page_start
    candidates = [preferred_page]
    candidates.extend(
        page for page in range(page_start, page_end + 1) if page != preferred_page
    )
    for page in candidates:
        offset = locate_quote(pages.get(page, ""), quote)
        if offset:
            return page, offset[0], offset[1]
    return None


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
    ):
        self.llm = llm
        self.pages = pages or {}
        self.fields = fields or templates.default_fields()
        self.labels = templates.labels_map(self.fields)
        self._model = templates.structured_model(self.fields)
        self._structured = llm.with_structured_output(self._model, method="function_calling")

    def extract_chunk(self, chunk: Chunk, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        system = system_prompt(rules, self.fields)
        messages = [SystemMessage(system), HumanMessage(user_prompt(chunk))]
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
            verified, reason = verify_quote(quote, chunk.text)
            page = getattr(hit, "page", None)
            if not isinstance(page, int) or not (chunk.page_start <= page <= chunk.page_end):
                page = chunk.page_start
            located = (
                locate_in_pages(
                    self.pages,
                    chunk.page_start,
                    chunk.page_end,
                    page,
                    quote,
                )
                if verified
                else None
            )
            if located:
                page, offset_start, offset_end = located
            else:
                offset_start = offset_end = None
            results.append({"key": key, "value": value, "quote": quote, "page": page,
                            "chunk": chunk.index, "verified": verified, "reason": reason,
                            "offsetStart": offset_start,
                            "offsetEnd": offset_end})
        return results

    def _fallback(self, system: str, chunk: Chunk):
        keys = "、".join(item["key"] for item in self.fields)
        prompt = (f"{user_prompt(chunk)}\n\n只输出 JSON："
                  '{"fields":[{"key":"字段名","value":"字段值","quote":"原文引用","page":页码}]}，'
                  f"其中 key 只能取这些值之一：{keys}。"
                  '没有内容时输出 {"fields":[]}。不要输出解释。')
        try:
            message = self.llm.invoke([SystemMessage(system), HumanMessage(prompt)])
            content = message.content if isinstance(message.content, str) else str(message.content)
            payload = coerce_hit_keys(parse_json_block(content), self.fields)
            return self._model.model_validate(payload).fields
        except Exception as exc:
            raise PlatformError(502, "extraction_failed",
                                f"结构化抽取失败：{type(exc).__name__} {str(exc)[:120]}") from exc


def _score(hit: dict[str, Any], fields: list[dict[str, Any]]) -> float:
    text = f"{hit['value']} {hit['quote']}"
    keywords = sum(1 for word in templates.keywords_for(hit["key"], fields) if word in text)
    return keywords * 2 + min(len(hit["value"]), 200) / 60 + min(len(hit["quote"]), 200) / 80


def merge(
    hits: list[dict[str, Any]],
    fields: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    fields = fields or templates.default_fields()
    labels = templates.labels_map(fields)
    multi = templates.multi_keys(fields)
    verified = [hit for hit in hits if hit["verified"]]
    rejected = [hit for hit in hits if not hit["verified"]]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for hit in verified:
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
            "offsetStart": best.get("offsetStart"),
            "offsetEnd": best.get("offsetEnd"),
            "verified": True,
            "candidates": len(items),
        }

    _drop_subject_equal_to_title(result, rejected)
    missing = [item["key"] for item in fields if item["key"] not in result]
    return result, rejected, missing


def _drop_subject_equal_to_title(result: dict[str, Any], rejected: list[dict[str, Any]]) -> None:
    """标的与内容只是照抄合同名称时不算有效抽取。"""
    subject = result.get("subject")
    title = result.get("contract_title")
    if not subject or not title:
        return
    subject_text = normalize(subject.get("value", ""))
    title_text = normalize(title.get("value", ""))
    if not subject_text or not title_text:
        return
    if subject_text == title_text or subject_text in title_text:
        rejected.append({
            "key": "subject",
            "value": subject.get("value", ""),
            "quote": subject.get("quote", ""),
            "page": subject.get("page"),
            "verified": False,
            "reason": "与合同名称重复，未采信",
        })
        result.pop("subject", None)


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
