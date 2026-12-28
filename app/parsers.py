"""文档解析：PDF / DOCX / TXT → 带页码的文本。"""

from __future__ import annotations

import io
import re
import time
import logging
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

logger = logging.getLogger(__name__)

try:
    import pymupdf
except ImportError:  # PyMuPDF 旧包名
    import fitz as pymupdf

from .errors import PlatformError

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 300

# ====================== OCR（扫描件识别）相关常量 ======================
# 扫描件（图片型 PDF）无文字层时的 OCR 兜底。RapidOCR 首次加载模型较慢，用懒加载
# 单例缓存，避免每次解析都重建引擎、重复读模型。
_OCR_ENGINE = None
_OCR_IMPORT_ERROR: str | None = None

# 扫描件 OCR 的页数上限：超过则不整体 OCR，避免超大扫描件拖垮服务。
MAX_OCR_PAGES = 50
# 单页 OCR 渲染分辨率（dpi），过低识别不准、过高耗时翻倍。
OCR_DPI = 200
# 低置信度阈值：识别分数低于该值的文本行会被汇总提示，提醒用户核对原文。
OCR_LOW_CONFIDENCE = 0.5
# 单文档 OCR 总耗时上限（秒），超过则中断，剩余页面保留已识别部分并提示。
OCR_TIMEOUT_SECONDS = 120.0

# ====================== 模块级常量（全局仅编译一次） ======================
# 页码正则：仅匹配明确的页码格式，不匹配纯数字避免误删正文
_PAGE_NUM_PATTERN = re.compile(
    r"^\s*(第\s*\d+\s*页|Page\s*\d+|\d+\s*/\s*\d+)\s*$",
    re.IGNORECASE,
)

# 段落起始标识：中文序号、数字序号、章节条款开头
_PARA_START_PATTERN = re.compile(
    r"^[一二三四五六七八九十\d]+[、.．]"
    r"|^（[一二三四五六七八九十\d]+）"
    r"|^第[一二三四五六七八九十\d]+[条章节款项]"
)

# 句子结束标点集合
_END_PUNCT = {"。", "！", "？", "；", "：", ".", "!", "?", ";", ":"}


def _is_cjk_paragraph(lines: list[str]) -> bool:
    """判断段落是否以中日韩字符为主，统计全段落占比"""
    total = 0
    cjk_count = 0
    for line in lines:
        for ch in line:
            total += 1
            if "\u4e00" <= ch <= "\u9fff":
                cjk_count += 1
    return cjk_count / max(total, 1) > 0.5


# 表格块的显式标记，供解析与分块识别，避免表格行被换行分隔符拆散。
TABLE_START = "[表格]"
TABLE_END = "[/表格]"


@dataclass
class Page:
    number: int
    text: str


@dataclass
class ParsedDocument:
    filename: str
    kind: str
    pages: list[Page] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 记录解析中识别到的表格数量，供上游汇总提示（可选，用于诊断）。
    table_count: int = 0
    # 解析覆盖信息：OCR 页数、OCR 失败页数、降级表格数，供上游提示与诊断。
    ocr_page_count: int = 0
    ocr_failed_pages: int = 0
    degraded_table_count: int = 0

    @property
    def chars(self) -> int:
        return sum(len(page.text) for page in self.pages)


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u3000", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ====================== PDF 文本清洗核心函数（可单独测试） ======================

def _ordered_text(page: pymupdf.Page) -> str:
    """按视觉顺序重排文字：行按 y 排序，行内按 x 排序。

    表单、叠印文字等 PDF 的内容流顺序常与视觉顺序不一致，直接 get_text 会串行；
    统一按坐标重排，保证句子连读正确。
    """
    items: list[tuple[float, float, float, float, str]] = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "")
                if text.strip():
                    x0, _, x1, _ = span["bbox"]
                    items.append((span["origin"][1], x0, x1, span["size"], text))
    if not items:
        return page.get_text("text")

    items.sort(key=lambda item: (round(item[0], 1), item[1]))
    lines: list[tuple[float, float, str]] = []
    current_y = None
    current_size = 0.0
    buffer: list[tuple[float, float, str]] = []
    for y, x0, x1, size, text in items:
        if current_y is None or abs(y - current_y) <= 2.5:
            buffer.append((x0, x1, text))
            if current_y is None:
                current_y = y
                current_size = size
        else:
            lines.append((current_y, current_size, _merge_line_spans(buffer)))
            buffer = [(x0, x1, text)]
            current_y = y
            current_size = size
    if buffer:
        lines.append((current_y or 0.0, current_size, _merge_line_spans(buffer)))

    # 行距明显大于字号时插入空行，保留原来的段落边界
    output: list[str] = []
    for index, (y, size, text) in enumerate(lines):
        output.append(text)
        if index + 1 < len(lines):
            next_y, next_size, _ = lines[index + 1]
            if next_y - y > max(size, next_size) * 1.6:
                output.append("")
    return "\n".join(output)


