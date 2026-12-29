"""规则库：CRUD、导入拆条、BM25 检索。"""

from __future__ import annotations

import re
from typing import Any

from rank_bm25 import BM25Plus

from . import packs, store
from .errors import PlatformError
from .fields import FIELD_KEYWORDS, FIELD_LABELS

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_ALLOW_RE = re.compile(r"允许|可以|可按|能够")
_FORBID_RE = re.compile(r"不得|禁止|不允许|不可|严禁")
_RATIO_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|％|‰|万分之|百分之)")
_LIMIT_RE = re.compile(r"(?:不超过|最多|上限|封顶|最低|不少于)\s*(\d+(?:\.\d+)?)")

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


def _get_pack_safe(pack_id: str | None = None):
    """取场景包配置；包不存在/坏包时降级回契约包，避免规则校验因配置问题崩溃。"""
    try:
        return packs.get_pack(pack_id)
    except PlatformError:
        return packs.get_pack(packs.DEFAULT_PACK_ID)


def _legal_fields(pack_id: str | None = None) -> set[str]:
    """合法字段集合 = 当前 Pack 默认字段 + 数据库已有模板字段。"""
    pack = _get_pack_safe(pack_id)
    legal = {field.key for field in pack.defaultTemplate.fields}
    for template in store.list_templates():
        for field in template.get("fields") or []:
            if field.get("key"):
                legal.add(str(field["key"]))
    return legal


def _pack_scopes(pack_id: str | None = None) -> list[str]:
    return [scope.key for scope in _get_pack_safe(pack_id).scopes]


def _pack_field_specs(pack_id: str | None = None) -> dict[str, Any]:
    return {field.key: field for field in _get_pack_safe(pack_id).defaultTemplate.fields}


def _generic_fields(pack_id: str | None = None) -> set[str]:
    return {key for key, spec in _pack_field_specs(pack_id).items() if spec.generic}


def _opposing_signals(left: str, right: str) -> bool:
    """判断两条规则是否出现正反表述或不同比例/上限数值的互斥信号。"""
    if ((_ALLOW_RE.search(left) and _FORBID_RE.search(right))
            or (_FORBID_RE.search(left) and _ALLOW_RE.search(right))):
        return True
    left_ratios = set(_RATIO_RE.findall(left))
    right_ratios = set(_RATIO_RE.findall(right))
    if left_ratios and right_ratios and left_ratios != right_ratios:
        return True
    left_limits = set(_LIMIT_RE.findall(left))
    right_limits = set(_LIMIT_RE.findall(right))
    return bool(left_limits and right_limits and left_limits != right_limits)


def find_pack_conflicts(
    text: str,
    pack_id: str | None = None,
    fields: list[str] | None = None,
    exclude_id: str | None = None,
) -> list[dict[str, Any]]:
    """按 pack_id 隔离的冲突检测：复用 rule_history.find_conflicts，并补充同字段互斥信号。"""
    from . import rule_history

    pid = (pack_id or packs.DEFAULT_PACK_ID).strip() or packs.DEFAULT_PACK_ID
    pool = [
        rule for rule in store.list_rules(pack_id=pid, kind="all", status="active")
        if rule["id"] != exclude_id
    ]
    hits = rule_history.find_conflicts(text, pool)
    field_set = set(fields or [])
    for rule in pool:
        if not (field_set & set(rule.get("fields") or [])):
            continue
        if not _opposing_signals(text, str(rule.get("content") or "")):
            continue
        if any(item["ruleId"] == rule["id"] for item in hits):
            continue
        hits.append({
            "ruleId": rule["id"],
            "title": rule.get("title", ""),
            "similarity": round(rule_history._similarity(text, str(rule.get("content") or "")), 3),
            "kind": "suspected_conflict",
            "reason": "同字段存在互斥表述或不同比例/上限数值",
        })
    hits.sort(key=lambda item: item["similarity"], reverse=True)
    return hits


def seed_defaults() -> None:
    """按各 Pack 的 defaultExtractRules 注入内置抽取规则（幂等）。"""
    for pack in packs.list_packs():
        if not pack.defaultExtractRules:
            continue
        if store.list_rules(pack_id=pack.id, kind="extract"):
            continue
        scope = pack.scopes[0].key if pack.scopes else "general"
        for seed in pack.defaultExtractRules:
            store.create_rule({
                "packId": pack.id,
                "title": seed.title,
                "content": seed.content,
                "fields": seed.fields,
                "scope": scope,
                "status": "active",
                "source": {"type": "builtin", "note": "平台内置抽取规范，可停用"},
            })


