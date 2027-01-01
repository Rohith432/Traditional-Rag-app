"""Split a document into chunks whose text is an exact slice of the document."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.interfaces import Block, Chunk

SENTENCE = re.compile(r"(?<=[.!?\u0964\u3002])\s+(?=\S)|\n+")


def count_tokens(text: str) -> int:
    """Provider-neutral estimate: about 4 characters per token in English, 1.5 elsewhere."""
    wide = sum(ord(c) > 0x24F for c in text)
    return int((len(text) - wide) / 4 + wide / 1.5) + 1


@dataclass(frozen=True)
class Unit:
    start: int
    end: int
    tokens: int
    page: int | None
    new_paragraph: bool


def assemble(blocks: list[Block]) -> tuple[str, list[int]]:
    """Document text, plus where each block starts in it."""
    starts, pos = [], 0
    for b in blocks:
        starts.append(pos)
        pos += len(b.text) + 2
    return "\n\n".join(b.text for b in blocks), starts


def chunk_blocks(blocks: list[Block], size: int = 512, overlap: int = 64,
                 strategy: str = "recursive") -> tuple[str, list[Chunk]]:
    text, starts = assemble(blocks)
    chunks: list[Chunk] = []
    i = 0
    while i < len(blocks):
        # Neighbouring prose in one section is packed together; a table stands alone.
        j = i + 1
        first = blocks[i]
        if first.kind != "table":
            while j < len(blocks) and blocks[j].kind == first.kind and (
                    strategy == "fixed" or blocks[j].section == first.section):
                j += 1
        units = [u for b, s in zip(blocks[i:j], starts[i:j]) for u in _units(b, s, size)]
        keep = 0 if first.kind == "table" else overlap
        for group in _pack(units, size, keep, by_paragraph=strategy == "recursive" and first.kind == "text"):
            a, b = group[0].start, group[-1].end
            header = first.header if first.kind == "table" and not text[a:b].startswith(first.header) else ""
            pages = [u.page for u in group if u.page is not None]
            chunks.append(Chunk(text[a:b], a, b, len(chunks), "\n".join(filter(None, (first.section, header))),
                                first.section, min(pages, default=None), max(pages, default=None), first.kind))
        i = j
    return text, chunks


def _units(block: Block, base: int, size: int) -> list[Unit]:
    """Sentences for prose, lines for tables and code; anything still too long is cut at spaces."""
    splitter = SENTENCE if block.kind == "text" else re.compile(r"\n")
    spans, pos = [], 0
    for m in splitter.finditer(block.text):
        spans.append((pos, m.start(), "\n\n" in m[0]))
        pos = m.end()
    spans.append((pos, len(block.text), False))
    units, paragraph = [], True
    for a, b, ends_paragraph in spans:
        while a < b:
            end = b
            while count_tokens(block.text[a:end]) > size:
                shorter = a + max(1, int((end - a) * 0.9))
                space = block.text.rfind(" ", a + 1, shorter)
                end = space if space > a + (shorter - a) // 2 else shorter
            if block.text[a:end].strip():
                units.append(Unit(base + a, base + end, count_tokens(block.text[a:end]), block.page, paragraph))
                paragraph = False
            a = end
        paragraph = paragraph or ends_paragraph
    return units


def _pack(units: list[Unit], size: int, overlap: int, by_paragraph: bool):
    group: list[Unit] = []
    total = 0
    for n, u in enumerate(units):
        cut = total + u.tokens > size
        if by_paragraph and u.new_paragraph and not cut and total >= size // 2:
            length = u.tokens
            for v in units[n + 1:]:
                if v.new_paragraph or total + length > size:
                    break
                length += v.tokens
            cut = total + length > size
        if group and cut:
            yield group
            tail: list[Unit] = []
            kept = 0
            for v in reversed(group[1:]):
                if kept + v.tokens > overlap or kept + v.tokens + u.tokens > size:
                    break
                tail.insert(0, v)
                kept += v.tokens
            group, total = tail, kept
        group.append(u)
        total += u.tokens
    if group:
        yield group