def _merge_line_spans(spans: list[tuple[float, float, str]]) -> str:
    """同一行内的多个文本片段按 x 合并；落在长片段内部的短片段按位置插入。"""
    spans = [item for item in spans if item[2]]
    if not spans:
        return ""
    base = max(spans, key=lambda item: item[1] - item[0])
    base_x0, base_x1, base_text = base
    width = base_x1 - base_x0
    left: list[str] = []
    right: list[str] = []
    inserts: list[tuple[float, str]] = []
    for x0, x1, text in spans:
        if (x0, x1, text) == (base_x0, base_x1, base_text):
            continue
        if x1 <= base_x0:
            left.append((x0, text))
        elif x0 >= base_x1:
            right.append((x0, text))
        else:
            inserts.append((x0, text))

    merged = base_text
    for x0, text in sorted(inserts, key=lambda item: item[0], reverse=True):
        fraction = (x0 - base_x0) / width if width > 0 else 1.0
        index = max(0, min(len(merged), int(round(fraction * len(base_text)))))
        merged = merged[:index] + text + merged[index:]
    left_text = "".join(text for _, text in sorted(left))
    right_text = "".join(text for _, text in sorted(right))
    return left_text + merged + right_text


def _reorder_multi_column(page: pymupdf.Page) -> str:
    """
    通过文本块x坐标聚类识别分栏，按阅读顺序拼接
    适配不同栏宽、不同栏间距的双栏布局，减少串行
    """
    try:
        blocks = page.get_text("blocks")
        text_blocks = [b for b in blocks if b[6] == 0 and b[4].strip()]
        if not text_blocks:
            return page.get_text("text")

        # 提取所有文本块的左x坐标，排序后找分栏间隙
        x0_list = sorted([b[0] for b in text_blocks])
        if len(x0_list) < 4:
            # 文本块太少，直接按y排序返回
            return _ordered_text(page)

        # 计算相邻x坐标的差值，找最大的间隙作为分栏分界
        max_gap = 0
        split_x = x0_list[len(x0_list) // 2]
        for i in range(1, len(x0_list)):
            gap = x0_list[i] - x0_list[i - 1]
            if gap > max_gap:
                max_gap = gap
                split_x = (x0_list[i] + x0_list[i - 1]) / 2

        page_width = page.rect.width
        # 双栏三大约束：间隙足够大 + 间隙靠近页面中线 + 左右块数比例均衡
        gap_near_center = abs(split_x - page_width / 2) < page_width * 0.2
        left_count = len([b for b in text_blocks if b[0] < split_x])
        right_count = len([b for b in text_blocks if b[0] >= split_x])
        block_balanced = (
            left_count > 0
            and right_count > 0
            and min(left_count, right_count) / max(left_count, right_count) > 0.3
        )

        if max_gap > page_width * 0.1 and gap_near_center and block_balanced:
            left_blocks = [b for b in text_blocks if b[0] < split_x]
            right_blocks = [b for b in text_blocks if b[0] >= split_x]

            # 每栏内部按y坐标从上到下排序
            left_blocks.sort(key=lambda b: b[1])
            right_blocks.sort(key=lambda b: b[1])

            left_text = "\n".join([b[4].strip() for b in left_blocks])
            right_text = "\n".join([b[4].strip() for b in right_blocks])
            return f"{left_text}\n\n{right_text}"
        else:
            # 判定为单栏，按y排序
            return _ordered_text(page)
    except Exception as e:
        logger.warning("双栏重排失败，回退为原始文本: %s", e)
        return page.get_text("text")


_TABLE_BLOCK_PATTERN = re.compile(r"\[表格\].*?\[/表格\]", re.S)


def _remove_headers_footers(pages: list[Page], repeat_threshold: float = 0.7) -> list[Page]:
    """
    识别并移除全局重复的页眉、页脚与页码
    :param pages: 原始 Page 列表
    :param repeat_threshold: 重复页面占比阈值，超过则判定为全局页眉/页脚
    :return: 清理后的 Page 列表，保留原页码
    """
    if len(pages) < 2:
        return pages

    page_count = len(pages)
    line_frequency = {}

    # 统计每页首尾行的出现频次（去重后统计，避免短页重叠重复计数）
    for page in pages:
        # 表格块内的行不参与页眉页脚统计，否则表头/表格标记会被误判为全局页眉
        body = _TABLE_BLOCK_PATTERN.sub("\n", page.text)
        lines = [line.strip() for line in body.split("\n") if line.strip()]
        if not lines:
            continue
        edge_lines = set(lines[:3] + lines[-3:])
        for line in edge_lines:
            line_frequency[line] = line_frequency.get(line, 0) + 1

    # 筛选全局高频重复行（页眉/页脚）
    global_hf_lines = {
        line for line, count in line_frequency.items()
        if count / page_count >= repeat_threshold
    }

    # 逐页清理：仅在页面首尾边缘范围内删除页眉页脚与页码
    cleaned_pages = []
    for page in pages:
        lines = page.text.split("\n")
        filtered_lines = []
        total_lines = len(lines)
        in_table = False

        for idx, line in enumerate(lines):
            stripped = line.strip()
            if stripped == TABLE_START:
                in_table = True
            # 仅在页面首尾各3行的范围内执行清理
            is_edge = idx < 3 or idx >= total_lines - 3
            # 表格块内的行与标记行不参与清理，避免破坏表格结构
            if is_edge and not in_table:
                if stripped in global_hf_lines:
                    continue
                if _PAGE_NUM_PATTERN.match(stripped):
                    continue
            filtered_lines.append(line)
            if stripped == TABLE_END:
                in_table = False

        cleaned_text = "\n".join(filtered_lines).strip()
        cleaned_pages.append(Page(page.number, cleaned_text))

    return cleaned_pages


def _merge_paragraph_lines(text: str) -> str:
    """
    合并段内断行，保留段落边界
    规则：
    1. 空行作为明确的段落分隔
    2. 行尾为结束标点时，下一行视为新段落
    3. 行首为序号/章节标识时，视为新段落
    4. 中文段落直接拼接，英文段落用空格拼接
    """
    if not text:
        return ""

    # 表格块内部必须保留换行，先替换成占位符，合并完再还原
    tables = re.findall(r"\[表格\].*?\[/表格\]", text, re.S)
    placeholders: list[tuple[str, str]] = []
    for index, block in enumerate(tables):
        token = f"@@TABLE_{index}@@"
        placeholders.append((token, block))
        text = text.replace(block, f"\n\n{token}\n\n", 1)

    lines = text.split("\n")
    paragraphs = []
    current_para = []

    for line in lines:
        stripped = line.strip()

        # 空行：结束当前段落
        if not stripped:
            if current_para:
                if _is_cjk_paragraph(current_para):
                    paragraphs.append("".join(current_para))
                else:
                    paragraphs.append(" ".join(current_para))
                current_para = []
            continue

        # 匹配段落起始标识，开启新段落
        if current_para and _PARA_START_PATTERN.match(stripped):
            if _is_cjk_paragraph(current_para):
                paragraphs.append("".join(current_para))
            else:
                paragraphs.append(" ".join(current_para))
            current_para = [stripped]
            continue

        # 上一行以结束标点结尾，当前行视为新段落
        if current_para and current_para[-1][-1] in _END_PUNCT:
            if _is_cjk_paragraph(current_para):
                paragraphs.append("".join(current_para))
            else:
                paragraphs.append(" ".join(current_para))
            current_para = [stripped]
        else:
            # 段内换行，加入当前段落
            current_para.append(stripped)

    # 处理最后一段
    if current_para:
        if _is_cjk_paragraph(current_para):
            paragraphs.append("".join(current_para))
        else:
            paragraphs.append(" ".join(current_para))

    merged = "\n\n".join(paragraphs)
    for token, block in placeholders:
        merged = merged.replace(token, block)
    return merged


# ==============================================================================
def _table_block(rows: list[str]) -> str:
    """把若干行还原成「每行一条」的表格块，用显式标记包裹，保证分块不拆散单行。"""
    body = "\n".join(line for line in rows if line.strip())
    if not body:
        return ""
    return f"{TABLE_START}\n{body}\n{TABLE_END}"


def _normalize_row(cells: list[str]) -> str:
    """把一行单元格拼成一条记录，用 | 分隔列，去掉单元格内部换行。

    空单元格保留空位占位（不左移），确保列对齐；只有整行为空才由调用方跳过。
    """
    cleaned = [re.sub(r"\s+", " ", (cell or "").strip()) for cell in cells]
    return " | ".join(cleaned)


def _extract_pdf_tables(page) -> tuple[list[list[str]], list[tuple[float, float, float, float]], list[str]]:
    """用 PyMuPDF 识别单页表格，返回 (表格行列表, 表格 bbox 列表, 降级提示)。

    表格行列表中的每一项是一张表的「每行一条」文本行；bbox 用于剔除正文文本流中
    表格区域的散乱文字，避免与还原后的表格重复。
    """
    tables: list[list[str]] = []
    boxes: list[tuple[float, float, float, float]] = []
    degraded: list[str] = []
    try:
        found = page.find_tables()
    except Exception:
        found = None
    if not found or not found.tables:
        return tables, boxes, degraded

    for table in found.tables:
        data = table.extract()
        if not data:
            continue
        rows: list[str] = []
        for row in data:
            # 过滤整行为空的占位行，避免产生无意义的分隔
            if row and any((cell or "").strip() for cell in row):
                rows.append(_normalize_row(["" if cell is None else str(cell) for cell in row]))
        if rows:
            tables.append(rows)
            boxes.append(tuple(table.bbox))

    # 页面存在表格但提取结果为空，说明无法还原，降级并提示
    if found.tables and not tables:
        degraded.append("本页检测到表格结构，但无法还原为行，已降级为普通文本")
    return tables, boxes, degraded


def _merge_pdf_text_and_tables(
    page,
    page_text: str,
    tables: list[list[str]],
    boxes: list[tuple[float, float, float, float]],
) -> str:
    """用坐标剔除表格区域内的散乱文字，再追加还原后的表格块。

    纯文本流会把表格单元格文字散成无结构的行，这里通过 bbox 把落在表格区域内的
    单词从正文中剔除，避免与还原块重复；剔除后的正文 + 还原块拼成最终页面文本。
    """
    blocks = [_table_block(rows) for rows in tables]
    blocks = [block for block in blocks if block]

    # 用 get_text("words") 拿带坐标的词，剔除表格 bbox 内的词
    try:
        words = page.get_text("words")  # (x0, y0, x1, y1, word, block, line, word_no)
    except Exception:
        words = []

    def in_any_table(x0: float, y0: float, x1: float, y1: float) -> bool:
        for bx0, by0, bx1, by1 in boxes:
            if x0 >= bx0 - 1 and y0 >= by0 - 1 and x1 <= bx1 + 1 and y1 <= by1 + 1:
                return True
        return False

    kept_lines: list[str] = []
    if words:
        # 按行号重组剩余文字，保持阅读顺序
        current_line = None
        current_text: list[str] = []
        for word in words:
            x0, y0, x1, y1, text, _block, line, _wn = word
            if in_any_table(x0, y0, x1, y1):
                continue
            if current_line != line:
                if current_text:
                    kept_lines.append(" ".join(current_text))
                current_line = line
                current_text = [text]
            else:
                current_text.append(text)
        if current_text:
            kept_lines.append(" ".join(current_text))
        page_text = _clean("\n".join(kept_lines))

    if not blocks:
        return page_text
    return f"{page_text}\n\n" + "\n\n".join(blocks)
def _get_ocr_engine():
    """懒加载并缓存 RapidOCR 引擎；依赖缺失时返回 None 并记录原因。"""
    global _OCR_ENGINE, _OCR_IMPORT_ERROR
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    if _OCR_IMPORT_ERROR is not None:
        return None
    try:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    except Exception as exc:  # noqa: BLE001 - 记录后可降级为明确报错
        _OCR_IMPORT_ERROR = str(exc)
        logger.warning("RapidOCR 初始化失败：%s", exc)
        return None
    return _OCR_ENGINE


def _page_to_image(page) -> "numpy.ndarray":
    """把 PDF 单页渲染成 numpy 图片，供 RapidOCR 识别。"""
    import numpy as np

    pix = page.get_pixmap(dpi=OCR_DPI)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        pix.height, pix.width, pix.n
    )


