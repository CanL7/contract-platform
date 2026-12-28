"""清洗版合同审查知识库：加载、切片、BM25 检索。

目录约定（仓库根 knowledge_base/）：
    01_审查规则与核心法条/                  核心库，审查必挂（原生底线）
    02_官方标准示范合同库/01_默认推荐导入/   示范基准，默认可用
    03_实务案例合同库/                      实务参考，按需

设计要点：
- 只扫描白名单目录；.quality_fix/、原始 01~04、说明/提示词文档一律不读。
- 按 Markdown 标题分块，标题并入检索文本，命中更准。
- BM25 打分 + 核心库加权 + 业务分类加权：体现「原生底线优先于自定义规则」。
- 同一文档最多取 N 块，避免长文档霸占全部结果。
- 知识库缺失或为空时返回 []，绝不让审查主流程报错。
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from rank_bm25 import BM25Okapi

try:
    from .config import BASE
    from .packs import get_pack
except ImportError:  # 脱离仓库单独跑测试时
    BASE = Path(__file__).resolve().parent.parent

    def get_pack(pack_id=None):  # type: ignore[no-redef]
        raise RuntimeError("packs 模块不可用")


# 可用环境变量 REVIEW_KB_DIR 覆盖，便于本地没拷全库时测试
KB_ROOT = Path(os.environ.get("REVIEW_KB_DIR") or (BASE / "knowledge_base")).resolve()

# 默认知识库目录名：pack.knowledgeBase.root 相对于仓库根解析。
_DEFAULT_KB_DIR = "knowledge_base"

# 默认白名单：(相对目录, 类别)。示范库只进「默认推荐导入」，银行/历史版按需另配。
_CORE = "01_审查规则与核心法条"
_TEMPLATE = "02_官方标准示范合同库/01_默认推荐导入"
_CASE = "03_实务案例合同库"
_DEFAULT_ALLOWED = ((_CORE, "core"), (_TEMPLATE, "template"), (_CASE, "case"))

# 默认权重：核心库是原生底线，权重最高；示范/案例只是参考
_DEFAULT_KIND_WEIGHT = {"core": 0.35, "template": 0.08, "case": 0.0}

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*?)\s*#*$")
_RULE_RE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")

# 默认分类词（合同场景），供无 pack 配置时向后兼容
_DEFAULT_CATEGORY_HINTS = {
    "建设工程": ("工程", "施工", "建设", "装修", "承包", "监理", "混凝土", "竣工"),
    "生活消费": ("租赁", "租房", "房屋", "商品房", "二手车", "健身", "养老", "旅游"),
    "生产经营": ("采购", "买卖", "服务", "数据", "直播", "运输", "劳动", "承揽", "保管"),
    "农资农业": ("农业", "农机", "种子", "肥料", "土地", "养殖", "农产品", "农药"),
    "其他": ("专利", "借款", "中介", "出版", "委托", "贷款", "抵押"),
}

# 默认无参调用（retrieve()/stats()）走的包 id；对应 contract 场景包。
_DEFAULT_PACK_ID = "contract"


def _tokenize(text: str) -> list[str]:
    """与 app/rules.py 的 tokenize 同款：英文/数字整词 + 中文二元组。"""
    tokens: list[str] = []
    for match in _TOKEN_RE.findall((text or "").lower()):
        if match[0].isascii() or len(match) == 1:
            tokens.append(match)
        else:
            tokens.extend(match[i:i + 2] for i in range(len(match) - 1))
    return tokens


def _detect_category(text: str, category_hints: dict[str, tuple[str, ...]] | None = None) -> str | None:
    hints = category_hints if category_hints is not None else _DEFAULT_CATEGORY_HINTS
    scores = {name: sum(text.count(k) for k in keys) for name, keys in hints.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 2 else None


def _split_oversize_body(body: str, budget: int) -> tuple[str, str]:
    """把超预算正文按句/行切成「本块」+「续接余量」，续接部分交给下一块，绝不丢尾字。

    优先在句末标点（。！？；）后断开，其次在行尾断开；实在找不到断点才按预算硬切，
    但仍保留余量续接。返回 (本块文本, 剩余文本)。
    """
    if len(body) <= budget:
        return body, ""
    head = body[:budget]
    cut = -1
    for punct in ("。", "！", "？", "；"):
        idx = head.rfind(punct)
        if idx > cut:
            cut = idx
    if cut == -1:
        cut = head.rfind("\n")
    if cut <= 0:
        # 没有可用的断点：cut == -1 表示整段无标点/换行；cut == 0 表示断点落在
        # 首字符（切在这里只会产生单字碎片）。两种情况都按预算硬切，剩余交给
        # 下一块续接，绝不丢尾字。
        return body[:budget], body[budget:]
    cut += 1  # 断点标点保留在本块
    return body[:cut], body[cut:]


def _chunk_markdown(
    text: str,
    rel: str,
    kind: str,
    category: str,
    max_chars: int = 900,
    category_hints: dict[str, tuple[str, ...]] | None = None,
) -> list[dict[str, str]]:
    """按标题切片：标题写进来源标签，正文超预算时按句续接到下一块，不丢尾字。"""
    chunks: list[dict[str, str]] = []
    title = Path(rel).stem
    heading = ""
    buf: list[str] = []
    carry: str = ""  # 上一块超预算未收下的续接正文
    heading_seen: dict[str, int] = {}

    def make_chunk(body: str, label: str) -> None:
        n = heading_seen.get(label, 0) + 1
        heading_seen[label] = n
        source = f"{rel}#{label}" + (f"({n})" if n > 1 else "")
        prefix = f"{title} {heading}".strip()
        if len(prefix) > max_chars // 3:
            prefix = prefix[: max_chars // 3]
        body_budget = max(max_chars - len(prefix) - 1, 1)
        body, rest = _split_oversize_body(body, body_budget)
        chunks.append({
            "source": source,
            "content": f"{prefix}\n{body}".strip(),
            "kind": kind,
            "category": category,
            "doc": rel,
        })
        nonlocal carry
        carry = rest

    def flush() -> None:
        nonlocal carry
        body = "\n".join(buf).strip()
        # 有续接余量时，先把上一块的剩余正文接到本块开头，保证不丢尾字。
        # 注意：续接余量是「上一块被切下的尾巴」，即便不足 20 字也必须保留，
        # 不能当作过短段落丢弃，否则超长正文的结尾会永久丢失。
        had_carry = bool(carry)
        if carry:
            body = (carry + "\n" + body).strip()
            carry = ""
        if not body:
            return
        if len(body) < 20 and not had_carry:
            # 无续接余量的独立短段落才跳过；带余量的短内容仍需成块
            return
        label = heading or "正文"
        make_chunk(body, label)

    def drain_carry() -> None:
        nonlocal carry
        while carry:
            body = carry.strip()
            if not body:
                carry = ""
                break
            label = heading or "正文"
            make_chunk(body, label)
            if not carry or carry.strip() == body:
                # 防御：续接没有推进（极端边界），避免死循环
                carry = ""
                break

    for line in text.splitlines():
        if _RULE_RE.match(line):
            continue
        match = _HEADING_RE.match(line)
        if match:
            flush()
            drain_carry()  # 切换标题前排空当前章节余量，防止串章标错出处
            buf = []
            heading = match.group(2).strip()
            continue
        buf.append(line)
        if sum(len(x) for x in buf) + len(carry) >= max_chars:
            flush()
            buf = []
    flush()
    drain_carry()
    return chunks


def _resolve_kb_config(pack_id: str | None):
    """解析某 pack 的知识库配置，返回 (kb_root, allowed, kind_weight, category_hints)。

    pack 未配置 knowledgeBase（None）时返回 (None, (), {}, {})，调用方据此直接返回空结果。
    默认 contract 包的根目录尊重模块级 KB_ROOT（支持 REVIEW_KB_DIR 环境变量与测试动态覆盖），
    其余 pack 使用 pack.knowledgeBase.root 相对仓库根解析。
    """
    target = (pack_id or _DEFAULT_PACK_ID).strip() or _DEFAULT_PACK_ID
    try:
        pack = get_pack(target)
    except Exception:
        # 场景包不存在：回退默认契约包，保持向后兼容
        pack = get_pack(_DEFAULT_PACK_ID)
        target = _DEFAULT_PACK_ID
    kb = pack.knowledgeBase
    if kb is None:
        return None, (), {}, {}

    if target == _DEFAULT_PACK_ID and str(KB_ROOT) != str((BASE / _DEFAULT_KB_DIR).resolve()):
        # 默认契约包：若 KB_ROOT 被环境变量或测试覆盖，优先尊重覆盖，保持旧行为
        root = KB_ROOT
    else:
        root = Path(kb.root)
        if not root.is_absolute():
            root = (BASE / root).resolve()

    allowed: list[tuple[str, str]] = []
    kind_weight: dict[str, float] = {}
    for src in kb.sources:
        kind = src.kind or "core"
        allowed.append((src.dir, kind))
        kind_weight[kind] = float(src.weight)
    category_hints = {k: tuple(v) for k, v in (kb.categoryHints or {}).items()}
    if not category_hints:
        category_hints = _DEFAULT_CATEGORY_HINTS
    return root, tuple(allowed), kind_weight, category_hints


def _load_chunks(root: Path, allowed: tuple[tuple[str, str], ...]) -> Iterator[dict[str, str]]:
    for rel_dir, kind in allowed:
        src = root / rel_dir
        if not src.is_dir():
            continue
        for path in sorted(src.rglob("*.md")):
            parts = path.relative_to(root).parts
            # 防御：任何隐藏目录/备份目录都不读
            if any(part.startswith(".") or "quality_fix" in part for part in parts):
                continue
            try:
                text = path.read_text("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            sub_parts = path.relative_to(src).parts
            category = sub_parts[0] if len(sub_parts) > 1 else ""
            yield from _chunk_markdown(text, path.relative_to(root).as_posix(), kind, category)


def _default_kb_root() -> Path:
    """无 pack 配置时的默认知识库根目录（旧 REVIEW_KB_DIR 覆盖仍生效）。"""
    env = os.environ.get("REVIEW_KB_DIR")
    if env:
        return Path(env).resolve()
    return (BASE / _DEFAULT_KB_DIR).resolve()


@lru_cache(maxsize=8)
def _index(pack_id: str) -> tuple[list[dict[str, str]], BM25Okapi | None]:
    """按 pack_id 独立缓存索引（docs, bm25）。"""
    kb_root, allowed, _kind_weight, _hints = _resolve_kb_config(pack_id)
    if kb_root is None:
        return [], None
    docs = list(_load_chunks(kb_root, allowed))
    if not docs:
        return docs, None
    corpus = [_tokenize(d["content"] + " " + d["category"]) for d in docs]
    return docs, BM25Okapi(corpus)


def reload(pack_id: str | None = None) -> None:
    """知识库文件变动后手动重建索引（改 index 后测试用）。

    lru_cache 不支持按 key 清除，这里直接全清，代价可忽略。
    """
    _index.cache_clear()
    if pack_id is not None:
        # 主动重建指定包的索引，让首次检索即拿到最新内容
        _index((pack_id or _DEFAULT_PACK_ID).strip() or _DEFAULT_PACK_ID)


def stats(pack_id: str | None = None) -> dict[str, Any]:
    """验收用：打印各类已加载块数。pack_id 缺省走契约包。"""
    target = (pack_id or _DEFAULT_PACK_ID).strip() or _DEFAULT_PACK_ID
    kb_root, allowed, _kind_weight, _hints = _resolve_kb_config(target)
    docs, _ = _index(target)
    result: dict[str, Any] = {
        "root": str(kb_root or _default_kb_root()),
        "packId": target,
        "chunks": len(docs),
    }
    kinds = {kind for _, kind in allowed} or {"core", "template", "case"}
    for kind in sorted(kinds):
        result[kind] = sum(1 for d in docs if d["kind"] == kind)
    return result


def retrieve(
    query: str,
    top_k: int = 6,
    kinds: list[str] | None = None,
    max_per_doc: int = 2,
    pack_id: str | None = None,
) -> list[dict[str, str]]:
    """检索知识库资料。

    返回 [{"source": "相对路径#章节", "content": "正文片段"}, ...]。
    未命中 / 知识库缺失（pack.knowledgeBase is None）/ 无 pack 时返回 []，不抛异常。
    """
    target = (pack_id or _DEFAULT_PACK_ID).strip() or _DEFAULT_PACK_ID
    docs, bm25 = _index(target)
    if not query or not query.strip() or bm25 is None:
        return []
    tokens = _tokenize(query)
    if not tokens:
        return []

    _, _, kind_weight, category_hints = _resolve_kb_config(target)
    kind_weight = kind_weight or _DEFAULT_KIND_WEIGHT

    scores = bm25.get_scores(tokens)
    category = _detect_category(query, category_hints)
    ranked: list[tuple[float, int]] = []
    for i, doc in enumerate(docs):
        if kinds and doc["kind"] not in kinds:
            continue
        score = float(scores[i])
        if score <= 0:
            continue
        # 原生底线优先：核心库按相关度比例加权，避免靠堆长度刷分
        score += kind_weight.get(doc["kind"], 0.0) * max(1.0, score)
        # 合同业务分类与示范库目录一致时加分
        if category and doc["category"] == category:
            score *= 1.15
        ranked.append((score, i))
    ranked.sort(key=lambda item: item[0], reverse=True)

    out: list[dict[str, str]] = []
    per_doc: dict[str, int] = {}
    for _score, i in ranked:
        doc = docs[i]
        used = per_doc.get(doc["doc"], 0)
        if used >= max_per_doc:
            continue
        per_doc[doc["doc"]] = used + 1
        out.append({"source": doc["source"], "content": doc["content"]})
        if len(out) >= top_k:
            break
    return out
