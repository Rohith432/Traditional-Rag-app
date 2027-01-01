"""Where a labelled passage sits in a parsed document, and when a result counts as finding it.

Labels are matched with any whitespace between words, because PDF text breaks lines. The rule for a passage split across
chunks: it counts as found at the first rank where the results so far, from that file, together cover all of it. A
result that holds only part of a passage earns nothing by itself.
"""
from __future__ import annotations

import math
import re

Span = tuple[int, int]


def find(passage: str, text: str) -> list[Span]:
    return [m.span() for m in re.finditer(r"\s+".join(map(re.escape, passage.split())), text)]


def covered(span: Span, text: str, pieces: list[Span]) -> bool:
    return all(text[i].isspace() or any(a <= i < b for a, b in pieces) for i in range(*span))


def found_at(relevant: list[dict], texts: dict[str, str], results: list[tuple[str, Span]]) -> list[int | None]:
    """For each labelled passage, the rank (from 1) that completes it, or None."""
    out = []
    for r in relevant:
        text = texts[r["file"]]
        spans, pieces, rank = find(r["contains"], text), [], None
        for n, (name, piece) in enumerate(results, 1):
            if name == r["file"]:
                pieces.append(piece)
                if any(covered(s, text, pieces) for s in spans):
                    rank = n
                    break
        out.append(rank)
    return out


def score(ranks: list[int | None], k: int) -> dict[str, float]:
    """Precision counts results that complete a new passage. nDCG adds 1/log2(rank+1) per passage, over the value for
    one passage per rank from the top, and stops at 1 because one chunk can hold several passages."""
    hits = [r for r in ranks if r and r <= k]
    ideal = sum(1 / math.log2(i + 2) for i in range(min(k, len(ranks))))
    return {"recall": len(hits) / len(ranks), "precision": len(set(hits)) / k, "hit": float(bool(hits)),
            "mrr": 1 / min(hits) if hits else 0.0, "ndcg": min(1.0, sum(1 / math.log2(r + 1) for r in hits) / ideal)}