def _ocr_page(engine, page, page_number: int) -> tuple[str, list[str]]:
    """对单页执行 OCR，返回 (文本, 低置信度提示列表)。

    RapidOCR 返回 [box, text, score] 列表；按识别结果的行顺序拼接，
    低置信度（score < 阈值）的行单独汇总提示。
    """
    import numpy as np

    img = _page_to_image(page)
    try:
        result, _ = engine(img)
    except Exception as exc:  # noqa: BLE001 - 单页失败不影响其他页
        logger.warning("第 %d 页 OCR 失败：%s", page_number, exc)
        return "", []

    if not result:
        return "", []

    lines: list[str] = []
    low_conf: list[str] = []
    for item in result:
        try:
            text = str(item[1]).strip()
            score = float(item[2])
        except (IndexError, TypeError, ValueError):
            continue
        if not text:
            continue
        lines.append(text)
        if score < OCR_LOW_CONFIDENCE:
            low_conf.append(text)
    if low_conf:
        return "\n".join(lines), [f"第 {page_number} 页存在低置信度识别文本：{'；'.join(low_conf[:3])}"]
    return "\n".join(lines), []


def _page_has_image(page) -> bool:
    """判断单页是否含图片（光栅图像），用于混合 PDF 的按页 OCR 判定。"""
    try:
        return bool(page.get_images(full=True))
    except Exception:  # noqa: BLE001 - 判定失败按无图处理
        return False


