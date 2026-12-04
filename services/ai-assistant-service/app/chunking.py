"""Text extraction (PDF / DOCX / TXT) with page tracking, and token-based chunking
with overlap. Chunks never cross a page boundary, so every citation has an exact page."""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from functools import lru_cache

import tiktoken


@lru_cache(maxsize=4)
def encoding(name: str):
    return tiktoken.get_encoding(name)


def count_tokens(text: str, encoding_name: str) -> int:
    return len(encoding(encoding_name).encode(text))


# --------------------------------------------------------------------------- extraction
def extract_pages(filename: str, data: bytes) -> list[tuple[int, str]]:
    """Return [(page_number, text)], page numbers starting at 1."""
    name = filename.lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        pages = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    elif name.endswith(".docx"):
        pages = _docx_pages(data)
    elif name.endswith((".txt", ".md")):
        text = data.decode("utf-8", errors="replace")
        # a form feed (\f) marks a page break in plain-text documents
        pages = [(i + 1, part) for i, part in enumerate(text.split("\f"))]
    else:
        raise ValueError(f"unsupported document type: {filename}")
    return [(n, clean(t)) for n, t in pages if clean(t)]


def _docx_pages(data: bytes) -> list[tuple[int, str]]:
    """DOCX has no fixed pages; explicit page breaks (and Word's last-rendered page
    breaks) are used to number pages so citations match what a reader sees."""
    import docx
    from docx.oxml.ns import qn

    document = docx.Document(io.BytesIO(data))
    pages: dict[int, list[str]] = {1: []}
    page = 1
    for para in document.paragraphs:
        breaks = 0
        for br in para._element.iter(qn("w:br")):
            if br.get(qn("w:type")) == "page":
                breaks += 1
        breaks += sum(1 for _ in para._element.iter(qn("w:lastRenderedPageBreak")))
        if breaks and para.text.strip() == "":
            page += breaks
            pages.setdefault(page, [])
            continue
        page += breaks
        pages.setdefault(page, []).append(para.text)
    for table in document.tables:  # tables are appended to the last page
        for row in table.rows:
            pages[page].append(" | ".join(cell.text.strip() for cell in row.cells))
    return [(n, "\n".join(lines)) for n, lines in sorted(pages.items())]


def clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace(" ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------- chunking
@dataclass
class Chunk:
    page: int
    index: int
    text: str
    tokens: int


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _units(text: str) -> list[str]:
    return [u.strip() for u in _SENTENCE_SPLIT.split(text) if u and u.strip()]


def chunk_pages(pages: list[tuple[int, str]], chunk_size: int, overlap: int, encoding_name: str) -> list[Chunk]:
    """Sentence-aware token chunking: sentences are packed into chunks of at most
    `chunk_size` tokens; the next chunk starts with the trailing sentences of the
    previous one (up to `overlap` tokens) so facts spanning a boundary are not lost."""
    if overlap >= chunk_size:
        raise ValueError("overlap must be smaller than chunk size")
    enc = encoding(encoding_name)
    chunks: list[Chunk] = []
    for page, text in pages:
        units: list[tuple[str, int]] = []
        for unit in _units(text):
            ids = enc.encode(unit)
            if len(ids) <= chunk_size:
                units.append((unit, len(ids)))
            else:  # very long sentence: hard split by tokens
                step = chunk_size - overlap
                for start in range(0, len(ids), step):
                    piece = ids[start:start + chunk_size]
                    units.append((enc.decode(piece), len(piece)))
        current: list[tuple[str, int]] = []
        size = 0
        for unit, n in units:
            if current and size + n > chunk_size:
                chunks.append(_make(page, len(chunks), current))
                carry: list[tuple[str, int]] = []
                carried = 0
                for prev in reversed(current):
                    if carried + prev[1] > overlap:
                        break
                    carry.insert(0, prev)
                    carried += prev[1]
                current, size = carry, carried
            current.append((unit, n))
            size += n
        if current:
            chunks.append(_make(page, len(chunks), current))
    return chunks


def _make(page: int, index: int, units: list[tuple[str, int]]) -> Chunk:
    text = "\n".join(u for u, _ in units)
    return Chunk(page=page, index=index, text=text, tokens=sum(n for _, n in units))
