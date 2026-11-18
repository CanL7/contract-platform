"""规则库：CRUD、导入拆条、BM25 检索。"""

from __future__ import annotations

import re
from typing import Any

from rank_bm25 import BM25Okapi

from . import store
from .errors import PlatformError
from .fields import FIELD_LABELS

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")

DEFAULT_RULES = [
    ("金额照抄原文", "合同金额必须逐字照抄原文，保留币种和大小写写法，不得换算或取整。", ["amount"]),
    ("当事人用全称", "甲乙双方必须使用合同中的工商登记全称，不得使用简称或以“甲方/乙方”代替。",
     ["party_a", "party_b"]),
    ("缺失不补全", "合同未约定的字段不要输出，禁止根据常识补充期限、违约金或管辖法院。", []),
    ("分期逐条列", "付款方式必须按合同中的期次逐条列出，写明比例、金额和触发条件。", ["payment"]),
]


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.findall((text or "").lower()):
        if match[0].isascii() or len(match) == 1:
            tokens.append(match)
        else:
            tokens.extend(match[i:i + 2] for i in range(len(match) - 1))
    return tokens


class ImportResult(list):
    """导入结果：行为与普通 list 完全一致（兼容旧调用），额外携带去重/冲突提示。

    - skipped：判定为重复、未入库的条目
    - conflicts：疑似冲突、已入库但需要人工关注的条目
    """

    def __init__(self) -> None:
        super().__init__()
        self.skipped: list[dict[str, Any]] = []
        self.conflicts: list[dict[str, Any]] = []


def seed_defaults() -> None:
    if store.list_rules():
        return
    for title, content, fields in DEFAULT_RULES:
        store.create_rule({
            "title": title,
            "content": content,
            "fields": fields,
            "scope": "general",
            "status": "active",
            "source": {"type": "builtin", "note": "平台内置抽取规范，可停用"},
        })


def _sanitize(payload: dict[str, Any]) -> dict[str, Any]:
    content = str(payload.get("content") or "").strip()
    if len(content) < 4:
        raise PlatformError(400, "invalid_rule", "规则内容至少 4 个字")
    fields = [name for name in payload.get("fields") or [] if name in FIELD_LABELS]
    status = str(payload.get("status") or "draft")
    if status not in ("draft", "active", "disabled"):
        status = "draft"
    return {
        "title": str(payload.get("title") or content[:24]).strip(),
        "content": content,
        "scope": str(payload.get("scope") or "general"),
        "fields": fields,
        "source": payload.get("source") or {},
        "status": status,
        "priority": int(payload.get("priority") or 50),
    }


def create(payload: dict[str, Any]) -> dict[str, Any]:
    return store.create_rule(_sanitize(payload))


def update(rule_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    from . import rule_history  # 延迟导入，避免与 rule_history 循环依赖

    existing = store.get_rule(rule_id)
    if not existing:
        raise PlatformError(404, "rule_not_found", "规则不存在")
    merged = _sanitize({**existing, **patch})
    changed = [key for key in merged if merged.get(key) != existing.get(key)]
    updated = store.update_rule(rule_id, merged)
    # 只在确有变更且写库成功后才留快照：避免“无实质变更”刷版本号，
    # 也避免写库失败时留下一条不存在的变更记录。
    if changed and updated:
        rule_history.record_version(rule_id, existing, "变更字段：" + "、".join(changed))
    return updated or {}


def delete(rule_id: str) -> None:
    if not store.delete_rule(rule_id):
        raise PlatformError(404, "rule_not_found", "规则不存在")


def import_text(text: str, scope: str, fields: list[str], source: dict[str, Any]) -> ImportResult:
    from . import rule_history  # 延迟导入，避免与 rule_history 循环依赖

    blocks = [block.strip() for block in re.split(r"\n\s*\n", text or "") if block.strip()]
    if len(blocks) < 2:
        blocks = [line.strip() for line in (text or "").splitlines() if len(line.strip()) >= 8]
    result = ImportResult()
    seen: set[str] = set()
    # 规则库只在循环前取一次；本批次新入库的追加进这个列表，避免每条都重读重分词
    pool = store.list_rules()
    for block in blocks:
        normalized = re.sub(r"^\s*[（(]?\d+[)）.、]\s*", "", block).strip()
        if len(normalized) < 6 or normalized in seen:
            continue
        seen.add(normalized)

        # 与库内已有规则（含本批次先入库的）比对：重复跳过，疑似冲突仅提示
        conflicts = rule_history.find_conflicts(normalized, pool)
        duplicates = [item for item in conflicts if item["kind"] == "duplicate"]
        if duplicates:
            result.skipped.append({"content": normalized, "matches": duplicates})
            continue

        rule = store.create_rule({
            "title": normalized[:24],
            "content": normalized,
            "scope": scope or "general",
            "fields": fields,
            "source": source or {"type": "manual"},
            "status": "draft",
        })
        result.append(rule)
        pool.append(rule)  # 让本批次后续条目也能与刚入库的规则比对
        if conflicts:
            result.conflicts.append({"rule": rule, "matches": conflicts})
    # 全部被判重复时 result 为空但 skipped 有明细，属正常结果，不应报错；
    # 只有一行都没解析出来（无入库也无跳过）才是真的空导入。
    if not result and not result.skipped:
        raise PlatformError(400, "empty_import", "没有拆出可用规则，请用空行分隔每条规则")
    return result


def search(text: str, scope: str | None = None, fields: list[str] | None = None,
           limit: int = 8) -> list[dict[str, Any]]:
    pool = [rule for rule in store.list_rules(scope=scope, status="active")]
    if not pool:
        return []
    query = tokenize(text)
    if not query:
        return pool[:limit]

    corpus = [tokenize(f"{rule['title']} {rule['content']}") for rule in pool]
    scores = BM25Okapi(corpus).get_scores(query)
    field_set = set(fields or [])
    ranked = []
    for rule, score in zip(pool, scores):
        bonus = 0.6 if field_set & set(rule.get("fields") or []) else 0.0
        ranked.append((float(score) + bonus + int(rule.get("priority") or 50) / 1000, rule))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [{**rule, "score": round(score, 3)} for score, rule in ranked[:limit]]
