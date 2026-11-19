"""按条款边界分块，保留页码范围。"""

from __future__ import annotations

from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .errors import PlatformError
from .parsers import Page, TABLE_START, TABLE_END

SEPARATORS = ["\n第", "\n", "。", "；", "！", "？", "，", ""]


def _split_table_block(text: str) -> list[tuple[str, str]]:
    """把文本按表格块拆成按原文顺序排列的片段列表，每项为 (kind, content)。

    kind 取值："text" 表示普通文本，"table" 表示表格块。返回顺序与原文一致，
    调用方可按序交替处理，避免丢失表格与正文的相对位置。表格块已去掉标记，
    保留「一行一条」的换行结构。
    """
    if TABLE_START not in text:
        return [("text", text)] if text.strip() else []

    segments: list[tuple[str, str]] = []
    remaining = text
    while True:
        start = remaining.find(TABLE_START)
        if start == -1:
            if remaining.strip():
                segments.append(("text", remaining))
            break
        if remaining[:start].strip():
            segments.append(("text", remaining[:start]))
        end = remaining.find(TABLE_END, start)
        if end == -1:
            # 标记未闭合，降级为普通文本并剥离残留的表格标记，避免字面量污染 chunk
            tail = remaining[start:].replace(TABLE_START, "").replace(TABLE_END, "")
            if tail.strip():
                segments.append(("text", tail))
            break
        table_body = remaining[start + len(TABLE_START):end].strip()
        if table_body:
            segments.append(("table", table_body))
        remaining = remaining[end + len(TABLE_END):]
    return segments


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
        """把表格块作为原子单元加入，保持「行 = 一条」不被拆散。

        若表格块本身超过 chunk_chars，则按行边界切分为多个 chunk（每行仍完整保留），
        避免超大表格超过模型上下文/maxTokens 导致抽取失败。
        """
        text = text.strip()
        if not text:
            return
        if len(text) <= chunk_chars:
            chunks.append(Chunk(len(chunks), page_number, page_number, text))
            return

        # 超长表格：按行边界切分，保证单行不被拆散；单行仍超限时再按 chunk_chars 硬切
        lines = text.split("\n")
        piece: list[str] = []
        piece_chars = 0
        for line in lines:
            line = line.rstrip()
            if not line:
                continue
            # 单行就超过上限：先 flush 已有片段，再对该行切分，
            # 避免产出仍超限的 chunk（例如解析器把整张表压成一行的情况）。
            # 优先在列分隔符「 | 」处断开，尽量不把一条记录劈成两半；
            # 找不到分隔符说明这是超长文本行，直接交给 splitter（自带 overlap），
            # 避免手写硬切造成丢字符或窗口间无重叠。
            if len(line) > chunk_chars:
                if piece:
                    chunks.append(Chunk(len(chunks), page_number, page_number, "\n".join(piece)))
                    piece, piece_chars = [], 0
                sep = " | "
                start = 0
                while start < len(line):
                    end = min(start + chunk_chars, len(line))
                    cut_at_sep = False
                    if end < len(line):
                        cut = line.rfind(sep, start, end)
                        if cut != -1 and cut > start:
                            end = cut
                            cut_at_sep = True
                    if cut_at_sep:
                        seg = line[start:end].strip()
                        if seg:
                            chunks.append(Chunk(len(chunks), page_number, page_number, seg))
                        start = end + len(sep)
                    else:
                        # 无列分隔符：整行作为一段长文本交给 splitter 切分（带 overlap）
                        for piece_text in splitter.split_text(line[start:]):
                            piece_text = piece_text.strip()
                            if piece_text:
                                chunks.append(Chunk(len(chunks), page_number, page_number, piece_text))
                        if len(chunks) > max_chunks:
                            raise PlatformError(413, "document_too_long",
                                                f"文档切分后超过 {max_chunks} 块，请拆分合同或调大 chunkChars")
                        break
                continue
            if piece and piece_chars + len(line) + 1 > chunk_chars:
                chunks.append(Chunk(len(chunks), page_number, page_number, "\n".join(piece)))
                piece, piece_chars = [], 0
            piece.append(line)
            piece_chars += len(line) + 1
        if piece:
            chunks.append(Chunk(len(chunks), page_number, page_number, "\n".join(piece)))

    for page in pages:
        # 按原文顺序拆分普通文本与表格块，表格块作为原子单元处理
        for kind, content in _split_table_block(page.text):
            if kind == "table":
                # 表格块：原子加入，保持「行 = 一条」
                flush()
                add_atomic(content, page.number)
                continue

            # 普通文本部分：按原有缓冲逻辑合并
            part = content.strip()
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

        if len(chunks) > max_chunks:
            raise PlatformError(413, "document_too_long",
                                f"文档切分后超过 {max_chunks} 块，请拆分合同或调大 chunkChars")

    flush()

    if not chunks:
        raise PlatformError(422, "empty_document", "文档没有可抽取的正文")
    if len(chunks) > max_chunks:
        raise PlatformError(413, "document_too_long", f"文档切分后共 {len(chunks)} 块，超过 {max_chunks} 块上限")
    return chunks
