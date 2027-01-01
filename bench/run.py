"""Measure the app's own speed and memory with instant fake models, so provider time is excluded.

  python -m bench.run --chunks 1000 10000 50000 --users 1 8 32 --out bench/results.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import statistics as st
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import uvicorn

from app.api.main import create_app
from app.config import Settings
from app.interfaces import Chunk, Completion
from app.storage.sqlite import Store

DIM, KEY, PORT = 1024, "bench-key-0123456789", 8799


class InstantEmbedder:
    signature = "bench|instant"

    def embed(self, texts, kind):
        out = []
        for t in texts:
            rng = random.Random(t)
            v = [rng.gauss(0, 1) for _ in range(DIM)]
            n = math.sqrt(sum(x * x for x in v))
            out.append([x / n for x in v])
        return out


class InstantLLM:
    signature = "bench/instant"

    def complete(self, system, user):
        return Completion("Answer [1].")


def rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS"):
            return int(line.split()[1]) / 1024
    return 0.0


def words(rng: random.Random, n: int) -> str:
    return " ".join(f"word{int(rng.paretovariate(0.6)) % 20000}" for _ in range(n))


def percentile(values: list[float], p: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * p))]


def fill(store: Store, total: int, rng: random.Random, have: int):
    """Write chunks straight to the store, so large sizes do not need hours of parsing."""
    embedder, per_doc = InstantEmbedder(), 500
    for n in range(have, total, per_doc):
        doc = store.add("bench", f"{n}.txt", ".txt", f"doc {n}".encode())
        texts = [words(rng, 250) for _ in range(min(per_doc, total - n))]
        text, chunks, pos = "\n\n".join(texts), [], 0
        for i, t in enumerate(texts):
            chunks.append(Chunk(t, pos, pos + len(t), i))
            pos += len(t) + 2
        store.publish(doc, text, chunks, [], "bench", embedder.signature, embedder.embed(texts, "document"))


def load(url: str, users: int, requests: int, rng: random.Random) -> dict:
    questions = [" ".join(f"word{rng.randint(50, 20000)}" for _ in range(8)) for _ in range(requests)]
    client = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {KEY}"}, timeout=120,
                          limits=httpx.Limits(max_connections=users))

    def one(q):
        t = time.perf_counter()
        r = client.post("/api/ask", json={"question": q})
        return r.status_code, (time.perf_counter() - t) * 1000
    start = time.perf_counter()
    with ThreadPoolExecutor(users) as pool:
        done = list(pool.map(one, questions))
    took, times = time.perf_counter() - start, [t for _, t in done]
    return {"users": users, "requests": requests, "errors": sum(s != 200 for s, _ in done),
            "per_second": round(requests / took, 1), "p50_ms": round(st.median(times), 1), "p95_ms": round(percentile(times, .95), 1)}


def ingest(client: httpx.Client, files: list[tuple[str, bytes]]) -> float:
    start = time.perf_counter()
    for name, data in files:
        client.post("/api/documents", files={"files": (name, data)}).raise_for_status()
    while any(d["status"] in ("queued", "processing") for d in client.get("/api/documents").json()):
        time.sleep(0.05)
    bad = [d for d in client.get("/api/documents").json() if d["status"] == "failed"]
    if bad:
        raise SystemExit(f"Ingestion failed: {bad[0]['error']}")
    return time.perf_counter() - start


def pdf(pages: int, rng: random.Random) -> bytes:
    import io

    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out)
    for _ in range(pages):
        for n in range(45):
            c.drawString(50, 790 - 16 * n, words(rng, 11))
        c.showPage()
    c.save()
    return out.getvalue()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--chunks", type=int, nargs="+", default=[1000, 10000])
    p.add_argument("--users", type=int, nargs="+", default=[1, 8, 32])
    p.add_argument("--requests", type=int, default=200)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    rng = random.Random(7)
    result = {"machine": {"cpus": os.cpu_count(), "python": platform.python_version()}, "vector_size": DIM,
              "note": "Fake models answer instantly. Real use adds provider time.", "ingestion": [], "queries": []}
    with tempfile.TemporaryDirectory() as folder:
        settings = Settings(users={KEY: "bench", KEY + "x": "files"}, data_dir=Path(folder), requests_per_minute=10**9)
        app = create_app(settings, llm=InstantLLM(), embedder=InstantEmbedder())
        server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="error", access_log=False))
        import logging
        logging.getLogger("rag").setLevel(logging.ERROR)
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        url = f"http://127.0.0.1:{PORT}"
        result["memory_idle_mb"] = round(rss_mb())
        client = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {KEY}x"}, timeout=120)
        for label, files in [("50 text files, 2,000 words each", [(f"{i}.txt", words(rng, 2000).encode()) for i in range(50)]),
                             ("5 PDFs, 20 pages each", [(f"{i}.pdf", pdf(20, rng)) for i in range(5)]),
                             ("1 text file, 20 MB", [("big.txt", (words(rng, 2_200_000)[:20_000_000]).encode())])]:
            took = ingest(client, files)
            result["ingestion"].append({"files": label, "seconds": round(took, 1), "memory_mb": round(rss_mb())})
            print(result["ingestion"][-1], flush=True)
        store, have = Store(Path(folder)), 0
        for total in sorted(a.chunks):
            fill(store, total, rng, have)
            have = total
            size = sum(f.stat().st_size for f in Path(folder).glob("rag.db*")) / 1e6
            for users in a.users:
                row = {"chunks": total, "database_mb": round(size)} | load(url, users, a.requests, rng) | {"memory_mb": round(rss_mb())}
                result["queries"].append(row)
                print(row, flush=True)
        server.should_exit = True
        time.sleep(0.5)
    if a.out:
        a.out.write_text(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