def _sanitize(payload: dict[str, Any]) -> dict[str, Any]:
    content = str(payload.get("content") or "").strip()
    if len(content) < 4:
        raise PlatformError(400, "invalid_rule", "规则内容至少 4 个字")
    pack_id = str(payload.get("packId") or packs.DEFAULT_PACK_ID).strip() or packs.DEFAULT_PACK_ID
    legal = _legal_fields(pack_id)
    fields = [name for name in payload.get("fields") or [] if name in legal]
    status = str(payload.get("status") or "draft")
    if status not in ("draft", "active", "disabled"):
        status = "draft"
    kind = str(payload.get("kind") or "extract").strip() or "extract"
    severity = str(payload.get("severity") or "medium").strip() or "medium"
    if severity not in ("high", "medium", "low"):
        severity = "medium"
    scope = str(payload.get("scope") or "general")
    scopes = _pack_scopes(pack_id)
    if scopes and scope not in scopes:
        scope = scopes[0]
    check_config = payload.get("checkConfig")
    if check_config is not None and not isinstance(check_config, dict):
        raise PlatformError(400, "invalid_rule", "checkConfig 必须是对象")
    return {
        "packId": pack_id,
        "kind": kind,
        "severity": severity,
        "checkConfig": check_config,
        "title": str(payload.get("title") or content[:24]).strip(),
        "content": content,
        "scope": scope,
        "fields": fields,
        "source": payload.get("source") or {},
        "status": status,
        "priority": int(payload.get("priority") or 50),
    }


def create(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized = _sanitize(payload)
    conflicts = find_pack_conflicts(
        sanitized["content"], sanitized["packId"], sanitized["fields"]
    )
    # 疑似冲突时默认保持 draft，待人工确认，防止两条互斥规则同时生效
    if conflicts and sanitized["status"] == "active":
        sanitized["status"] = "draft"
    rule = store.create_rule(sanitized)
    return {**rule, "conflicts": conflicts}


def update(rule_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    from . import rule_history  # 延迟导入，避免与 rule_history 循环依赖

    existing = store.get_rule(rule_id)
    if not existing:
        raise PlatformError(404, "rule_not_found", "规则不存在")
    merged = _sanitize({**existing, **patch})
    conflicts = find_pack_conflicts(
        merged["content"], merged["packId"], merged["fields"], exclude_id=rule_id
    )
    if conflicts and merged["status"] == "active":
        merged["status"] = "draft"
    changed = [key for key in merged if merged.get(key) != existing.get(key)]
    updated = store.update_rule(rule_id, merged)
    # 只在确有变更且写库成功后才留快照：避免“无实质变更”刷版本号，
    # 也避免写库失败时留下一条不存在的变更记录。
    if changed and updated:
        rule_history.record_version(rule_id, existing, "变更字段：" + "、".join(changed))
    return {**(updated or {}), "conflicts": conflicts}


def delete(rule_id: str) -> None:
    if not store.delete_rule(rule_id):
        raise PlatformError(404, "rule_not_found", "规则不存在")


def import_text(
    text: str,
    scope: str,
    fields: list[str],
    source: dict[str, Any],
    pack_id: str | None = None,
) -> ImportResult:
    from . import rule_history  # 延迟导入，避免与 rule_history 循环依赖

    pid = (pack_id or packs.DEFAULT_PACK_ID).strip() or packs.DEFAULT_PACK_ID
    legal = _legal_fields(pid)
    fields = [name for name in (fields or []) if name in legal]
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text or "") if block.strip()]
    if len(blocks) < 2:
        blocks = [line.strip() for line in (text or "").splitlines() if len(line.strip()) >= 8]
    result = ImportResult()
    seen: set[str] = set()
    # 只在当前 pack 内取已有规则；本批次新入库的追加进这个列表，避免每条都重读重分词
    pool = store.list_rules(pack_id=pid, kind="all")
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
        for rule in pool:
            if not (set(fields) & set(rule.get("fields") or [])):
                continue
            if _opposing_signals(normalized, str(rule.get("content") or "")):
                if not any(item["ruleId"] == rule["id"] for item in conflicts):
                    conflicts.append({
                        "ruleId": rule["id"],
                        "title": rule.get("title", ""),
                        "similarity": round(rule_history._similarity(normalized, str(rule.get("content") or "")), 3),
                        "kind": "suspected_conflict",
                    })

        rule = store.create_rule({
            "packId": pid,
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


# ---------------------------------------------------------------------------
# 文档导入：LLM 拆条（#21）
# ---------------------------------------------------------------------------

SPLIT_SYSTEM_PROMPT = (
    "你是合同抽取规则整理助手。把用户给出的规范文档拆成一条条独立、可执行的抽取规则。\n"
    "要求：\n"
    "1. 每条规则只讲一件事，内容完整、脱离上下文也能理解。\n"
    "2. 尽量保留原文措辞，不要臆造文档里没有的要求。\n"
    "3. scope 只能从 general / procurement / service / lease 中选一个。\n"
    "4. fields 只能从给定字段列表里选，无关就给空数组。\n"
    "5. 只输出 JSON，不要解释："
    '{"candidates":[{"title":"短标题","content":"完整规则内容",'
    '"scope":"general","fields":["amount"],"confidence":0.9}]}。'
)

VALID_SCOPES = ("general", "procurement", "service", "lease")


def _fallback_split(text: str, source: dict[str, Any]) -> list[dict[str, Any]]:
    """LLM 不可用/解析失败时，按空行（再退回按行）切分成候选。"""
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text or "") if block.strip()]
    if len(blocks) < 2:
        blocks = [line.strip() for line in (text or "").splitlines() if len(line.strip()) >= 8]
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for block in blocks:
        content = re.sub(r"^\s*[（(]?\d+[)）.、]\s*", "", block).strip()
        if len(content) < 6 or content in seen:
            continue
        seen.add(content)
        candidates.append({
            "title": content[:24],
            "content": content,
            "scope": "general",
            "fields": [],
            "source": source,
            "confidence": 0.5,
        })
    return candidates


