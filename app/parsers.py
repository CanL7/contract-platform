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


def _parse_pdf(data: bytes) -> tuple[list[Page], list[str]]:
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PlatformError(422, "pdf_open_failed", f"PDF 打开失败：{exc}") from exc

    try:
        if document.page_count > MAX_PAGES:
            raise PlatformError(413, "document_too_long", f"PDF 共 {document.page_count} 页，超过 {MAX_PAGES} 页上限")
        pages = [Page(index + 1, _clean(document[index].get_text("text")))
                 for index in range(document.page_count)]
    finally:
        document.close()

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
