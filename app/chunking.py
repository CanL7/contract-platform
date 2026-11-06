"""按条款边界分块，保留页码范围。"""

from __future__ import annotations

from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .errors import PlatformError
from .parsers import Page

SEPARATORS = ["\n第", "\n", "。", "；", "！", "？", "，", ""]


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

    for page in pages:
        if buffered_chars and buffered_chars + len(page.text) > chunk_chars:
            flush()
        if len(page.text) <= chunk_chars:
            buffer.append(page)
            buffered_chars += len(page.text) + 1
            continue
        flush()
        for piece in splitter.split_text(page.text):
            piece = piece.strip()
            if piece:
                chunks.append(Chunk(len(chunks), page.number, page.number, piece))
        if len(chunks) > max_chunks:
            raise PlatformError(413, "document_too_long",
                                f"文档切分后超过 {max_chunks} 块，请拆分合同或调大 chunkChars")
    flush()

    if not chunks:
        raise PlatformError(422, "empty_document", "文档没有可抽取的正文")
    if len(chunks) > max_chunks:
        raise PlatformError(413, "document_too_long", f"文档切分后共 {len(chunks)} 块，超过 {max_chunks} 块上限")
    return chunks
