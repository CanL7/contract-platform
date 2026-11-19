"""文档解析：PDF / DOCX / TXT → 带页码的文本。"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

try:
    import pymupdf
except ImportError:  # PyMuPDF 旧包名
    import fitz as pymupdf

from .errors import PlatformError

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 300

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

    @property
    def chars(self) -> int:
        return sum(len(page.text) for page in self.pages)


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u3000", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _table_block(rows: list[str]) -> str:
    """把若干行还原成「每行一条」的表格块，用显式标记包裹，保证分块不拆散单行。"""
    body = "\n".join(line for line in rows if line.strip())
    if not body:
        return ""
    return f"{TABLE_START}\n{body}\n{TABLE_END}"


def _normalize_row(cells: list[str]) -> str:
    """把一行单元格拼成一条记录，用 | 分隔列，去掉单元格内部换行。"""
    cleaned = [re.sub(r"\s+", " ", (cell or "").strip()) for cell in cells]
    return " | ".join(cell for cell in cleaned if cell)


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
                rows.append(_normalize_row([str(cell) for cell in row]))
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


def _parse_pdf(data: bytes) -> tuple[list[Page], list[str]]:
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PlatformError(422, "pdf_open_failed", f"PDF 打开失败：{exc}") from exc

    try:
        if document.page_count > MAX_PAGES:
            raise PlatformError(413, "document_too_long", f"PDF 共 {document.page_count} 页，超过 {MAX_PAGES} 页上限")
        pages: list[Page] = []
        degraded_warnings: list[str] = []
        for index in range(document.page_count):
            page = document[index]
            page_text = _clean(page.get_text("text"))
            tables, boxes, degraded = _extract_pdf_tables(page)
            degraded_warnings.extend(degraded)
            if tables:
                page_text = _merge_pdf_text_and_tables(page, page_text, tables, boxes)
            if page_text.strip():
                pages.append(Page(index + 1, page_text))
    finally:
        document.close()

    pages = [page for page in pages if page.text]
    total = sum(len(page.text) for page in pages)
    if total < 50:
        raise PlatformError(
            422, "scanned_pdf_unsupported",
            "PDF 中没有可提取的文字，可能是扫描件。当前版本尚未接入 OCR，请提供电子版或先做文字识别。",
        )
    warnings = list(degraded_warnings)
    if total / max(len(pages), 1) < 30:
        warnings.append("文本密度偏低，部分页面可能是图片，建议核对原文")
    return pages, warnings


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

    table_count = sum(page.text.count(TABLE_START) for page in pages)
    return ParsedDocument(filename or f"contract.{kind}", kind, pages, warnings, table_count)
