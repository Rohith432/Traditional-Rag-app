"""Background ingestion: parse, chunk, embed, publish."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from app.chunking.chunkers import chunk_blocks
from app.config import Settings
from app.ingestion import parsers, sandbox
from app.ingestion.dates import document_date
from app.interfaces import Embedder, ProviderError
from app.storage.sqlite import Store, sha

log = logging.getLogger(__name__)


class Ingestor:
    def __init__(self, store: Store, settings: Settings, embedder: Embedder | None):
        self.store, self.settings, self.embedder = store, settings, embedder
        self.pool = ThreadPoolExecutor(2, thread_name_prefix="ingest")

    def resume(self):
        """Pick up work interrupted by a restart."""
        for document_id in self.store.unfinished():
            self.submit(document_id)

    def submit(self, document_id: str):
        self.pool.submit(self.run, document_id)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def run(self, document_id: str):
        try:
            job = self.store.start(document_id)
            if job:
                self._process(*job)
        except (parsers.ParseError, ProviderError) as e:
            self.store.fail(document_id, str(e))
        except Exception:
            log.exception("ingestion failed for %s", document_id)
            self.store.fail(document_id, "Unexpected error while processing the file")

    def _process(self, doc: dict, data: bytes):
        s, name = self.settings, doc["pending_name"] or doc["filename"]
        parsed = sandbox.parse(name, data, s)
        text, chunks = chunk_blocks(parsed.blocks, s.chunk_tokens, s.chunk_overlap, s.chunk_strategy,
                                    s.parent_tokens, s.semantic_percentile,
                                    self.embedder and (lambda texts: self.embedder.embed(texts, "document")))
        vectors = signature = None
        if self.embedder:
            signature = self.embedder.signature
            known = self.store.known_vectors(doc["id"], signature)
            new = {sha(c.search_text): c.search_text for c in chunks}
            new = {h: t for h, t in new.items() if h not in known}
            known.update(zip(new, self.embedder.embed(list(new.values()), "document")))
            vectors = [known[sha(c.search_text)] for c in chunks]
        self.store.publish(doc["id"], text, chunks, parsed.warnings, parsers.VERSION, signature, vectors,
                           document_date(text, name))