def _parse_pdf_ocr(document, ocr_page_indices: list[int]) -> tuple[list[Page], list[str], int, int]:
    """对指定页面（混合 PDF 的扫描页）执行 OCR 兜底。

    返回 (ocr_pages, warnings, ocr_page_count, ocr_failed_pages)。仅 OCR 给定索引的页，
    其余页保留文字层解析结果。页数/总耗时超限时中断并告警，不抛 500。
    """
    engine = _get_ocr_engine()
    if engine is None:
        # 引擎缺失：不能 OCR，但文字层已可用，降级为告警而非报错
        return [], [f"检测到 {len(ocr_page_indices)} 页扫描内容，但 OCR 组件不可用，已跳过这些页"], 0, len(ocr_page_indices)

    if len(ocr_page_indices) > MAX_OCR_PAGES:
        # 超过 OCR 页数上限：跳过超出部分并告警
        overflow = len(ocr_page_indices) - MAX_OCR_PAGES
        ocr_page_indices = ocr_page_indices[:MAX_OCR_PAGES]
        warnings = [f"扫描页共 {len(ocr_page_indices) + overflow} 页，超过 {MAX_OCR_PAGES} 页 OCR 上限，已跳过 {overflow} 页"]
    else:
        warnings = []

    started = time.monotonic()
    ocr_pages: list[Page] = []
    ocr_failed = 0
    timed_out = False
    for index in ocr_page_indices:
        if time.monotonic() - started > OCR_TIMEOUT_SECONDS:
            timed_out = True
            break
        text, low_conf = _ocr_page(engine, document[index], index + 1)
        warnings.extend(low_conf)
        if text.strip():
            ocr_pages.append(Page(index + 1, _clean(text)))
        else:
            ocr_failed += 1

    if timed_out:
        warnings.append(f"扫描页 OCR 超过 {int(OCR_TIMEOUT_SECONDS)} 秒，已截断")
        # 未完成的页面计入失败
        done = {p.number - 1 for p in ocr_pages}
        ocr_failed += sum(1 for i in ocr_page_indices if i not in done and _page_has_image(document[i]))

    return ocr_pages, warnings, len(ocr_pages), ocr_failed


