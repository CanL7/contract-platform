"""按条款边界分块，保留页码范围。"""

from __future__ import annotations

from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .errors import PlatformError
from .parsers import Page, TABLE_START, TABLE_END

SEPARATORS = ["\n第", "\n", "。", "；", "！", "？", "，", ""]


def _split_table_block(text: str) -> tuple[list[str], list[str]]:
    """把文本按表格块拆成 (普通文本段, 表格块文本段)。

    表格块（TABLE_START..TABLE_END）内部的行是一行一条，分块时保持整块原子，
    绝不在表格行中间切开。返回的表格块文本已去掉标记，保留换行结构。
    """
    if TABLE_START not in text:
        return [text], []

    plain: list[str] = []
    tables: list[str] = []
    remaining = text
    while True:
        start = remaining.find(TABLE_START)
        if start == -1:
            if remaining.strip():
                plain.append(remaining)
            break
        if remaining[:start].strip():
            plain.append(remaining[:start])
        end = remaining.find(TABLE_END, start)
        if end == -1:
            # 标记未闭合，按普通文本处理剩余部分
            plain.append(remaining[start:])
            break
        table_body = remaining[start + len(TABLE_START):end].strip()
        if table_body:
            tables.append(table_body)
        remaining = remaining[end + len(TABLE_END):]
    return plain, tables


@dataclass
class Chunk:
    index: int
    page_start: int
    page_end: int
    text: str

    @property
    def page_label(self) -> str:
        if self.page_start == self.page_end:
            return f"第 {self.page_start} 页"
        return f"第 {self.page_start}-{self.page_end} 页"


def split_pages(pages: list[Page], chunk_chars: int, overlap: int, max_chunks: int) -> list[Chunk]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_chars,
        chunk_overlap=overlap,
        separators=SEPARATORS,
        keep_separator=True,
    )
    chunks: list[Chunk] = []
    buffer: list[Page] = []
    buffered_chars = 0

    def flush() -> None:
        nonlocal buffer, buffered_chars
        if buffer:
            text = "\n".join(page.text for page in buffer).strip()
            if text:
                chunks.append(Chunk(len(chunks), buffer[0].number, buffer[-1].number, text))
        buffer, buffered_chars = [], 0

    def add_atomic(text: str, page_number: int) -> None:
        """把一段不可再切分的原子文本（如表格块）作为一个完整 chunk 加入。

        表格块以「行 = 一条」为单位，不能被换行分隔符拆散，故整块成 chunk；
        若超过 chunk_chars 上限，仍整块保留（表格通常远小于上限），避免截断单行。
        """
        if text.strip():
            chunks.append(Chunk(len(chunks), page_number, page_number, text.strip()))

    for page in pages:
        # 先分离表格块与普通文本，表格块作为原子单元处理
        plain_parts, table_parts = _split_table_block(page.text)

        # 普通文本部分：按原有缓冲逻辑合并
        for part in plain_parts:
            part = part.strip()
            if not part:
                continue
            if buffered_chars and buffered_chars + len(part) > chunk_chars:
                flush()
            if len(part) <= chunk_chars:
                buffer.append(Page(page.number, part))
                buffered_chars += len(part) + 1
            else:
                flush()
                for piece in splitter.split_text(part):
                    piece = piece.strip()
                    if piece:
                        chunks.append(Chunk(len(chunks), page.number, page.number, piece))
                if len(chunks) > max_chunks:
                    raise PlatformError(413, "document_too_long",
                                        f"文档切分后超过 {max_chunks} 块，请拆分合同或调大 chunkChars")

        # 表格块：原子加入，保持「行 = 一条」
        flush()
        for table_body in table_parts:
            add_atomic(table_body, page.number)

        if len(chunks) > max_chunks:
            raise PlatformError(413, "document_too_long",
                                f"文档切分后超过 {max_chunks} 块，请拆分合同或调大 chunkChars")

    flush()

    if not chunks:
        raise PlatformError(422, "empty_document", "文档没有可抽取的正文")
    if len(chunks) > max_chunks:
        raise PlatformError(413, "document_too_long", f"文档切分后共 {len(chunks)} 块，超过 {max_chunks} 块上限")
    return chunks
