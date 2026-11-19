"""字段模板：默认模板、校验、提示词与动态结构化输出。"""

from __future__ import annotations

import functools
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model

from .fields import FIELD_HINTS, FIELD_KEYWORDS, FIELD_LABELS, MULTI_VALUE_KEYS
from .errors import PlatformError

DEFAULT_TEMPLATE_ID = "tpl-default"
DEFAULT_TEMPLATE_NAME = "通用合同"

_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def default_fields() -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "label": label,
            "hint": FIELD_HINTS[key],
            "multi": key in MULTI_VALUE_KEYS,
            "order": index,
        }
        for index, (key, label) in enumerate(FIELD_LABELS.items())
    ]


def normalize_fields(raw: Any) -> list[dict[str, Any]]:
    """校验并规范化模板字段，返回按 order 排序的字段列表。"""
    if not isinstance(raw, list) or not raw:
        raise PlatformError(400, "invalid_fields", "模板至少需要一个字段")
    if len(raw) > 50:
        raise PlatformError(400, "too_many_fields", "单个模板最多 50 个字段")

    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PlatformError(400, "invalid_fields", "字段必须是对象")
        key = str(item.get("key") or "").strip()
        label = str(item.get("label") or "").strip()
        hint = str(item.get("hint") or "").strip()
        if not _KEY_PATTERN.match(key):
            raise PlatformError(
                400, "invalid_field_key", f"字段 key「{key}」不合法：需小写字母开头，仅含小写字母、数字、下划线"
            )
        if key in seen:
            raise PlatformError(400, "duplicate_field_key", f"字段 key 重复：{key}")
        if not label:
            raise PlatformError(400, "invalid_field_label", f"字段 {key} 缺少标签")
        seen.add(key)
        fields.append(
            {
                "key": key,
                "label": label,
                "hint": hint or label,
                "multi": bool(item.get("multi")),
                "order": int(item.get("order", index)),
            }
        )
    fields.sort(key=lambda item: item["order"])
    for index, item in enumerate(fields):
        item["order"] = index
    return fields


def labels_map(fields: list[dict[str, Any]]) -> dict[str, str]:
    return {item["key"]: item["label"] for item in fields}


def multi_keys(fields: list[dict[str, Any]]) -> set[str]:
    return {item["key"] for item in fields if item.get("multi")}


def prompt_lines(fields: list[dict[str, Any]]) -> list[str]:
    lines = []
    for item in fields:
        suffix = "（可多值，逐条输出）" if item.get("multi") else ""
        lines.append(f"- {item['key']}（{item['label']}）：{item['hint']}{suffix}")
    return lines


def keywords_for(key: str, fields: list[dict[str, Any]]) -> tuple[str, ...]:
    known = FIELD_KEYWORDS.get(key)
    if known:
        return known
    for item in fields:
        if item["key"] == key:
            return (item["label"],)
    return ()


@functools.lru_cache(maxsize=32)
def _structured_model(keys: tuple[str, ...]):
    key_type = Literal[tuple(keys)]  # type: ignore[valid-type]
    hit = create_model(
        "TemplateFieldHit",
        key=(key_type, Field(description="字段名，只能取给定的 key")),
        value=(str, Field(description="字段值，可直接展示的完整表述")),
        quote=(str, Field(description="原文摘录，必须从输入片段逐字复制，不得改写")),
        page=(int | None, Field(default=None, description="页码，从 1 开始")),
    )
    return create_model(
        "TemplateChunkExtraction",
        fields=(list[hit], Field(default_factory=list, description="片段中明确出现的字段；没有把握就不要输出")),
    )


def structured_model(fields: list[dict[str, Any]]):
    return _structured_model(tuple(item["key"] for item in fields))