def _parse_pdf(data: bytes) -> tuple[list[Page], list[str], bool, int, int, int]:
    """解析 PDF，返回 (pages, warnings, used_ocr, ocr_page_count, ocr_failed_pages, degraded_table_count)。

    混合 PDF：逐页判定，单页文字层 < 20 字且含图片时仅对该页 OCR 兜底，
    避免整篇误判为扫描件、或扫描页被静默跳过。
    """
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PlatformError(422, "pdf_open_failed", f"PDF 打开失败：{exc}") from exc

    try:
        if document.is_encrypted:
            raise PlatformError(422, "encrypted_pdf", "PDF 已加密，请先解除密码后再上传")
        if document.page_count > MAX_PAGES:
            raise PlatformError(413, "document_too_long", f"PDF 共 {document.page_count} 页，超过 {MAX_PAGES} 页上限")

        # 逐页解析文字层 + 表格，并识别「文字层过少且含图片」的扫描页
        pages: list[Page] = []
        page_texts: list[tuple[int, str]] = []
        degraded_warnings: list[str] = []
        degraded_table_count = 0
        ocr_page_indices: list[int] = []

        for index in range(document.page_count):
            page = document[index]
            tables, boxes, degraded = _extract_pdf_tables(page)
            if degraded:
                degraded_warnings.extend(degraded)
                degraded_table_count += len(degraded)
            if tables:
                page_text = _merge_pdf_text_and_tables(
                    page, _clean(page.get_text("text")), tables, boxes
                )
            else:
                page_text = _clean(_reorder_multi_column(page))
            # 扫描页判定：该页文字层过少且含图片 → 待 OCR
            if len(page_text.strip()) < 20 and _page_has_image(page):
                ocr_page_indices.append(index)
                if page_text.strip():
                    page_texts.append((index, page_text))
                continue
            if page_text.strip():
                page_texts.append((index, page_text))

        # 对扫描页做按页 OCR 兜底，替换/补充对应页文本
        used_ocr = False
        ocr_page_count = 0
        ocr_failed_pages = 0
        if ocr_page_indices:
            used_ocr = True
            ocr_pages, ocr_warnings, ocr_page_count, ocr_failed_pages = _parse_pdf_ocr(document, ocr_page_indices)
            warnings = list(degraded_warnings) + ocr_warnings
            by_index = {p.number - 1: p for p in ocr_pages}
            # 用 OCR 结果替换扫描页，保留其余文字层页面
            merged: dict[int, str] = {}
            for idx, text in page_texts:
                merged[idx] = text
            for idx in ocr_page_indices:
                if idx in by_index:
                    merged[idx] = by_index[idx].text
            pages = [Page(idx + 1, merged[idx]) for idx in sorted(merged) if merged[idx].strip()]
        else:
            warnings = list(degraded_warnings)
            pages = [Page(idx + 1, text) for idx, text in page_texts if text.strip()]

        # 全局页眉页脚/页码清理
        pages = _remove_headers_footers(pages)
        # 段内断行合并（内部会保护表格块）
        pages = [Page(page.number, _merge_paragraph_lines(page.text)) for page in pages]
        pages = [page for page in pages if page.text]

        total = sum(len(page.text) for page in pages)
        # 纯扫描件判定：整篇文字层几乎为空且未逐页命中（极端图片型 PDF）
        if total < 10:
            if _get_ocr_engine() is None:
                raise PlatformError(
                    422, "ocr_unavailable",
                    "扫描件需要 OCR，但 OCR 组件不可用。请确认已安装 rapidocr-onnxruntime 依赖。",
                )
            if used_ocr:
                # 已 OCR 过但仍无有效文字：明确报错，不抛 500
                raise PlatformError(
                    422, "scanned_pdf_unsupported",
                    "扫描件 OCR 未能识别出有效文字，请核对文件是否清晰或换用电子版。",
                )
            # 未触发逐页 OCR 但整体为空：尝试整体 OCR 兜底
            ocr_pages, ocr_warnings, ocr_page_count, ocr_failed_pages = _parse_pdf_ocr(
                document, list(range(document.page_count))
            )
            if sum(len(p.text) for p in ocr_pages) < 10:
                raise PlatformError(
                    422, "scanned_pdf_unsupported",
                    "扫描件 OCR 未能识别出有效文字，请核对文件是否清晰或换用电子版。",
                )
            return ocr_pages, ocr_warnings, True, ocr_page_count, ocr_failed_pages, degraded_table_count

        if not pages:
            raise PlatformError(422, "empty_pdf", "PDF 未解析出任何正文")
        if total / max(len(pages), 1) < 30:
            warnings.append("文本密度偏低，部分页面可能是图片，建议核对原文")
        return pages, warnings, used_ocr, ocr_page_count, ocr_failed_pages, degraded_table_count
    finally:
        document.close()

