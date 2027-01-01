import io
import math
import re
import time
import zlib

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.config import Settings
from app.interfaces import Completion, ProviderError

ALICE, BOB = "alice-key-0123456789", "bob-key-0123456789ab"


class FakeEmbedder:
    """Hashed bag of words: deterministic, and similar text gets similar vectors."""
    signature = "fake|1"

    def __init__(self):
        self.embedded, self.broken = [], False

    def embed(self, texts, kind):
        if self.broken:
            raise ProviderError("embeddings down")
        if kind == "document":
            self.embedded += texts
        out = []
        for t in texts:
            v = [0.01] * 64
            for w in re.findall(r"\w+", t.lower()):
                v[zlib.crc32(w.encode()) % 64] += 1
            n = math.sqrt(sum(x * x for x in v))
            out.append([x / n for x in v])
        return out


class FakeLLM:
    signature = "fake/llm"

    def __init__(self):
        self.reply, self.calls, self.broken = "Yes [1].", [], False

    def complete(self, system, user):
        self.calls.append((system, user))
        if self.broken:
            raise ProviderError("llm down")
        return Completion(self.reply, 100, 10)


class Api:
    def __init__(self, client, llm, embedder):
        self.client, self.llm, self.embedder = client, llm, embedder

    def call(self, method, path, key=ALICE, **kw):
        return self.client.request(method, "/api" + path, headers={"Authorization": f"Bearer {key}"}, **kw)

    def wait(self, document_id, key=ALICE):
        for _ in range(600):
            doc = self.call("GET", f"/documents/{document_id}", key).json()
            if doc["status"] in ("ready", "failed"):
                return doc
            time.sleep(0.02)
        raise AssertionError("ingestion did not finish")

    def upload(self, name, data, key=ALICE):
        data = data.encode() if isinstance(data, str) else data
        r = self.call("POST", "/documents", key, files=[("files", (name, io.BytesIO(data)))])
        assert r.status_code == 202, r.text
        return r.json()[0]

    def add(self, name, data, key=ALICE):
        return self.wait(self.upload(name, data, key)["id"], key)

    def ask(self, question, key=ALICE, **kw):
        return self.call("POST", "/ask", key, json={"question": question} | kw)


@pytest.fixture
def make_api(tmp_path):
    clients = []

    def make(reranker=None, embedder=True, **settings):
        llm, emb = FakeLLM(), FakeEmbedder() if embedder else None
        s = Settings(**({"users": {ALICE: "alice", BOB: "bob"}, "data_dir": tmp_path, "requests_per_minute": 1000}
                        | settings))
        client = TestClient(create_app(s, llm=llm, embedder=emb, reranker=reranker))
        client.__enter__()
        clients.append(client)
        return Api(client, llm, emb)
    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def api(make_api):
    return make_api()
