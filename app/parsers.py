"""文档解析：PDF / DOCX / TXT → 带页码的文本。"""

from __future__ import annotations

import io
import re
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


# ======================================================================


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

    @property
    def chars(self) -> int:
        return sum(len(page.text) for page in self.pages)


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u3000", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ====================== PDF 文本清洗核心函数（可单独测试） ======================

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
            text_blocks.sort(key=lambda b: b[1])
            return "\n".join([b[4].strip() for b in text_blocks])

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
            text_blocks.sort(key=lambda b: b[1])
            return "\n".join([b[4].strip() for b in text_blocks])
    except Exception as e:
        logger.warning("双栏重排失败，回退为原始文本: %s", e)
        return page.get_text("text")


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
        lines = [line.strip() for line in page.text.split("\n") if line.strip()]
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

        for idx, line in enumerate(lines):
            stripped = line.strip()
            # 仅在页面首尾各3行的范围内执行清理
            is_edge = idx < 3 or idx >= total_lines - 3
            if is_edge:
                if stripped in global_hf_lines:
                    continue
                if _PAGE_NUM_PATTERN.match(stripped):
                    continue
            filtered_lines.append(line)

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

    return "\n\n".join(paragraphs)


# ==============================================================================


def _parse_pdf(data: bytes) -> tuple[list[Page], list[str]]:
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PlatformError(422, "pdf_open_failed", f"PDF 打开失败：{exc}") from exc

    try:
        if document.page_count > MAX_PAGES:
            raise PlatformError(413, "document_too_long", f"PDF 共 {document.page_count} 页，超过 {MAX_PAGES} 页上限")

        # ---------- PDF 解析+清洗全流程 ----------
        pages = []
        for index in range(document.page_count):
            page_obj = document[index]
            # 步骤1：多栏布局重排
            raw_text = _reorder_multi_column(page_obj)
            # 步骤2：基础文本清洗
            cleaned_text = _clean(raw_text)
            pages.append(Page(index + 1, cleaned_text))

        # 步骤3：移除全局页眉页脚与页码
        pages = _remove_headers_footers(pages)

        # 步骤4：合并段内断行，保留段落边界
        pages = [
            Page(page.number, _merge_paragraph_lines(page.text))
            for page in pages
        ]
        # -------------------------------------------------

        # 过滤空页
        pages = [page for page in pages if page.text]

        total = sum(len(page.text) for page in pages)
        if total < 50:
            raise PlatformError(
                422, "scanned_pdf_unsupported",
                "PDF 中没有可提取的文字，可能是扫描件。当前版本尚未接入 OCR，请提供电子版或先做文字识别。",
            )
        warnings = []
        if total / max(len(pages), 1) < 30:
            warnings.append("文本密度偏低，部分页面可能是图片，建议核对原文")
        return pages, warnings
    finally:
        document.close()


def _parse_docx(data: bytes) -> tuple[list[Page], list[str]]:
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        raise PlatformError(422, "docx_open_failed", f"Word 打开失败：{exc}") from exc

    parts: list[str] = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        style = (paragraph.style.name or "").lower() if paragraph.style is not None else ""
        parts.append(f"\n{text}\n" if ("heading" in style or "标题" in style) else text)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))

    text = _clean("\n".join(parts))
    if len(text) < 10:
        raise PlatformError(422, "empty_docx", "Word 文档内容为空")
    return [Page(1, text)], ["Word 文档没有页码信息，证据统一标记为第 1 页"]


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
        pages, warnings = _parse_pdf(data)
        kind = "pdf"
    elif suffix == ".docx":
        pages, warnings = _parse_docx(data)
        kind = "docx"
    elif suffix in (".txt", ".md", ""):
        pages, warnings = _parse_text(data)
        kind = "text"
    elif suffix == ".doc":
        raise PlatformError(415, "doc_not_supported", "暂不支持旧版 .doc，请另存为 .docx 或 PDF")
    else:
        raise PlatformError(415, "unsupported_type", f"不支持的文件类型：{suffix or '未知'}，目前支持 PDF / DOCX / TXT")

    return ParsedDocument(filename or f"contract.{kind}", kind, pages, warnings)