def _parse_docx(data: bytes) -> tuple[list[Page], list[str]]:
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        raise PlatformError(422, "docx_open_failed", f"Word 打开失败：{exc}") from exc

    parts: list[str] = []
    warnings: list[str] = ["Word 文档没有页码信息，证据统一标记为第 1 页"]
    # 按文档流顺序遍历正文段落与表格，保持原有阅读顺序
    for block in document.element.body.iterchildren():
        tag = block.tag.split("}")[-1]
        if tag == "p":
            from docx.text.paragraph import Paragraph
            paragraph = Paragraph(block, document)
            text = paragraph.text.strip()
            if not text:
                continue
            style = (paragraph.style.name or "").lower() if paragraph.style is not None else ""
            parts.append(f"\n{text}\n" if ("heading" in style or "标题" in style) else text)
        elif tag == "tbl":
            from docx.table import Table
            table = Table(block, document)
            rows: list[str] = []
            for row in table.rows:
                cells = [cell.text for cell in row.cells]
                if any((cell or "").strip() for cell in cells):
                    rows.append(_normalize_row(cells))
            if rows:
                parts.append(_table_block(rows))
            else:
                warnings.append("检测到无法还原的表格，已降级为普通文本")

    text = _clean("\n".join(parts))
    if len(text) < 10:
        raise PlatformError(422, "empty_docx", "Word 文档内容为空")
    return [Page(1, text)], warnings


