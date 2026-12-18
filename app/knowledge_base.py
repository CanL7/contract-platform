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
except ImportError:  # 脱离仓库单独跑测试时
    BASE = Path(__file__).resolve().parent.parent

# 可用环境变量 REVIEW_KB_DIR 覆盖，便于本地没拷全库时测试
KB_ROOT = Path(os.environ.get("REVIEW_KB_DIR") or (BASE / "knowledge_base")).resolve()

# 白名单：(相对目录, 类别)。示范库只进「默认推荐导入」，银行/历史版按需另配。
_CORE = "01_审查规则与核心法条"
_TEMPLATE = "02_官方标准示范合同库/01_默认推荐导入"
_CASE = "03_实务案例合同库"
_ALLOWED = ((_CORE, "core"), (_TEMPLATE, "template"), (_CASE, "case"))

# 核心库是原生底线，权重最高；示范/案例只是参考
_KIND_WEIGHT = {"core": 0.35, "template": 0.08, "case": 0.0}

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*?)\s*#*$")
_RULE_RE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")

# 从合同正文猜业务分类，用于给对应示范库加权
_CATEGORY_HINTS = {
    "建设工程": ("工程", "施工", "建设", "装修", "承包", "监理", "混凝土", "竣工"),
    "生活消费": ("租赁", "租房", "房屋", "商品房", "二手车", "健身", "养老", "旅游"),
    "生产经营": ("采购", "买卖", "服务", "数据", "直播", "运输", "劳动", "承揽", "保管"),
    "农资农业": ("农业", "农机", "种子", "肥料", "土地", "养殖", "农产品", "农药"),
    "其他": ("专利", "借款", "中介", "出版", "委托", "贷款", "抵押"),
}


def _tokenize(text: str) -> list[str]:
    """与 app/rules.py 的 tokenize 同款：英文/数字整词 + 中文二元组。"""
    tokens: list[str] = []
    for match in _TOKEN_RE.findall((text or "").lower()):
        if match[0].isascii() or len(match) == 1:
            tokens.append(match)
        else:
            tokens.extend(match[i:i + 2] for i in range(len(match) - 1))
    return tokens


def _detect_category(text: str) -> str | None:
    scores = {name: sum(text.count(k) for k in keys) for name, keys in _CATEGORY_HINTS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 2 else None


def _chunk_markdown(
    text: str, rel: str, kind: str, category: str, max_chars: int = 900
) -> list[dict[str, str]]:
    """按标题切片：标题写进来源标签，正文截断到 max_chars。"""
    chunks: list[dict[str, str]] = []
    title = Path(rel).stem
    heading = ""
    buf: list[str] = []
    heading_seen: dict[str, int] = {}

    def flush() -> None:
        body = "\n".join(buf).strip()
        if len(body) < 20:
            return
        label = heading or "正文"
        n = heading_seen.get(label, 0) + 1
        heading_seen[label] = n
        source = f"{rel}#{label}" + (f"({n})" if n > 1 else "")
        prefix = f"{title} {heading}".strip()
        # 前缀（文件名+章节标题）也占字符预算：先限制前缀最多占 1/3，
        # 再从正文预算里扣掉前缀长度，确保正文不会被挤空、条文不被切断。
        if len(prefix) > max_chars // 3:
            prefix = prefix[: max_chars // 3]
        body_budget = max(max_chars - len(prefix) - 1, 1)
        body = body[:body_budget]
        chunks.append({
            "source": source,
            "content": f"{prefix}\n{body}".strip()[:max_chars],
            "kind": kind,
            "category": category,
            "doc": rel,
        })

    for line in text.splitlines():
        if _RULE_RE.match(line):
            continue
        match = _HEADING_RE.match(line)
        if match:
            flush()
            buf = []
            heading = match.group(2).strip()
            continue
        buf.append(line)
        if sum(len(x) for x in buf) >= max_chars:
            flush()
            buf = []
    flush()
    return chunks


def _load_chunks() -> Iterator[dict[str, str]]:
    for rel_dir, kind in _ALLOWED:
        root = KB_ROOT / rel_dir
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            parts = path.relative_to(KB_ROOT).parts
            # 防御：任何隐藏目录/备份目录都不读
            if any(part.startswith(".") or "quality_fix" in part for part in parts):
                continue
            try:
                text = path.read_text("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            sub_parts = path.relative_to(root).parts
            category = sub_parts[0] if len(sub_parts) > 1 else ""
            yield from _chunk_markdown(text, path.relative_to(KB_ROOT).as_posix(), kind, category)


@lru_cache(maxsize=1)
def _index() -> tuple[list[dict[str, str]], BM25Okapi | None]:
    docs = list(_load_chunks())
    if not docs:
        return docs, None
    corpus = [_tokenize(d["content"] + " " + d["category"]) for d in docs]
    return docs, BM25Okapi(corpus)


def reload() -> None:
    """知识库文件变动后手动重建索引（改 index 后测试用）。"""
    _index.cache_clear()


def stats() -> dict[str, Any]:
    """验收用：打印各类已加载块数。"""
    docs, _ = _index()
    result: dict[str, Any] = {"root": str(KB_ROOT), "chunks": len(docs)}
    for kind in ("core", "template", "case"):
        result[kind] = sum(1 for d in docs if d["kind"] == kind)
    return result


def retrieve(
    query: str, top_k: int = 6, kinds: list[str] | None = None, max_per_doc: int = 2
) -> list[dict[str, str]]:
    """检索已检索资料。

    返回 [{"source": "相对路径#章节", "content": "正文片段"}, ...]。
    未命中 / 知识库缺失时返回 []，不抛异常。
    """
    docs, bm25 = _index()
    if not query or not query.strip() or bm25 is None:
        return []
    tokens = _tokenize(query)
    if not tokens:
        return []

    scores = bm25.get_scores(tokens)
    category = _detect_category(query)
    ranked: list[tuple[float, int]] = []
    for i, doc in enumerate(docs):
        if kinds and doc["kind"] not in kinds:
            continue
        score = float(scores[i])
        if score <= 0:
            continue
        # 原生底线优先：核心库按相关度比例加权，避免靠堆长度刷分
        score += _KIND_WEIGHT[doc["kind"]] * max(1.0, score)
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
