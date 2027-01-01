"""Split a document into chunks whose text is an exact slice of the document."""
from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from statistics import quantiles

from app.interfaces import Block, Chunk

SENTENCE = re.compile(r"(?<=[.!?\u0964\u3002])\s+(?=\S)|\n+|(?<=[\u3002\uff01\uff1f])(?=[^\s\u3002\uff01\uff1f\u300d\u300f\u201d\u2019\uff09])")
LABEL = re.compile(r"[(\[]?\w{1,6}([.)]\w{1,4})*[.)\]]{1,2}")  # a clause or list number, such as 4.2. or (a)


def count_tokens(text: str) -> int:
    """Provider-neutral estimate: about 4 characters per token in English, 1.5 elsewhere."""
    wide = 0 if text.isascii() else sum(ord(c) > 0x24F for c in text)
    return int((len(text) - wide) / 4 + wide / 1.5) + 1


@dataclass(frozen=True, slots=True)  # a large file has millions
class Unit:
    start: int
    end: int
    tokens: int
    page: int | None
    new_paragraph: bool
    section: str = ""


def assemble(blocks: list[Block]) -> tuple[str, list[int]]:
    """Document text, plus where each block starts in it."""
    starts, pos = [], 0
    for b in blocks:
        starts.append(pos)
        pos += len(b.text) + 2
    return "\n\n".join(b.text for b in blocks), starts


def chunk_blocks(blocks: list[Block], size: int = 512, overlap: int = 64, strategy: str = "recursive",
                 parent_size: int = 1536, percentile: int = 90,
                 embed: Callable[[list[str]], list[list[float]]] | None = None) -> tuple[str, list[Chunk]]:
    """embed is needed by the semantic strategy only."""
    text, starts = assemble(blocks)
    runs = _runs(blocks, starts, size, across_sections=strategy == "fixed")
    minimum, topics = size // 4, set()
    if strategy == "semantic":
        if embed is None:
            raise ValueError("Semantic chunking needs an embedding function")
        prose_runs = [units for first, units in runs if first.kind == "text"]
        topics = _topic_starts(prose_runs, text, minimum, percentile, embed)
    chunks: list[Chunk] = []
    for first, units in runs:
        prose, table = first.kind == "text", first.kind == "table"
        by_paragraph = prose and strategy in ("recursive", "parent_child")
        nested = strategy == "parent_child" and not table
        for family in _pack(units, parent_size, 0, by_paragraph) if nested else [units]:
            parent = (family[0].start, family[-1].end, *_pages(family)) if nested else ()
            groups = (_split_topics(family, topics, size, minimum) if prose and strategy == "semantic"
                      else _pack(family, size, 0 if table else overlap, by_paragraph))
            for group in groups:
                a, b = group[0].start, group[-1].end
                header = first.header if table and not text[a:b].startswith(first.header) else ""
                section = group[0].section
                chunks.append(Chunk(text[a:b], a, b, len(chunks), "\n".join(filter(None, (section, header))),
                                    section, *_pages(group), first.kind, *parent))
    return text, chunks


def _pages(units: list[Unit]) -> tuple[int | None, int | None]:
    pages = [u.page for u in units if u.page is not None]
    return min(pages, default=None), max(pages, default=None)


def _runs(blocks: list[Block], starts: list[int], size: int, across_sections: bool) -> list[tuple[Block, list[Unit]]]:
    """Neighbouring prose in one section is packed together; a table stands alone."""
    runs, i = [], 0
    while i < len(blocks):
        j, first = i + 1, blocks[i]
        if first.kind != "table":
            while j < len(blocks) and blocks[j].kind == first.kind and (
                    across_sections or blocks[j].section == first.section):
                j += 1
        runs.append((first, [u for b, s in zip(blocks[i:j], starts[i:j]) for u in _units(b, s, size)]))
        i = j
    return runs


def _topic_starts(runs: list[list[Unit]], text: str, minimum: int, percentile: int, embed) -> set[int]:
    """Offsets of sentences unusually far from the one before, judged against the whole document."""
    runs = [r for r in runs if sum(u.tokens for u in r) >= 2 * minimum]  # shorter runs are never split
    units = [u for r in runs for u in r]
    if not units:
        return set()
    vectors = dict(zip((u.start for u in units), embed([text[u.start:u.end] for u in units]), strict=True))
    gaps = {b.start: _distance(vectors[a.start], vectors[b.start]) for r in runs for a, b in zip(r, r[1:])}
    if len(gaps) < 2:
        return set()
    limit = quantiles(gaps.values(), n=100, method="inclusive")[percentile - 1]
    return {start for start, gap in gaps.items() if gap > limit}


def _distance(a: list[float], b: list[float]) -> float:
    norm = math.hypot(*a) * math.hypot(*b)
    return round(1 - sum(x * y for x, y in zip(a, b)) / norm, 6) if norm else 1.0


def _split_topics(units: list[Unit], topics: set[int], size: int, minimum: int):
    """Cut at the first topic change that leaves at least the minimum on both sides, else as late as possible."""
    i, left = 0, sum(u.tokens for u in units)
    while i < len(units):
        total, best, end = 0, 0, i
        while end < len(units) and (end == i or total + units[end].tokens <= size):
            total += units[end].tokens
            end += 1
            if total >= minimum and (left == total or left - total >= minimum):
                best = end
                if end < len(units) and units[end].start in topics:
                    break
        end = best or end
        yield units[i:end]
        left -= sum(u.tokens for u in units[i:end])
        i = end


def _units(block: Block, base: int, size: int) -> list[Unit]:
    """Sentences for prose, lines for tables and code; anything still too long is cut at spaces."""
    splitter = SENTENCE if block.kind == "text" else re.compile(r"\n")
    spans, pos = [], 0
    for m in splitter.finditer(block.text):
        if m.start() - pos < 20 and "\n" not in m[0] and LABEL.fullmatch(block.text, pos, m.start()):
            continue  # keep "4.2." with its clause
        spans.append((pos, m.start(), "\n\n" in m[0]))
        pos = m.end()
    spans.append((pos, len(block.text), False))
    units, paragraph = [], True
    for a, b, ends_paragraph in spans:
        while a < b:
            end = b
            if b - a > 4 * size:  # no chunk holds more characters; without this, one huge line takes hours
                space = block.text.rfind(" ", a + 2 * size, a + 4 * size)
                end = space if space > 0 else a + 4 * size
            while count_tokens(block.text[a:end]) > size:
                shorter = a + max(1, int((end - a) * 0.9))
                space = block.text.rfind(" ", a + 1, shorter)
                end = space if space > a + (shorter - a) // 2 else shorter
            if block.text[a:end].strip():
                units.append(Unit(base + a, base + end, count_tokens(block.text[a:end]), block.page, paragraph,
                                  block.section))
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
            for i in range(n + 1, len(units)):  # a slice would copy the rest of the document each time
                v = units[i]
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
