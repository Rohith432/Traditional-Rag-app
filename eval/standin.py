"""A stand-in embedder, so vector search can be exercised with no model and no network.

It is classic latent semantic analysis: TF-IDF plus truncated SVD, fitted on the evaluation corpus itself. It knows no
synonyms or languages beyond that corpus, so ITS RESULTS DO NOT PREDICT REAL EMBEDDING MODELS. Use it to check that the
pipeline and the experiment runner work, never to choose a configuration. Needs numpy.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

NOTICE = "standin-lsa is not a real embedding model; its results do not predict real embedding models"
WORD = re.compile(r"[\w\u0900-\u097F]+")  # \w alone breaks Hindi words at their vowel signs


class StandinLsaEmbedder:
    def __init__(self, texts: list[str], dimensions: int = 128):
        try:
            import numpy as np
        except ImportError:
            raise SystemExit("The stand-in embedder needs numpy: pip install numpy") from None
        self.np = np
        counts = [Counter(self._words(t)) for t in texts]
        seen = Counter(w for c in counts for w in c)
        self.index = {w: i for i, w in enumerate(sorted(seen))}
        self.idf = np.array([math.log((1 + len(texts)) / (1 + seen[w])) + 1 for w in self.index], dtype=np.float32)
        _, _, axes = np.linalg.svd(self._tfidf(counts), full_matrices=False)
        self.axes = axes[:dimensions].T
        digest = hashlib.sha256("\0".join(texts).encode()).hexdigest()[:12]
        self.signature = f"standin-lsa|{self.axes.shape[1]}|{digest}"

    @staticmethod
    def _words(text: str) -> list[str]:
        return WORD.findall(text.lower())

    def _tfidf(self, counts: list[Counter]):
        m = self.np.zeros((len(counts), len(self.index)), dtype=self.np.float32)
        for row, c in zip(m, counts):
            for w, n in c.items():
                if w in self.index:
                    row[self.index[w]] = 1 + math.log(n)
        m *= self.idf
        return m / self.np.maximum(self.np.linalg.norm(m, axis=1, keepdims=True), 1e-9)

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        if not texts:
            return []
        v = self._tfidf([Counter(self._words(t)) for t in texts]) @ self.axes
        v = self.np.hstack([v, self.np.full((len(texts), 1), 1e-3, dtype=v.dtype)])  # never all zero, so cosine exists
        return (v / self.np.linalg.norm(v, axis=1, keepdims=True)).tolist()