def _normalize_candidates(
    payload: Any, source: dict[str, Any], pack_id: str | None = None
) -> list[dict[str, Any]]:
    """把模型输出的 JSON 清洗成合法候选列表，丢弃缺 content 的项。"""
    if isinstance(payload, dict):
        raw = payload.get("candidates")
    else:
        raw = payload
    if not isinstance(raw, list):
        return []

    legal = _legal_fields(pack_id)
    scopes = _pack_scopes(pack_id) or VALID_SCOPES
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if len(content) < 6 or content in seen:
            continue
        seen.add(content)
        raw_fields = item.get("fields")
        fields = [name for name in raw_fields if name in legal] if isinstance(raw_fields, list) else []
        scope = str(item.get("scope") or "general")
        if scope not in scopes:
            scope = scopes[0]
        try:
            confidence = float(item.get("confidence", 0.8))
        except (TypeError, ValueError):
            confidence = 0.8
        confidence = max(0.0, min(1.0, confidence))
        candidates.append({
            "title": str(item.get("title") or content[:24]).strip(),
            "content": content,
            "scope": scope,
            "fields": fields,
            "source": source,
            "confidence": round(confidence, 2),
        })
    return candidates


def _parse_candidates_payload(content: str) -> Any:
    """解析模型输出中的候选数组，兼容重复的 ``candidates`` 键。

    本地小模型偶尔会把一条规则写成一个独立的 ``"candidates"`` 键，
    输出形如 ``{"candidates":[...],"candidates":[...]}``；标准 JSON 解析
    只保留最后一个，导致只拆出一条。这里按出现顺序把每个 ``candidates``
    数组各解析一次再合并，交由 ``_normalize_candidates`` 按内容去重。
    正常单键输出行为不变。
    """
    import json as _json
    from .extraction import parse_json_block

    raw = (content or "").strip()
    merged: list[Any] = []
    for match in re.finditer(r'"candidates"\s*:\s*', raw):
        try:
            value, _ = _json.JSONDecoder().raw_decode(raw[match.end():])
        except (ValueError, TypeError):
            continue
        if isinstance(value, list):
            merged.extend(value)
    if merged:
        return merged
    return parse_json_block(content)


def split_candidates(text: str, source: dict[str, Any] | None = None,
                     model_alias: str | None = None, llm: Any = None,
                     pack_id: str | None = None) -> dict[str, Any]:
    """把规范文档用 LLM 拆成规则候选，仅返回不入库。

    - llm 可注入（测试用 mock）；不传时按平台配置构建本地模型。
    - 模型不可用或输出无法解析时，降级按空行切分，保证接口永远有结果。
    - 返回的每条候选都带 source，满足验收“每条带来源”。
    """
    import json as _json

    text = (text or "").strip()
    if not text:
        raise PlatformError(400, "invalid_text", "文档内容不能为空")
    source = source or {"type": "import", "note": "文档导入"}
    source = {**source, "type": source.get("type") or "import"}

    # 模型客户端：优先用注入的，否则按平台配置构建
    client = llm
    if client is None:
        from .config import CONFIG, resolve_model
        from .llm import build_llm
        client = build_llm(resolve_model(model_alias), int(CONFIG["maxTokens"]))

    pack = _get_pack_safe(pack_id)
    scopes = [scope.key for scope in pack.scopes] or list(VALID_SCOPES)
    split_prompt = SPLIT_SYSTEM_PROMPT.replace(
        "general / procurement / service / lease", " / ".join(scopes)
    )
    field_labels = list(_legal_fields(pack.id))
    prompt = (
        f"{split_prompt}\n\n"
        f"字段列表：{', '.join(field_labels)}\n\n"
        f"规范文档：\n<text>\n{text}\n</text>"
    )
    from langchain_core.messages import HumanMessage, SystemMessage
    messages = [SystemMessage(split_prompt), HumanMessage(prompt)]

    try:
        from .extraction import parse_json_block
        try:
            message = client.bind(response_format={"type": "json_object"}).invoke(messages)
        except Exception:
            message = client.invoke(messages)
        content = message.content if isinstance(message.content, str) else str(message.content)
        candidates = _normalize_candidates(
            _parse_candidates_payload(content), source, pack_id=pack.id
        )
        if not candidates:
            return {"candidates": _fallback_split(text, source), "method": "fallback",
                    "warning": "模型未拆出有效规则，已按段落切分"}
        return {"candidates": candidates, "method": "llm"}
    except Exception as exc:  # noqa: BLE001 - 模型异常一律降级，不能让导入失败
        return {
            "candidates": _fallback_split(text, source),
            "method": "fallback",
            "warning": f"拆条模型不可用，已按段落切分：{type(exc).__name__} {str(exc)[:80]}",
        }


