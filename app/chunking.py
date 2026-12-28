"""按条款边界分块，保留页码范围。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .errors import PlatformError
from .parsers import Page, TABLE_START, TABLE_END

SEPARATORS = ["\n第", "\n", "。", "；", "！", "？", "，", ""]

# 条款编号两级识别（轻量正则，限定行首，防止误匹配正文里的“按第3条约定”）：
#   一级：第X条（中文/数字）
#   二级：一、/1.1 等层级序号
_CLAUSE_NO_RE = re.compile(r"^\s*第\s*([一二三四五六七八九十百千万零〇\d]+)\s*条", re.MULTILINE)
_CLAUSE_TITLE_RE = re.compile(r"^\s*第\s*[一二三四五六七八九十百千万零〇\d]+\s*条\s*[（(]?([^（(\n]{0,40})", re.MULTILINE)
_LEVEL2_NO_RE = re.compile(r"^\s*([一二三四五六七八九十]+)[、.．]")
_LEVEL2_DOT_RE = re.compile(r"^\s*(\d+(?:\.\d+)+)")


def _detect_clause(text: str) -> tuple[str, str]:
    """从文本开头识别条款编号与标题，识别不到返回空串。

    两级识别：优先「第X条」，其次「一、」/「1.1」等序号。仅做轻量正则，不做复杂文档树。
    """
    stripped = text.strip()
    m = _CLAUSE_NO_RE.search(stripped)
    if m:
        clause_no = "第" + m.group(1) + "条"
        t = _CLAUSE_TITLE_RE.search(stripped)
        title = (t.group(1).strip() if t else "").rstrip("。；;，,")
        return clause_no, title
    m2 = _LEVEL2_DOT_RE.match(stripped) or _LEVEL2_NO_RE.match(stripped)
    if m2:
        return m2.group(1), ""
    return "", ""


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
    clause_no: str = ""
    clause_title: str = ""
    char_start: int = 0
    char_end: int = 0

    @property
    def page_label(self) -> str:
        if self.page_start == self.page_end:
            return f"第 {self.page_start} 页"
        return f"第 {self.page_start}-{self.page_end} 页"


def split_pages(
    pages: list[Page],
    chunk_chars: int,
    overlap: int,
    max_chunks: int,
    separators: list[str] | None = None,
) -> list[Chunk]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_chars,
        chunk_overlap=overlap,
        separators=separators if separators is not None else SEPARATORS,
        keep_separator=True,
    )
    chunks: list[Chunk] = []
    buffer: list[Page] = []
    buffered_chars = 0
    # 全文字符游标：为每个 chunk 记录在整篇正文中的字符起止，供证据定位。
    char_cursor = 0

    def make_chunk(text: str, page_start: int, page_end: int) -> Chunk:
        nonlocal char_cursor
        clause_no, clause_title = _detect_clause(text)
        start = char_cursor
        char_cursor += len(text)
        return Chunk(
            index=len(chunks),
            page_start=page_start,
            page_end=page_end,
            text=text,
            clause_no=clause_no,
            clause_title=clause_title,
            char_start=start,
            char_end=char_cursor,
        )

    def flush() -> None:
        nonlocal buffer, buffered_chars
        if buffer:
            text = "\n".join(page.text for page in buffer).strip()
            if text:
                chunks.append(make_chunk(text, buffer[0].number, buffer[-1].number))
        buffer, buffered_chars = [], 0

    def add_atomic(text: str, page_number: int) -> None:
        """把表格块作为原子单元加入，保持「行 = 一条」不被拆散。

        若表格块本身超过 chunk_chars，则按行边界切分为多个 chunk（每行仍完整保留），
        避免超大表格超过模型上下文/maxTokens 导致抽取失败；跨块时每块自动补回首行表头。
        """
        text = text.strip()
        if not text:
            return
        if len(text) <= chunk_chars:
            chunks.append(make_chunk(text, page_number, page_number))
            return

        # 超长表格：按行边界切分，保证单行不被拆散；单行仍超限时再按 chunk_chars 硬切
        lines = text.split("\n")
        header = lines[0] if lines else ""  # 首行表头，跨块时每块补回
        piece: list[str] = []
        piece_chars = 0
        emitted_first = False

        def flush_piece(with_header: bool) -> None:
            nonlocal piece, piece_chars, emitted_first
            if not piece:
                return
            body = "\n".join(piece)
            if with_header and header and piece[0].strip() != header.strip():
                body = header + "\n" + body
            chunks.append(make_chunk(body, page_number, page_number))
            piece, piece_chars = [], 0
            emitted_first = True

        for line in lines:
            line = line.rstrip()
            if not line:
                continue
            if len(line) > chunk_chars:
                flush_piece(with_header=emitted_first)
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
                            chunks.append(make_chunk(seg, page_number, page_number))
                        start = end + len(sep)
                    else:
                        for piece_text in splitter.split_text(line[start:]):
                            piece_text = piece_text.strip()
                            if piece_text:
                                chunks.append(make_chunk(piece_text, page_number, page_number))
                        if len(chunks) > max_chunks:
                            raise PlatformError(413, "document_too_long",
                                                f"文档切分后超过 {max_chunks} 块，请拆分合同或调大 chunkChars")
                        break
                emitted_first = True
                continue
            if piece and piece_chars + len(line) + 1 > chunk_chars:
                flush_piece(with_header=emitted_first)
            piece.append(line)
            piece_chars += len(line) + 1
        if piece:
            flush_piece(with_header=emitted_first)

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
                        chunks.append(make_chunk(piece, page.number, page.number))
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
