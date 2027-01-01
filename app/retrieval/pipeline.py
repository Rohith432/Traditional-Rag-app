"""One retrieval pass: vector + keyword search, rank fusion, optional reranking."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from app.config import Settings
from app.interfaces import Embedder, Hit, ProviderError, Reranker
from app.storage.sqlite import Store

log = logging.getLogger(__name__)
RRF_K = 60


@dataclass
class Retrieval:
    hits: list[Hit]
    candidates: list[Hit]
    timings_ms: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def fuse(rankings: list[list[int]], k: int = RRF_K) -> list[tuple[int, float]]:
    """Reciprocal rank fusion. Ties keep first-seen order, so results are repeatable."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda p: -p[1])


class Retriever:
    def __init__(self, store: Store, settings: Settings, embedder: Embedder | None, reranker: Reranker | None):
        self.store, self.settings, self.embedder, self.reranker = store, settings, embedder, reranker

    def retrieve(self, owner: str, query: str, top_k: int | None = None, document_ids=None, file_types=None,
                 mode: str = "hybrid", rerank: bool = True) -> Retrieval:
        s, out = self.settings, Retrieval([], [])
        top_k, scores = top_k or s.top_k, {}
        pool = max(s.candidates, top_k)
        rankings: list[list[int]] = []

        if mode in ("hybrid", "vector") and self.embedder:
            try:
                with _timed(out, "embed_query"):
                    vector = self.embedder.embed([query], "query")[0]
                with _timed(out, "vector_search"):
                    found = self.store.search_vectors(owner, self.embedder.signature, vector, pool,
                                                      document_ids, file_types)
                found = [(i, v) for i, v in found if v >= s.min_similarity]
                rankings.append([i for i, _ in found])
                for i, v in found:
                    scores.setdefault(i, {})["vector"] = round(v, 4)
            except ProviderError as e:
                if mode == "vector":
                    raise
                log.warning("query embedding failed: %s", e)
                out.warnings.append(f"Vector search was unavailable, so only keyword search was used: {e}")
        elif mode == "vector":
            raise ProviderError("No embedding model is configured")
        if mode in ("hybrid", "keyword"):
            with _timed(out, "keyword_search"):
                found = self.store.search_keywords(owner, query, pool, document_ids, file_types)
            rankings.append([i for i, _ in found])
            for i, v in found:
                scores.setdefault(i, {})["keyword"] = round(v, 4)

        fused = fuse(rankings)
        fused_score = dict(fused)
        seen: set[str] = set()
        for hit in self.store.hits(owner, [i for i, _ in fused]):
            if hit.content_hash not in seen:  # the same passage in two files is shown once
                seen.add(hit.content_hash)
                hit.scores = scores[hit.chunk_id] | {"fused": round(fused_score[hit.chunk_id], 5)}
                out.candidates.append(hit)
        out.candidates = out.candidates[:pool]

        if rerank and self.reranker and out.candidates:
            try:
                with _timed(out, "rerank"):
                    values = self.reranker.rerank(query, [f"{h.context}\n{h.text}".strip() for h in out.candidates])
                for hit, v in zip(out.candidates, values):
                    hit.scores["rerank"] = round(v, 4)
                out.candidates.sort(key=lambda h: -h.scores["rerank"])
            except ProviderError as e:
                log.warning("rerank failed: %s", e)
                out.warnings.append(f"Reranking was unavailable, so the original order was kept: {e}")
        out.hits = out.candidates[:top_k]
        return out


class _timed:
    def __init__(self, out: Retrieval, name: str):
        self.out, self.name = out, name

    def __enter__(self):
        self.start = time.perf_counter()

    def __exit__(self, *_):
        self.out.timings_ms[self.name] = round((time.perf_counter() - self.start) * 1000, 1)