def _custom_field_labels() -> dict[str, set[str]]:
    """按字段 key 收集模板里的自定义标签，供规则检索词扩展使用。"""
    labels: dict[str, set[str]] = {}
    for template in store.list_templates():
        for field in template.get("fields") or []:
            key, label = field.get("key"), field.get("label")
            if key and label and label != FIELD_LABELS.get(key):
                labels.setdefault(key, set()).add(str(label))
    return labels


# 主体/标题类词几乎出现在每条合同条款里，检索区分度低，单独降权
_GENERIC_FIELDS = {"party_a", "party_b", "contract_title"}


def _rule_terms(
    rule: dict[str, Any],
    custom_labels: dict[str, set[str]],
    pack_id: str | None = None,
) -> tuple[list[str], set[str], set[str]]:
    """返回规则的检索语料、条款关键词集合与主体关键词集合。"""
    specs = _pack_field_specs(pack_id)
    generic_fields = _generic_fields(pack_id)
    terms = tokenize(f"{rule['title']} {rule['content']}")
    strong: set[str] = set()
    generic: set[str] = set()
    for key in rule.get("fields") or []:
        spec = specs.get(key)
        if spec is not None:
            words = [str(word) for word in spec.keywords]
            words.append(spec.label)
        else:
            words = [str(word) for word in FIELD_KEYWORDS.get(key, ())]
            if key in FIELD_LABELS:
                words.append(FIELD_LABELS[key])
        words.extend(custom_labels.get(key, ()))
        target = generic if key in generic_fields else strong
        for word in words:
            # 关键词与正文/查询统一使用 tokenize 的 bigram 粒度，保证 query_set & strong 可命中
            term_list = tokenize(word)
            target.update(term_list)
            terms.extend(term_list)
    return terms, strong, generic


def search(text: str, scope: str | None = None, fields: list[str] | None = None,
           limit: int = 8, pack_id: str | None = None,
           kind: str = "extract") -> list[dict[str, Any]]:
    pid = (pack_id or packs.DEFAULT_PACK_ID).strip() or packs.DEFAULT_PACK_ID
    pool = [rule for rule in store.list_rules(
        scope=scope, status="active", pack_id=pid, kind=kind
    )]
    if not pool:
        return []
    query = tokenize(text)
    if not query:
        return []

    query_set = set(query)
    custom_labels = _custom_field_labels()
    indexed = [(rule, *_rule_terms(rule, custom_labels, pid)) for rule in pool]
    corpus = [terms for _rule, terms, _strong, _generic in indexed]
    # BM25Plus 带 delta 平滑：小规则库下 IDF 不会退化，分数保留长度与词频区分度
    bm25 = BM25Plus(corpus, delta=1.0)
    scores = bm25.get_scores(query)
    field_set = set(fields or [])
    ranked = []
    for (rule, terms, strong, generic), score in zip(indexed, scores):
        # 无实质词命中则直接过滤无关规则；条款关键词为强信号，主体词降权
        if not (query_set & set(terms)):
            continue
        keyword_hits = len(query_set & strong)
        generic_hits = len(query_set & generic)
        bonus = 0.6 if field_set & set(rule.get("fields") or []) else 0.0
        weighted = (float(score) + keyword_hits * 1.5 + generic_hits * 0.5
                    + bonus + int(rule.get("priority") or 50) / 1000)
        ranked.append((weighted, rule))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [{**rule, "score": round(score, 3)} for score, rule in ranked[:limit]]
