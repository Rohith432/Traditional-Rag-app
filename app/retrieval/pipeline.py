"""One retrieval pass: vector + keyword search, rank fusion, optional reranking."""
from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from app.chunking.chunkers import count_tokens
from app.config import Settings
from app.interfaces import Embedder, Hit, ProviderError, Reranker
from app.storage.sqlite import Store

log = logging.getLogger(__name__)
RRF_K = 60
MAX_FETCH = 4096  # the most sqlite-vec returns
WIDER = {"list": 12, "comparison": 12}  # answers spread over more passages than a single fact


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


def fuse_weighted(vector: list[tuple[int, float]], keyword: list[tuple[int, float]],
                  weight: float) -> list[tuple[int, float]]:
    """Weighted sum of min-max scores. A list on its own gets full weight, and a list with weight 0 is left out.
    Equal scores say nothing about how good the matches are, so they count as half."""
    if not vector or not keyword:
        weight = 1.0 if vector else 0.0
    vector, keyword = vector if weight > 0 else [], keyword if weight < 1 else []
    scores: dict[int, float] = {}
    for found, share in ((vector, weight), (keyword, 1 - weight)):
        low, high = min((v for _, v in found), default=0), max((v for _, v in found), default=0)
        for item, v in found:
            scores[item] = scores.get(item, 0) + share * ((v - low) / (high - low) if high > low else 0.5)
    return sorted(scores.items(), key=lambda p: -p[1])


def settings_for(intent: str, top_k: int) -> int:
    """How many passages to use. Intent never lowers it, so a wrong guess costs tokens and not the answer."""
    return max(top_k, WIDER.get(intent, 0))


def share(ranked: list, document: Callable, cover: list[str], places: int) -> list:
    """The first places of a ranking. Covered documents take turns for a fair part of them; the rest goes by rank."""
    fair, seen, turn = max(1, places // (len(cover) + 1)), Counter(), []
    for item in ranked:
        name = document(item)
        turn.append(seen[name] if name in cover and seen[name] < fair else fair)
        seen[name] += 1
    return [ranked[i] for i in sorted(range(len(ranked)), key=turn.__getitem__)[:places]]


class Retriever:
    def __init__(self, store: Store, settings: Settings, embedder: Embedder | None, reranker: Reranker | None,
                 vectors=None):
        """vectors: an AnswerCache, to avoid embedding the same question again."""
        self.store, self.settings, self.embedder, self.reranker = store, settings, embedder, reranker
        self.vectors = vectors

    def _embed(self, owner: str, query: str) -> list[float]:
        known = self.vectors and self.vectors.vector(owner, self.embedder.signature, query)
        if not known:
            known = self.embedder.embed([query], "query")[0]
            if self.vectors:
                self.vectors.put_vector(owner, self.embedder.signature, query, known)
        return known

    def retrieve(self, owner: str, query: str, top_k: int | None = None, document_ids=None, file_types=None,
                 mode: str = "hybrid", rerank: bool = True, dedupe: bool = True,
                 cover: list[str] = ()) -> Retrieval:
        """cover names two or more documents to compare: each gets places in the results if it has any match."""
        s, out = self.settings, Retrieval([], [])
        top_k, scores = top_k or s.top_k, {}
        pool = max(s.candidates, top_k)
        # Every candidate matters to a reranker; otherwise only the results shown must be different passages.
        need = pool if rerank and self.reranker else top_k
        cover = list(dict.fromkeys(cover))
        cover = cover if len(cover) > 1 else []
        depth = MAX_FETCH if cover else pool  # a long document can fill the pool and hide the others
        first: dict[str, int] | None = {} if dedupe else None
        by_vector: list[tuple[int, float]] = []
        by_keyword: list[tuple[int, float]] = []

        if mode in ("hybrid", "vector") and self.embedder:
            try:
                with _timed(out, "embed_query"):
                    vector = self._embed(owner, query)
                with _timed(out, "vector_search"):
                    by_vector = self._different(owner, depth, need, first, cover, lambda k: [
                        (i, v) for i, v in self.store.search_vectors(owner, self.embedder.signature, vector, k,
                                                                     document_ids, file_types) if v >= s.min_similarity])
                for i, v in by_vector:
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
                by_keyword = self._different(owner, depth, need, first, cover, lambda k: self.store.search_keywords(
                    owner, query, k, document_ids, file_types))
            for i, v in by_keyword:
                scores.setdefault(i, {})["keyword"] = round(v, 4)

        fused = (fuse_weighted(by_vector, by_keyword, s.fusion_weight) if s.fusion == "weighted"
                 else fuse([[i for i, _ in found] for found in (by_vector, by_keyword)], s.rrf_k))
        fused_score = dict(fused)
        ranked = [i for i, _ in fused]
        if cover:
            kept = set(share(ranked, self.store.documents_of(owner, ranked).get, cover, pool))
            ranked = [i for i in ranked if i in kept]
        out.candidates = self.store.hits(owner, ranked[:pool])
        for hit in out.candidates:
            hit.scores = scores[hit.chunk_id] | {"fused": round(fused_score[hit.chunk_id], 5)}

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
        out.hits = share(out.candidates, lambda h: h.document_id, cover, top_k) if cover else out.candidates[:top_k]
        return out

    def whole(self, owner: str, document_id: str, budget: int) -> Retrieval | None:
        """Every chunk of a document in reading order, without the text that neighbours share. None if it does not fit."""
        out, end, used = Retrieval([], []), 0, 0
        with _timed(out, "read_document"):
            for h in self.store.hits(owner, self.store.chunk_ids(owner, document_id, 4 * max(0, budget))):
                text = h.text[end - h.start:].lstrip("\n") if end > h.start else h.text
                if not text.strip():
                    continue
                used += count_tokens(h.context) + 30 + count_tokens(text)  # as select() counts it
                if used > budget:
                    return None
                out.hits.append(replace(h, text=text, start=h.end - len(text), parent_text="", parent_start=None,
                                        parent_end=None, parent_page_start=None, parent_page_end=None))
                end = h.end
        out.candidates = out.hits
        return out if out.hits else None

    def _different(self, owner: str, pool: int, need: int, first: dict[str, int] | None, cover: list[str],
                   search) -> list[tuple[int, float]]:
        """Up to pool results, each passage once under the first id seen for it in any list. Searches further while
        copies leave fewer than need. first is None to keep copies. Documents to compare each keep their own copy."""
        k = min(pool, MAX_FETCH)
        while True:
            found = search(k)
            if first is None:
                return found
            ids = [i for i, _ in found]
            keys, different = self.store.passage_keys(owner, ids), {}
            if cover:
                keys = {i: keys[i] + d if d in cover else keys[i]
                        for i, d in self.store.documents_of(owner, ids).items() if i in keys}
            for i, v in found:
                if i in keys:
                    different.setdefault(keys[i], (i, v))
            if len(different) >= need or len(found) < k or k == MAX_FETCH:
                return [(first.setdefault(key, i), v) for key, (i, v) in list(different.items())[:pool]]
            k = min(k * 8, MAX_FETCH)


class _timed:
    def __init__(self, out: Retrieval, name: str):
        self.out, self.name = out, name

    def __enter__(self):
        self.start = time.perf_counter()

    def __exit__(self, *_):
        self.out.timings_ms[self.name] = round((time.perf_counter() - self.start) * 1000, 1)
