"""原文引用回查（grounding）：把抽取得到的 quote 在分页原文中定位并给出偏移。

定位分两级：
1. NFKC 归一化 + 去空白后的子串精确匹配；
2. 失败时用 difflib 模糊匹配（阈值默认 0.85），容忍轻微改写/标点差异。

偏移始终相对匹配页的原始文本，便于前端按页高亮定位；未定位成功时如实返回
verified=False，不伪造证据。
"""

from __future__ import annotations

import difflib
import unicodedata
from typing import Any

_FUZZY_THRESHOLD = 0.85


def _normalize(text: str) -> tuple[str, list[int]]:
    """NFKC 归一化并去空白，返回 (归一化文本, 每个字符对应的原文下标)。"""
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text or ""):
        normalized = unicodedata.normalize("NFKC", char)
        for sub in normalized:
            if sub.isspace():
                continue
            chars.append(sub)
            positions.append(index)
    return "".join(chars), positions


def _offsets(start: int, end: int, positions: list[int]) -> tuple[int, int]:
    """把归一化文本区间 [start, end) 映射回原文偏移区间。"""
    original_start = positions[start]
    original_end = positions[end - 1] + 1
    return original_start, original_end


def _exact_match(
    needle: str, haystack: str, positions: list[int]
) -> tuple[int, int] | None:
    if not needle or not haystack:
        return None
    found = haystack.find(needle)
    if found == -1:
        return None
    return _offsets(found, found + len(needle), positions)


def _fuzzy_match(
    needle: str, haystack: str, positions: list[int], threshold: float
) -> tuple[float, int, int] | None:
    """在页面归一化文本中寻找与 needle 最相似的等长窗口。"""
    if not needle or not haystack:
        return None
    size = len(needle)
    page_size = len(haystack)
    best: tuple[float, int, int] | None = None

    # 先按 SequenceMatcher 的最长匹配块圈定候选窗口，避免全文滑窗在大页上退化
    blocks = sorted(
        (block for block in difflib.SequenceMatcher(None, needle, haystack, autojunk=False).get_matching_blocks()
         if block.size >= 3),
        key=lambda item: item.size,
        reverse=True,
    )
    windows: list[int] = []
    for block in blocks[:8]:
        for start in (block.b - block.a, max(0, block.b - 2), block.b):
            if 0 <= start <= max(0, page_size - size):
                windows.append(start)

    step = max(1, size // 4)
    for start in range(0, max(1, page_size - size + 1), step):
        windows.append(start)
    if page_size > size:
        windows.append(page_size - size)

    seen: set[int] = set()
    for start in windows:
        if start in seen or start < 0 or start + size > page_size:
            continue
        seen.add(start)
        window = haystack[start:start + size]
        matcher = difflib.SequenceMatcher(None, needle, window, autojunk=False)
        if matcher.quick_ratio() < threshold:
            continue
        ratio = matcher.ratio()
        if ratio >= threshold and (best is None or ratio > best[0]):
            offset_start, offset_end = _offsets(start, start + size, positions)
            best = (ratio, offset_start, offset_end)
    return best


def locate_quote(
    quote: str,
    pages: dict[int, str],
    hint_page: int | None = None,
    *,
    threshold: float = _FUZZY_THRESHOLD,
) -> dict[str, Any]:
    """在分页原文中定位 quote，返回原文引用校验结果。

    Returns:
        {"verified": bool, "page": int|None, "offsetStart": int|None, "offsetEnd": int|None}
    """
    miss: dict[str, Any] = {
        "verified": False, "page": None, "offsetStart": None, "offsetEnd": None,
    }
    needle, _ = _normalize(quote)
    if not needle or not pages:
        return miss

    page_order = sorted(pages.keys())
    if hint_page in pages:
        page_order = [hint_page] + [page for page in page_order if page != hint_page]

    normalized_pages: dict[int, tuple[str, list[int]]] = {}
    for page in page_order:
        haystack, positions = _normalize(pages.get(page) or "")
        normalized_pages[page] = (haystack, positions)
        found = _exact_match(needle, haystack, positions)
        if found is not None:
            return {
                "verified": True,
                "page": page,
                "offsetStart": found[0],
                "offsetEnd": found[1],
            }

    best: tuple[float, int, int, int] | None = None
    for page in page_order:
        haystack, positions = normalized_pages[page]
        fuzzy = _fuzzy_match(needle, haystack, positions, threshold)
        if fuzzy is not None and (best is None or fuzzy[0] > best[0]):
            best = (fuzzy[0], page, fuzzy[1], fuzzy[2])
    if best is None:
        return miss
    return {
        "verified": True,
        "page": best[1],
        "offsetStart": best[2],
        "offsetEnd": best[3],
    }