def _parse_text(data: bytes) -> tuple[list[Page], list[str]]:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise PlatformError(415, "unsupported_encoding", "文本编码无法识别，请另存为 UTF-8")
    text = _clean(text)
    if len(text) < 10:
        raise PlatformError(422, "empty_text", "文本内容为空")
    return [Page(1, text)], []


def parse_document(filename: str, data: bytes) -> ParsedDocument:
    if not data:
        raise PlatformError(400, "empty_file", "文件内容为空")
    if len(data) > MAX_FILE_BYTES:
        raise PlatformError(413, "file_too_large", "文件超过 20MB 上限")

    suffix = Path(filename or "").suffix.lower()
    if data[:4] == b"%PDF":
        suffix = ".pdf"

    if suffix == ".pdf":
        pages, warnings, used_ocr, ocr_page_count, ocr_failed_pages, degraded_table_count = _parse_pdf(data)
        kind = "pdf-ocr" if used_ocr else "pdf"
    elif suffix == ".docx":
        pages, warnings = _parse_docx(data)
        kind = "docx"
        ocr_page_count = ocr_failed_pages = degraded_table_count = 0
    elif suffix in (".txt", ".md", ""):
        pages, warnings = _parse_text(data)
        kind = "text"
        ocr_page_count = ocr_failed_pages = degraded_table_count = 0
    elif suffix == ".doc":
        raise PlatformError(415, "doc_not_supported", "暂不支持旧版 .doc，请另存为 .docx 或 PDF")
    else:
        raise PlatformError(415, "unsupported_type", f"不支持的文件类型：{suffix or '未知'}，目前支持 PDF / DOCX / TXT")

    table_count = sum(page.text.count(TABLE_START) for page in pages)
    return ParsedDocument(
        filename or f"contract.{kind}",
        kind,
        pages,
        warnings,
        table_count,
        ocr_page_count,
        ocr_failed_pages,
        degraded_table_count,
    )
