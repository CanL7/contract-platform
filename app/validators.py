"""声明式确定性校验引擎：代码 100% 强制执行、0 幻觉。

服务于任意场景包（packs/contract、packs/demo 及未来新场景）中
kind == "deterministic" 的核查规则，统一产出 app.packs.CheckResult。

设计原则：
- 零业务硬编码：所有判断来自 rule.config 声明的原语与参数，不出现合同字段名的特殊分支。
- 宁可待确认，绝不误报：跨条款引用、多口径、无法可靠拆解的算式一律 unsure。
- 单条隔离：任何非法配置/异常只让该规则落为 error 或 skip，绝不拖垮整次核查。
- 缺失判定红线：只有本模块产出 status="missing"；解析范围不完整时降级 unsure。
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

from .packs import CheckResult, CheckRuleSpec

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

_PLACEHOLDERS = {"", "未提及", "不详", "无", "N/A", "n/a", "暂无", "-", "—"}
_CROSS_REF_RE = re.compile(
    r"(?:第\s*[0-9０-９一二三四五六七八九十]+\s*(?:\.[0-9]+)*\s*条"
    r"|按\s*第\s*[0-9一二三四五六七八九十]+"
    r"|详见?\s*(?:附件|第\s*[0-9一二三四五六七八九十]+)"
    r"|以\s*[^，。；]{0,20}\s*为准"
    r"|按\s*[^，。；]{0,20}\s*(?:约定|比例|公式|计算))"
)
_NEGATION_WORDS = (
    "不得", "禁止", "严禁", "不可", "不应", "不允许", "不准", "勿",
    "无", "未", "非", "排除", "不适用", "不约定", "不设置", "不含有", "不体现",
    "无效", "不成立", "不予", "拒绝", "不得约定",
)
_ABSOLUTE_DATE_RE = re.compile(
    r"(?<!\d)(?P<y>(?:19|20)\d{2})\s*[年\-/.]\s*(?P<m>\d{1,2})\s*[月\-/.]\s*(?P<d>\d{1,2})\s*日?"
)
_RELATIVE_DATE_RE = re.compile(
    r"(?:签署|签订|生效|交付|验收|收到|付款|起始|届满)?\s*(?:后|之日起|后\s*\d+|内)"
    r"\s*\d*\s*(?:个)?\s*(?:工作日|自然日|日|天|月|年)"
    r"|(?:签字|盖章|签署|生效)之日起"
)
_CN_DIGITS = {
    "零": 0, "〇": 0, "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5,
    "陆": 6, "柒": 7, "捌": 8, "玖": 9,
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "两": 2,
}
_CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
_CN_BIG_UNITS = {"万": 10000, "亿": 100000000}
_CN_DIGIT_CHARS = "".join(_CN_DIGITS)
_CN_INT_CHARS = _CN_DIGIT_CHARS + "".join(_CN_UNITS) + "".join(_CN_BIG_UNITS)
_CN_AMOUNT_RE = re.compile(
    r"(?:人民币|RMB|CNY)?\s*(?P<int>[" + _CN_INT_CHARS + r"]+)"
    r"(?:元|圆)"
    r"(?:(?P<jiao>[" + _CN_DIGIT_CHARS + r"])角)?"
    r"(?:(?P<fen>[" + _CN_DIGIT_CHARS + r"])分)?\s*(?:整|正)?"
)
_ARABIC_AMOUNT_RE = re.compile(
    r"(?:(?P<cur>[¥￥]|RMB|CNY|人民币)\s*)?"
    r"(?P<num>[0-9][0-9,]*(?:\.[0-9]+)?)\s*"
    r"(?P<unit>万元|万|元|圆)?"
)
_TAX_INCLUDED_RE = re.compile(r"含税|价税合计|税后")
_TAX_EXCLUDED_RE = re.compile(r"不含税|未含税|税前|不含增值税")
_UNSURE_SUM_RE = re.compile(r"累计付至|付至|据实结算|按实结算|暂估价|暂定|以实际|按实际|据实|另行确定|待定")
_PERCENT_RE = re.compile(r"\d+(?:\.\d+)?\s*%|百分之[0-9一二三四五六七八九十]+")


def _as_dict(rule: CheckRuleSpec | dict[str, Any]) -> dict[str, Any]:
    if isinstance(rule, CheckRuleSpec):
        return rule.model_dump()
    if isinstance(rule, dict):
        return rule
    raise TypeError(f"规则必须是 CheckRuleSpec 或 dict，收到 {type(rule).__name__}")


def _field_entry(fields: dict[str, Any], key: str) -> tuple[str, dict[str, Any]]:
    """统一字段形态：{key: {label,value,quote,page,...}} / str / list。"""
    raw = fields.get(key)
    if raw is None:
        return "", {}
    if isinstance(raw, dict):
        val = raw.get("value")
        text = "" if val is None else str(val).strip()
        return text, raw
    if isinstance(raw, (list, tuple)):
        parts = []
        for item in raw:
            if isinstance(item, dict):
                parts.append(str(item.get("value") or "").strip())
            elif item is not None:
                parts.append(str(item).strip())
        return "；".join(p for p in parts if p), {}
    return str(raw).strip(), {}


def _field_texts(fields: dict[str, Any], key: str) -> list[str]:
    """取字段的全部取值文本（多值字段按分号/换行拆开）。"""
    text, _ = _field_entry(fields, key)
    if not text:
        return []
    return [part.strip() for part in re.split(r"[；;\n]+", text) if part.strip()]


def _make_result(
    rule: dict[str, Any],
    status: str,
    message: str,
    *,
    suggestion: str = "",
    evidence: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> CheckResult:
    rule_id = str(rule.get("id") or "")
    entry = evidence or {}
    quote = str(entry.get("quote") or "")
    page = entry.get("page")
    if not isinstance(page, int):
        page = None
    return CheckResult(
        id=rule_id,
        ruleId=rule_id or None,
        ruleTitle=str(rule.get("title") or ""),
        kind="deterministic",
        status=status,  # type: ignore[arg-type]
        severity=str(rule.get("severity") or "medium"),  # type: ignore[arg-type]
        message=message,
        suggestion=suggestion,
        evidence={
            "quote": quote,
            "page": page,
            "offsetStart": entry.get("offsetStart"),
            "offsetEnd": entry.get("offsetEnd"),
            "verified": bool(entry.get("verified", False)),
        },
        meta=meta or {},
    )


def _downgrade(status: str, message: str, incomplete_scope: bool) -> tuple[str, str]:
    """解析范围不完整时，把确定结论降级为待确认，避免误判。"""
    if incomplete_scope and status in {"pass", "missing", "fail", "warn"}:
        return "unsure", f"解析范围不完整（{message}），请人工复核"
    return status, message


def _cn_int_to_number(text: str) -> int | None:
    """中文大写/小写整数转阿拉伯数字，支持万/亿分节与「万亿」连续大单位升位。"""
    if not text:
        return 0
    total = 0       # 已归并的高位（亿及以上）
    section = 0     # 当前 4 位分节（万以内）
    current = 0     # 待归并的数字
    last_big = 0    # 上一个大单位，用于识别「万亿」等连续大单位
    for ch in text:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            section += (current or 1) * _CN_UNITS[ch]
            current = 0
        elif ch in _CN_BIG_UNITS:
            big = _CN_BIG_UNITS[ch]
            section += current
            if section == 0 and last_big and big > last_big:
                # 「万亿」这类连续大单位：低位分节已归 total，直接升位
                total *= big
            else:
                total += section * big
                section = 0
            current = 0
            last_big = big
        else:
            return None
    return total + section + current


def _parse_money_amounts(text: str) -> list[tuple[float, str]]:
    """提取 (金额[元], 口径标签)。口径：含税 / 不含税 / 空。"""
    if not text or _CROSS_REF_RE.search(text):
        return []
    items: list[tuple[float, str]] = []

    def _tax_tag(window: str) -> str:
        has_in = bool(_TAX_INCLUDED_RE.search(window))
        has_ex = bool(_TAX_EXCLUDED_RE.search(window))
        if has_in and has_ex:
            return "多口径"
        if has_in:
            return "含税"
        if has_ex:
            return "不含税"
        return ""

    # 1) 人民币大写（优先，匹配后从文本中移除，避免与括号里的阿拉伯数字重复计数）
    for match in _CN_AMOUNT_RE.finditer(text):
        int_part = _cn_int_to_number(match.group("int"))
        if int_part is None:
            continue
        amount = float(int_part)
        jiao = match.group("jiao")
        fen = match.group("fen")
        if jiao:
            amount += _CN_DIGITS[jiao] / 10
        if fen:
            amount += _CN_DIGITS[fen] / 100
        items.append((amount, _tax_tag(text[max(0, match.start() - 12):match.end() + 6])))
    cleaned = _CN_AMOUNT_RE.sub(" ", text)

    # 2) 阿拉伯数字（必须带币种符号或单位，避免把条款号当金额）
    for match in _ARABIC_AMOUNT_RE.finditer(cleaned):
        num = match.group("num")
        unit = match.group("unit") or ""
        cur = match.group("cur") or ""
        if not unit and not cur:
            continue
        try:
            value = float(num.replace(",", ""))
        except ValueError:
            continue
        if unit in {"万元", "万"}:
            value *= 10000
        items.append((value, _tax_tag(cleaned[max(0, match.start() - 12):match.end() + 6])))
    return items


def _has_cross_ref(*texts: str) -> bool:
    return any(_CROSS_REF_RE.search(t or "") for t in texts)


def _parsed_absolute_dates(text: str) -> list[tuple[date, str]]:
    found: list[tuple[date, str]] = []
    for match in _ABSOLUTE_DATE_RE.finditer(text or ""):
        try:
            d = date(int(match.group("y")), int(match.group("m")), int(match.group("d")))
        except ValueError:
            continue
        found.append((d, match.group(0).strip()))
    return found


def _check_applies_when(config: dict[str, Any], fields: dict[str, Any]) -> tuple[bool, str]:
    """返回 (是否生效, 跳过原因)。条件不满足一律 skip，不误报失败或缺失。"""
    when = config.get("appliesWhen")
    if not when:
        return True, ""
    if not isinstance(when, dict):
        return False, "appliesWhen 配置格式非法，已跳过"

    scope = when.get("scope")
    if scope is not None:
        allowed = [scope] if isinstance(scope, str) else list(scope)
        current = fields.get("__scope__") or fields.get("_scope")
        if current and str(current) not in {str(x) for x in allowed}:
            return False, f"业务范围 {current} 不在适用范围内（{', '.join(map(str, allowed))}）"

    field_present = when.get("fieldPresent")
    if field_present is not None:
        keys = [field_present] if isinstance(field_present, str) else list(field_present)
        missing_keys = [k for k in keys if not _field_entry(fields, str(k))[0]]
        if missing_keys:
            return False, f"前置字段未抽出：{', '.join(missing_keys)}"

    amount_key = str(config.get("amountField") or "amount")
    amounts: list[float] = []
    for candidate in (amount_key, "total_amount", "amount"):
        text, _ = _field_entry(fields, candidate)
        amounts = [v for v, _ in _parse_money_amounts(text)]
        if amounts:
            break

    minimum = when.get("minAmount")
    maximum = when.get("maxAmount")
    if minimum is not None or maximum is not None:
        if not amounts:
            return False, "未抽出可解析的主金额，无法判定阈值条件"
        value = amounts[0]
        if minimum is not None and value < float(minimum):
            return False, f"主金额 {value:,.2f} 低于下限 {float(minimum):,.2f}"
        if maximum is not None and value > float(maximum):
            return False, f"主金额 {value:,.2f} 高于上限 {float(maximum):,.2f}"
    return True, ""


# ---------------------------------------------------------------------------
# 6 种声明式原语
# ---------------------------------------------------------------------------

def _prim_required_fields(
    rule: dict[str, Any], fields: dict[str, Any], full_text: str, incomplete_scope: bool
) -> CheckResult:
    keys = rule["config"].get("fields") or []
    if not isinstance(keys, list) or not keys:
        return _make_result(rule, "error", "required_fields 缺少有效的 fields 配置")
    labels = {str(k): (_field_entry(fields, str(k))[1].get("label") or str(k)) for k in keys}
    missing = [str(k) for k in keys if not _field_entry(fields, str(k))[0]]
    if missing:
        names = "、".join(labels[k] for k in missing)
        status, message = _downgrade(
            "missing", f"必填要素缺失：{names}", incomplete_scope
        )
    else:
        status, message = _downgrade("pass", "核心必填要素齐全", incomplete_scope)
    return _make_result(
        rule,
        status,
        message,
        suggestion="请补充缺失要素或人工确认原文是否确实未约定" if status != "pass" else "",
        meta={"fields": [str(k) for k in keys], "missing": missing},
    )


def _prim_regex_format(
    rule: dict[str, Any], fields: dict[str, Any], full_text: str, incomplete_scope: bool
) -> CheckResult:
    config = rule["config"]
    key = str(config.get("field") or "")
    pattern = str(config.get("pattern") or "")
    if not key:
        return _make_result(rule, "error", "regex_format 缺少 field 配置")
    if not pattern:
        return _make_result(rule, "error", "regex_format 缺少 pattern 配置")
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        return _make_result(rule, "error", f"regex_format 正则非法：{exc}")
    text, entry = _field_entry(fields, key)
    if not text:
        return _make_result(rule, "skip", f"字段「{key}」未抽出，跳过格式校验（由必填规则负责）")
    if compiled.search(text):
        return _make_result(rule, "pass", f"字段「{key}」格式符合规范", evidence=entry)
    message = str(config.get("message") or f"字段「{key}」取值格式与预期不一致：{text[:80]}")
    status, message = _downgrade("warn", message, incomplete_scope)
    return _make_result(
        rule,
        status,
        message,
        suggestion="请人工核对原文写法，勿直接按格式猜测改写",
        evidence=entry,
        meta={"field": key, "value": text[:200]},
    )


def _prim_money_consistency(
    rule: dict[str, Any], fields: dict[str, Any], full_text: str, incomplete_scope: bool
) -> CheckResult:
    config = rule["config"]
    key = str(config.get("field") or "amount")
    text, entry = _field_entry(fields, key)
    if not text:
        return _make_result(rule, "skip", f"金额字段「{key}」未抽出，跳过一致性校验")
    if _has_cross_ref(text):
        return _make_result(
            rule,
            "unsure",
            "金额条款含跨条款引用，无法可靠拆解比对，请人工复核",
            suggestion="核对被引条款的金额与口径后再判定",
            evidence=entry,
            meta={"reason": "cross_reference"},
        )
    items = _parse_money_amounts(text)
    if not items:
        return _make_result(rule, "skip", "未解析到可比较的金额数值", evidence=entry)
    tags = {tag for _, tag in items if tag}
    if "多口径" in tags or len(tags) > 1:
        return _make_result(
            rule,
            "unsure",
            "同一条款出现含税/不含税等不同口径金额，不作不一致判定，请人工核对",
            suggestion="分别按含税口径与不含税口径核对，勿直接判错",
            evidence=entry,
            meta={"amounts": [v for v, _ in items], "tags": sorted(tags)},
        )
    values = [v for v, _ in items]
    unique = sorted({round(v, 2) for v in values})
    if len(unique) <= 1:
        return _make_result(rule, "pass", "金额数值一致", evidence=entry, meta={"amounts": unique})
    status, message = _downgrade(
        "fail",
        "金额数值不一致：" + "、".join(f"{v:,.2f} 元" for v in unique),
        incomplete_scope,
    )
    return _make_result(
        rule,
        status,
        message,
        suggestion="逐字核对大小写金额与币种，确认是否为同一笔款项",
        evidence=entry,
        meta={"amounts": unique},
    )


def _prim_sum_compare(
    rule: dict[str, Any], fields: dict[str, Any], full_text: str, incomplete_scope: bool
) -> CheckResult:
    config = rule["config"]
    total_key = str(config.get("totalField") or "amount")
    parts_key = str(config.get("partsField") or "payment")
    try:
        tolerance = float(config.get("tolerance", 0.01))
    except (TypeError, ValueError):
        return _make_result(rule, "error", "sum_compare 的 tolerance 配置非法")
    total_text, total_entry = _field_entry(fields, total_key)
    parts_text, parts_entry = _field_entry(fields, parts_key)
    if not total_text or not parts_text:
        return _make_result(
            rule, "skip", f"总额字段「{total_key}」或分期字段「{parts_key}」未抽出，跳过合计比对"
        )
    if _has_cross_ref(total_text, parts_text):
        return _make_result(
            rule,
            "unsure",
            "合计比对涉及跨条款引用，无法可靠求和，请人工复核",
            suggestion="按被引条款逐项核算后再判定",
            evidence=total_entry or parts_entry,
            meta={"reason": "cross_reference"},
        )
    if _UNSURE_SUM_RE.search(parts_text) or _UNSURE_SUM_RE.search(total_text):
        return _make_result(
            rule,
            "unsure",
            "分期含「累计付至/据实结算/暂估价」等无法直接求和的表述，不作不一致判定",
            suggestion="请人工按实际结算口径逐期核算",
            evidence=parts_entry,
            meta={"reason": "non_additive"},
        )
    part_lines = _field_texts(fields, parts_key)
    total_items = _parse_money_amounts(total_text)
    if not total_items:
        return _make_result(rule, "unsure", "总额无法解析为确定金额，请人工核对", evidence=total_entry)
    total = total_items[0][0]

    # 纯百分比分期（且无具体金额）：不能假定总额基数直接相加
    part_tags: set[str] = set()
    part_values: list[float] = []
    has_percent = False
    for line in part_lines:
        parsed = _parse_money_amounts(line)
        if _PERCENT_RE.search(line) and not parsed:
            has_percent = True
            continue
        for value, tag in parsed:
            part_values.append(value)
            if tag:
                part_tags.add(tag)
    if "多口径" in part_tags or len(part_tags) > 1:
        return _make_result(
            rule,
            "unsure",
            "分期条款混用含税/不含税口径，不作不一致判定",
            evidence=parts_entry,
            meta={"reason": "mixed_tax"},
        )
    if has_percent and not part_values:
        return _make_result(
            rule,
            "unsure",
            "分期仅给出百分比，未给出明确金额基数，无法直接求和",
            suggestion="请人工按合同约定的计费基数核算各期金额",
            evidence=parts_entry,
            meta={"reason": "percent_only"},
        )
    if not part_values:
        return _make_result(rule, "skip", "未从分期字段解析出金额", evidence=parts_entry)
    if has_percent:
        return _make_result(
            rule,
            "unsure",
            "分期同时含比例与金额，无法可靠拆解求和",
            evidence=parts_entry,
            meta={"reason": "percent_and_amount"},
        )
    paid = sum(part_values)
    diff = abs(paid - total)
    allowed = max(abs(total) * tolerance, tolerance)
    if diff <= allowed:
        return _make_result(
            rule,
            "pass",
            f"分期合计 {paid:,.2f} 元与总额 {total:,.2f} 元一致（容差 {allowed:,.2f} 元）",
            evidence=total_entry or parts_entry,
            meta={"total": total, "partsSum": paid, "diff": diff},
        )
    status, message = _downgrade(
        "fail",
        f"分期合计 {paid:,.2f} 元与总额 {total:,.2f} 元相差 {diff:,.2f} 元",
        incomplete_scope,
    )
    return _make_result(
        rule,
        status,
        message,
        suggestion="逐期核对金额与是否遗漏质保金/尾款，确认是否确实不一致",
        evidence=total_entry or parts_entry,
        meta={"total": total, "partsSum": paid, "diff": diff},
    )


def _prim_date_order(
    rule: dict[str, Any], fields: dict[str, Any], full_text: str, incomplete_scope: bool
) -> CheckResult:
    config = rule["config"]
    key = str(config.get("field") or "")
    if not key:
        return _make_result(rule, "error", "date_order 缺少 field 配置")
    text, entry = _field_entry(fields, key)
    if not text:
        return _make_result(rule, "skip", f"日期字段「{key}」未抽出，跳过顺序校验")
    if _has_cross_ref(text):
        return _make_result(rule, "unsure", "日期条款含跨条款引用，请人工核对起止时间", evidence=entry)
    dates = _parsed_absolute_dates(text)
    if len(dates) < 2:
        if _RELATIVE_DATE_RE.search(text):
            return _make_result(
                rule, "skip", "期限以相对表述为主（如签署后若干工作日），不做绝对日期顺序判定", evidence=entry
            )
        return _make_result(rule, "skip", "绝对日期不足两个，无法校验起止顺序", evidence=entry)
    first, second = dates[0], dates[1]
    if first[0] <= second[0]:
        return _make_result(
            rule, "pass", f"起止日期顺序正常：{first[1]} → {second[1]}", evidence=entry
        )
    status, message = _downgrade(
        "fail", f"起始日期 {first[1]} 晚于结束日期 {second[1]}", incomplete_scope
    )
    return _make_result(
        rule,
        status,
        message,
        suggestion="核对原文起止日期是否填写颠倒，或是否为不同阶段的独立期限",
        evidence=entry,
        meta={"dates": [d[1] for d in dates]},
    )


def _protected_by_negation(text: str, start: int, end: int) -> bool:
    """禁用词前后有否定词保护时，不判违规（如「不得约定最终解释权归甲方」）。"""
    before = text[max(0, start - 12):start]
    after = text[end:end + 8]
    return any(word in before or word in after for word in _NEGATION_WORDS)


def _prim_keyword_rule(
    rule: dict[str, Any], fields: dict[str, Any], full_text: str, incomplete_scope: bool
) -> CheckResult:
    config = rule["config"]
    must_include = config.get("mustInclude") or []
    forbid = config.get("forbid") or []
    if isinstance(must_include, str):
        must_include = [must_include]
    if isinstance(forbid, str):
        forbid = [forbid]
    if not isinstance(must_include, list) or not isinstance(forbid, list):
        return _make_result(rule, "error", "keyword_rule 的 mustInclude/forbid 配置必须是列表或字符串")
    if not must_include and not forbid:
        return _make_result(rule, "error", "keyword_rule 未配置 mustInclude 或 forbid")
    text = full_text or ""
    if not text:
        return _make_result(rule, "skip", "未提供正文 full_text，跳过关键词扫描")

    missing = [str(w) for w in must_include if str(w) and str(w) not in text]
    hits: list[dict[str, str]] = []
    for word in forbid:
        needle = str(word)
        if not needle:
            continue
        for match in re.finditer(re.escape(needle), text):
            if _protected_by_negation(text, match.start(), match.end()):
                continue
            hits.append({"word": needle, "quote": text[max(0, match.start() - 20):match.end() + 20]})
            break

    if missing and hits:
        status, message = _downgrade(
            "fail",
            "缺少必含表述：" + "、".join(missing) + "；命中禁用表述：" + "、".join(h["word"] for h in hits),
            incomplete_scope,
        )
    elif missing:
        status, message = _downgrade("fail", "缺少必含表述：" + "、".join(missing), incomplete_scope)
    elif hits:
        status, message = _downgrade(
            "fail", "命中禁用表述：" + "、".join(h["word"] for h in hits), incomplete_scope
        )
    else:
        return _make_result(rule, "pass", "关键词规则校验通过")
    evidence = {"quote": hits[0]["quote"]} if hits else {}
    return _make_result(
        rule,
        status,
        message,
        suggestion="请结合上下文核对否定语义后再确认是否修改条款",
        evidence=evidence,
        meta={"missing": missing, "forbidHits": [h["word"] for h in hits]},
    )


_PRIMITIVES = {
    "required_fields": _prim_required_fields,
    "regex_format": _prim_regex_format,
    "money_consistency": _prim_money_consistency,
    "sum_compare": _prim_sum_compare,
    "date_order": _prim_date_order,
    "keyword_rule": _prim_keyword_rule,
}


# ---------------------------------------------------------------------------
# 对外接口（供 R3-3B 编排层直接调用）
# ---------------------------------------------------------------------------

def run_deterministic_rule(
    rule: CheckRuleSpec | dict[str, Any],
    fields: dict[str, Any],
    full_text: str = "",
    *,
    incomplete_scope: bool = False,
) -> CheckResult:
    """执行单条确定性规则；任何异常都隔离为 status='error' 的 CheckResult。"""
    try:
        spec = _as_dict(rule)
        config = spec.get("config")
        if not isinstance(config, dict):
            return _make_result(spec, "error", "规则 config 必须是对象")
        primitive = str(config.get("type") or "")
        handler = _PRIMITIVES.get(primitive)
        if handler is None:
            return _make_result(spec, "error", f"不支持的确定性原语：{primitive or '(空)'}")
        applies, reason = _check_applies_when(config, fields or {})
        if not applies:
            return _make_result(spec, "skip", f"未满足适用条件，已跳过：{reason}", meta={"appliesWhen": True})
        return handler(spec, fields or {}, full_text or "", incomplete_scope)
    except Exception as exc:  # noqa: BLE001 - 单条规则隔离，绝不拖垮整次核查
        try:
            spec = _as_dict(rule)
        except Exception:  # noqa: BLE001
            return CheckResult(
                ruleTitle="非法规则",
                kind="deterministic",
                status="error",
                message=f"规则对象无法解析：{type(exc).__name__} {str(exc)[:160]}",
            )
        return _make_result(spec, "error", f"规则执行异常：{type(exc).__name__} {str(exc)[:160]}")


def run_deterministic_rules(
    rules: list[CheckRuleSpec | dict[str, Any]],
    fields: dict[str, Any],
    full_text: str = "",
    *,
    incomplete_scope: bool = False,
) -> list[CheckResult]:
    """批量执行确定性规则；空规则列表返回 []，单条异常互不影响。"""
    if not rules:
        return []
    return [
        run_deterministic_rule(rule, fields, full_text, incomplete_scope=incomplete_scope)
        for rule in rules
    ]
