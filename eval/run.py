"""Measure retrieval, and answers when a model is configured. Costs money when cloud models are set.

  python -m eval.run                 retrieval only
  python -m eval.run --answers       also generate and check answers
  python -m eval.run --split test    held-out questions (use only for a final check)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics as st
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from app.config import load_settings
from app.generation.generator import generate, select
from app.ingestion.pipeline import Ingestor
from app.providers import make_embedder, make_llm, make_reranker
from app.retrieval.pipeline import Retriever
from app.storage.sqlite import Store

HERE = Path(__file__).parent


def score(hits, relevant, k) -> dict:
    """A passage counts once, at the first hit that contains it."""
    found, gains = set(), []
    for h in hits[:k]:
        new = {i for i, r in enumerate(relevant) if h.filename == r["file"] and r["contains"] in h.text} - found
        found |= new
        gains.append(bool(new))
    ideal = sum(1 / math.log2(i + 2) for i in range(min(k, len(relevant))))
    return {"recall": len(found) / len(relevant), "hit": float(bool(found)), "precision": sum(gains) / k,
            "mrr": next((1 / (i + 1) for i, g in enumerate(gains) if g), 0.0),
            "ndcg": sum(g / math.log2(i + 2) for i, g in enumerate(gains)) / ideal}


def same(text: str) -> str:
    return text.lower().replace(",", "")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--split", choices=["dev", "test"], default="dev")
    p.add_argument("--k", type=int, default=3)
    p.add_argument("--sizes", type=int, nargs="+", default=[512])
    p.add_argument("--answers", action="store_true")
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    settings = load_settings({"RAG_AUTH": "off"} | {k: v for k, v in os.environ.items() if k not in ("RAG_AUTH", "RAG_API_KEYS")})
    embedder, reranker, llm = make_embedder(settings.embedding), make_reranker(settings.rerank), make_llm(settings.llm)
    if a.answers and not llm:
        p.error("--answers needs LLM_PROVIDER and LLM_MODEL")
    questions = [q for q in json.loads((HERE / "questions.json").read_text()) if q["split"] == a.split]
    answerable = [q for q in questions if q["relevant"]]
    modes = [("keyword", False)] + ([("vector", False), ("hybrid", False)] if embedder else [])
    if reranker:
        modes += [(modes[-1][0], True)]
    rows, answers = [], []
    for size in a.sizes:
        with tempfile.TemporaryDirectory() as folder:
            s = replace(settings, chunk_tokens=size, chunk_overlap=min(settings.chunk_overlap, size // 4))
            store = Store(Path(folder))
            ingest, retriever = Ingestor(store, s, embedder), Retriever(store, s, embedder, reranker)
            for f in sorted((HERE / "corpus").iterdir()):
                ingest.run(store.add("eval", f.name, f.suffix, f.read_bytes()))
            ingest.close()
            if bad := [d["error"] for d in store.list("eval") if d["status"] != "ready"]:
                raise SystemExit(f"Ingestion failed: {bad[0]}")
            for mode, rerank in modes:
                results, times = [], []
                for q in answerable:
                    t = time.perf_counter()
                    r = retriever.retrieve("eval", q["question"], a.k, mode=mode, rerank=rerank)
                    times.append((time.perf_counter() - t) * 1000)
                    if r.warnings:
                        raise SystemExit(f"Not a fair run: {r.warnings[0]}")
                    results.append(score(r.hits, q["relevant"], a.k))
                    if results[-1]["recall"] < 1:
                        print(f"  missed [{mode}{'+rerank' if rerank else ''} {size}] {q['id']} {q['question']}")
                rows.append({"retrieval": mode + ("+rerank" if rerank else ""), "chunk_tokens": size, "k": a.k,
                             "chunks": sum(d["chunk_count"] for d in store.list("eval")), "questions": len(results)}
                            | {m: round(st.mean(x[m] for x in results), 3) for m in results[0]}
                            | {"median_ms": round(st.median(times), 1)})
            if a.answers and size == a.sizes[0]:
                mode, rerank = modes[-1]
                for q in questions:
                    hits = select(retriever.retrieve("eval", q["question"], mode=mode, rerank=rerank).hits, s.context_tokens)
                    ans = generate(llm, q["question"], hits)
                    cited = [hits[n - 1] for n in ans.citations]
                    answers.append({
                        "id": q["id"], "category": q["category"], "status": ans.status, "answer": ans.text, "warnings": ans.warnings,
                        "correct": ans.status == "not_found" if not q["relevant"] else
                                   ans.status != "not_found" and all(same(x) in same(ans.text) for x in q["answer_contains"]),
                        "citation_ok": not q["relevant"] or any(h.filename == r["file"] and r["contains"] in h.text
                                                                for h in cited for r in q["relevant"])})
    print("\n" + " | ".join(rows[0]))
    for r in rows:
        print(" | ".join(map(str, r.values())))
    if answers:
        n = len(answers)
        print(f"\nAnswers ({llm.signature}): correct {sum(x['correct'] for x in answers)}/{n}, "
              f"citation supports it {sum(x['citation_ok'] for x in answers)}/{n}. Read failures by hand:")
        for x in answers:
            if not (x["correct"] and x["citation_ok"]):
                print(f"  {x['id']} [{x['status']}] {x['answer'][:300]}")
    if a.out:
        a.out.write_text(json.dumps({"split": a.split, "embedding": embedder and embedder.signature, "llm": llm and llm.signature,
                                     "rerank": reranker and reranker.signature, "retrieval": rows, "answers": answers},
                                    indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
