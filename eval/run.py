"""Compare retrieval settings on labelled questions, and check answers when a model is configured.
Costs money when cloud models are set.

  python -m eval.run                                          the configured defaults
  python -m eval.run --embedder standin-lsa --modes keyword hybrid
  python -m eval.run --strategies recursive fixed --sizes 256 512 --overlaps 0 12% --baseline recursive-512-61-keyword
  python -m eval.run --answers                                also generate and check answers
  python -m eval.run --split test                             held-out questions, for a final check only

Every option with several values is swept. See eval/match.py for how a passage split across chunks is counted.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
import sqlite3
import statistics as st
import subprocess
import tempfile
import time
import uuid
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
from unittest.mock import patch

from app.chunking import chunkers
from app.config import Settings, load_settings
from app.generation.generator import generate, select
from app.ingestion.parsers import parse
from app.ingestion.pipeline import Ingestor
from app.interfaces import Chunk
from app.providers import make_embedder, make_llm, make_reranker
from app.retrieval import pipeline as retrieval
from app.storage.sqlite import Store
from eval.match import found_at, score
from eval.standin import NOTICE, StandinLsaEmbedder
from eval.stats import interval, percentile

HERE = Path(__file__).parent
REGISTRY = HERE.parent / "experiments" / "registry.jsonl"
BUDGETS = (1000, 2000, 4000)  # estimated tokens of context
ABLATIONS = ("context", "overlap", "dedupe", "vector", "keyword", "rerank")


@dataclass(frozen=True)
class Config:
    strategy: str
    size: int
    overlap: int
    mode: str
    fusion: str = ""  # hybrid only
    weight: float | None = None  # weighted fusion only
    rerank: bool = False
    without: str = ""

    @property
    def name(self) -> str:
        fusion = f"-{self.fusion}{'' if self.weight is None else self.weight}" if self.fusion else ""
        return (f"{self.strategy}-{self.size}-{self.overlap}-{self.mode}{fusion}{'+rerank' if self.rerank else ''}"
                f"{'-no-' + self.without if self.without else ''}")

    @property
    def index(self) -> tuple:
        """Configurations with the same key share one index."""
        return self.strategy, self.size, self.overlap, self.without == "context"

    def ablate(self, part: str) -> Config | None:
        """The same configuration without one part, or None if it does not use that part."""
        if part in ("vector", "keyword"):
            other = "keyword" if part == "vector" else "vector"
            return replace(self, mode=other, fusion="", weight=None) if self.mode == "hybrid" else None
        if part == "overlap":
            return replace(self, overlap=0) if self.overlap else None
        if part == "rerank":
            return replace(self, rerank=False) if self.rerank else None
        return replace(self, without=part)


def arguments() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--split", choices=["dev", "test"], default="dev")
    p.add_argument("--strategies", nargs="+", choices=["recursive", "fixed", "semantic", "parent_child"])
    p.add_argument("--sizes", type=int, nargs="+", help="chunk sizes in estimated tokens")
    p.add_argument("--overlaps", nargs="+", help="tokens, or a share of the chunk size such as 12%%")
    p.add_argument("--modes", nargs="+", choices=["keyword", "vector", "hybrid"])
    p.add_argument("--fusion", nargs="+", choices=["rrf", "weighted"])
    p.add_argument("--weights", type=float, nargs="+", help="share given to vector search in weighted fusion")
    p.add_argument("--rerank", nargs="+", choices=["on", "off"], help="default: off, and on when a reranker is set")
    p.add_argument("--k", type=int, nargs="+", default=[3, 6])
    p.add_argument("--ablate", nargs="+", choices=ABLATIONS, default=[], help="add a copy of each setting without this part")
    p.add_argument("--baseline", help="name of the configuration to compare with (default: the first)")
    p.add_argument("--embedder", choices=["configured", "standin-lsa"], default="configured")
    p.add_argument("--misses", action="store_true", help="print the questions that were not fully answered by the results")
    p.add_argument("--answers", action="store_true", help="generate answers with the last configuration")
    p.add_argument("--registry", type=Path, default=REGISTRY)
    p.add_argument("--out", type=Path)
    return p


def overlap_tokens(value: str, size: int) -> int:
    n = int(size * float(value[:-1]) / 100) if value.endswith("%") else int(value)
    if not 0 <= n < size // 2:
        raise ValueError(f"Overlap {value} must be less than half of chunk size {size}")
    return n


def configs(a, s: Settings, has_embedder: bool, has_reranker: bool) -> list[Config]:
    modes = a.modes or (["keyword", "vector", "hybrid"] if has_embedder else ["keyword"])
    strategies = a.strategies or [s.chunk_strategy]
    if not has_embedder and (set(modes) - {"keyword"} or "semantic" in strategies):
        raise ValueError("Vector and hybrid search and semantic chunking need an embedder: set EMBEDDING_PROVIDER and "
                         "EMBEDDING_MODEL, or add --embedder standin-lsa")
    if a.rerank and "on" in a.rerank and not has_reranker:
        raise ValueError("--rerank on needs RERANK_PROVIDER and RERANK_MODEL")
    fusions = a.fusion or [s.fusion]
    for name, module, used in [(x, chunkers, x in strategies) for x in ("semantic", "parent_child")] + [
            ("weighted", retrieval, "weighted" in fusions and "hybrid" in modes)]:
        if used and f'"{name}"' not in inspect.getsource(module):  # it would silently run as something else
            raise ValueError(f"'{name}' is not available yet: {module.__name__} does not implement it")
    reranks = a.rerank or (["off", "on"] if has_reranker else ["off"])
    out: dict[Config, None] = {}
    for strategy, size in product(strategies, a.sizes or [s.chunk_tokens]):
        if size < 1 or strategy == "parent_child" and size >= s.parent_tokens:
            raise ValueError(f"Chunk size {size} must be positive, and below PARENT_TOKENS for parent_child")
        overlaps = [overlap_tokens(o, size) for o in a.overlaps] if a.overlaps else [min(s.chunk_overlap, size // 4)]
        for overlap in [0] if strategy == "semantic" else overlaps:  # semantic chunks never overlap
            for mode, fusion, rerank in product(modes, fusions, reranks):
                hybrid = mode == "hybrid"
                for weight in (a.weights or [s.fusion_weight]) if hybrid and fusion == "weighted" else [None]:
                    c = Config(strategy, size, overlap, mode, fusion if hybrid else "", weight, rerank == "on")
                    out[c] = None
    for part in a.ablate:
        found = [x for c in list(out) if not c.without and (x := c.ablate(part))]
        if not found:
            raise ValueError(f"--ablate {part} has no effect: no chosen configuration uses it")
        out |= dict.fromkeys(found)
    return list(out)


def dataset() -> tuple[dict[str, bytes], list[dict], str]:
    files = {f.name: f.read_bytes() for f in sorted((HERE / "corpus").iterdir())}
    raw = (HERE / "questions.json").read_bytes()
    digest = hashlib.sha256(raw)
    for name, data in files.items():
        digest.update(f"\0{name}\0{len(data)}\0".encode() + data)
    return files, json.loads(raw), digest.hexdigest()[:16]


def git_commit() -> dict:
    def git(*args):
        return subprocess.run(["git", "--no-optional-locks", *args], cwd=HERE, capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD") or None, "uncommitted_changes": bool(git("status", "--porcelain"))}


def build_index(folder: Path, files: dict[str, bytes], s: Settings, embedder, context: bool) -> tuple[Store, dict[str, str]]:
    store = Store(folder)
    ingest = Ingestor(store, s, embedder)
    with nullcontext() if context else patch.object(Chunk, "search_text", property(lambda c: c.text)):
        for name, data in files.items():
            ingest.run(store.add("eval", name, Path(name).suffix, data))
    ingest.close()
    if bad := [f"{d['filename']}: {d['error']}" for d in store.list("eval") if d["status"] != "ready"]:
        raise SystemExit(f"Ingestion failed: {bad[0]}")
    db = sqlite3.connect(store.path)
    try:
        return store, dict(db.execute("SELECT filename, text FROM documents"))
    finally:
        db.close()


def spans(hits, parents: bool = False) -> list[tuple[str, tuple[int, int]]]:
    return [(h.filename, (h.parent_start, h.parent_end) if parents and h.parent_text else (h.start, h.end))
            for h in hits]


def measure(c: Config, retriever, questions: list[dict], texts: dict[str, str], k: int, misses: bool) -> tuple[dict, list[float]]:
    """Scores per question for each metric, and the time of each search in ms."""
    options = {"dedupe": False} if c.without == "dedupe" else {}
    rows, times = [], []
    found = {q["id"]: retriever.retrieve("eval", q["question"], 30, mode=c.mode, rerank=c.rerank, **options).hits for q in questions}
    for q in questions:
        t = time.perf_counter()
        r = retriever.retrieve("eval", q["question"], k, mode=c.mode, rerank=c.rerank, **options)
        times.append((time.perf_counter() - t) * 1000)
        if r.warnings:
            raise SystemExit(f"Not a fair run: {r.warnings[0]}")
        row = score(found_at(q["relevant"], texts, spans(r.hits)), k)
        if c.strategy == "parent_child":
            row["parent_recall"] = score(found_at(q["relevant"], texts, spans(r.hits, parents=True)), k)["recall"]
        # Chunk counts flatter big chunks. This asks what fits in the same amount of text sent to the model.
        for budget in BUDGETS:
            row[f"recall_{budget}_tokens"] = score(found_at(q["relevant"], texts, spans(select(found[q["id"]], budget), parents=True)),
                                                   30)["recall"]
        if misses and row["recall"] < 1:
            print(f"  missed [{c.name} k={k}] {q['id']} {q['question']}")
        rows.append(row)
    return {m: [r[m] for r in rows] for m in rows[0]}, times


def same(text: str) -> str:
    return text.lower().replace(",", "")


def states(answer: str, expected: str) -> bool:
    """Whole words and numbers only: 24 is not in 240 or 2024."""
    return re.search(rf"(?<![\w.]){re.escape(same(expected))}(?![\d]|\.\d)", same(answer)) is not None


def check_answers(c: Config, retriever, llm, questions: list[dict], texts: dict[str, str], budget: int) -> list[dict]:
    out = []
    for q in questions:
        hits = select(retriever.retrieve("eval", q["question"], mode=c.mode, rerank=c.rerank).hits, budget)
        ans = generate(llm, q["question"], hits)
        cited = [hits[n - 1] for n in ans.citations]
        seen = spans([h for h in cited if h.parent_text], parents=True) + spans([h for h in cited if not h.parent_text])
        out.append({
            "id": q["id"], "category": q["category"], "status": ans.status, "answer": ans.text, "warnings": ans.warnings,
            "correct": ans.status == "not_found" if not q["relevant"] else
                       ans.status != "not_found" and all(states(ans.text, x) for x in q["answer_contains"]),
            "citation_ok": None if not q["relevant"] else any(found_at(q["relevant"], texts, seen))})
    return out


def report(rows: list[dict], baseline: str):
    print("\nMean [95% bootstrap interval] over questions")
    for r in rows:
        print(f"\n{r['name']} k={r['config']['k']}  ({r['chunks']} chunks, {r['questions']} questions, "
              f"search median {r['latency_ms']['median']} ms, p95 {r['latency_ms']['p95']} ms)")
        for m, v in r["scores"].items():
            d = (r["difference"] or {}).get(m)
            change = f"   vs baseline {d['mean']:+.3f} [{d['low']:+.3f}, {d['high']:+.3f}]" if d else ""
            print(f"  {m:<18} {v['mean']:.3f} [{v['low']:.3f}, {v['high']:.3f}]{change}")
    print(f"\nBaseline: {baseline}. Differences are paired by question at the same k; one whose interval includes 0 is not clear.")
    if len(rows) > 10:
        print("With this many comparisons, some intervals exclude 0 by chance; confirm a winner once on the test split.")


def main(argv: list[str] | None = None):
    p = arguments()
    a = p.parse_args(argv)
    settings = load_settings({"RAG_AUTH": "off"} | {k: v for k, v in os.environ.items() if k not in ("RAG_AUTH", "RAG_API_KEYS")})
    files, everything, digest = dataset()
    standin = a.embedder == "standin-lsa"
    reranker, llm = make_reranker(settings.rerank), make_llm(settings.llm)
    if a.answers and not llm:
        p.error("--answers needs LLM_PROVIDER and LLM_MODEL")
    if min(a.k) < 1:
        p.error("--k must be positive")
    try:
        chosen = configs(a, settings, standin or bool(settings.embedding), bool(reranker))
    except ValueError as e:
        p.error(str(e))
    names = [c.name for c in chosen]
    baseline = a.baseline or names[0]
    if baseline not in names:
        p.error(f"Unknown baseline '{baseline}'. Choose from: {', '.join(names)}")
    if a.split == "test" and len(chosen) > 2:
        p.error("The test split is for a final check: compare at most two configurations on it")
    embedder = (StandinLsaEmbedder([t for n, d in files.items() for b in parse(n, d).blocks for t in b.text.split("\n\n")])
                if standin else make_embedder(settings.embedding))
    notice = NOTICE if standin else None
    if notice:
        print(f"NOTE: {notice}.")

    questions = [q for q in everything if q["split"] == a.split]
    answerable = [q for q in questions if q["relevant"]]
    results, answers = {}, []
    for key in dict.fromkeys(c.index for c in chosen):
        group = [c for c in chosen if c.index == key]
        base = replace(settings, chunk_strategy=key[0], chunk_tokens=key[1], chunk_overlap=key[2])
        with tempfile.TemporaryDirectory() as folder:
            store, texts = build_index(Path(folder), files, base, embedder, context=not key[3])
            chunks = sum(d["chunk_count"] for d in store.list("eval"))
            for c in group:
                s = replace(base, fusion=c.fusion or base.fusion, fusion_weight=base.fusion_weight if c.weight is None else c.weight)
                retriever = retrieval.Retriever(store, s, embedder, reranker)
                for k in a.k:
                    results[c, k] = (*measure(c, retriever, answerable, texts, k, a.misses), chunks)
                if a.answers and c == chosen[-1]:
                    answers = check_answers(c, retriever, llm, questions, texts, s.context_tokens)

    common = {"run": uuid.uuid4().hex[:12], "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "split": a.split, "dataset": digest, "git": git_commit(), "note": notice}
    first = chosen[names.index(baseline)]
    rows = []
    for c in chosen:
        for k in a.k:
            values, times, chunks = results[c, k]
            against = results[first, k][0]
            uses_vectors = c.mode != "keyword" or c.strategy == "semantic"
            rows.append({"id": f"{common['run']}-{len(rows) + 1}"} | common | {
                "name": c.name,
                "config": asdict(c) | {"k": k, "candidates": settings.candidates, "min_similarity": settings.min_similarity,
                                       "rrf_k": settings.rrf_k}
                | ({"parent_tokens": settings.parent_tokens} if c.strategy == "parent_child" else {})
                | ({"semantic_percentile": settings.semantic_percentile} if c.strategy == "semantic" else {}),
                "models": {"embedding": embedder.signature if uses_vectors else None,
                           "rerank": reranker.signature if c.rerank else None},
                "chunks": chunks, "questions": len(answerable),
                "scores": {m: interval(v) for m, v in values.items()}, "baseline": baseline,
                "difference": None if c == first else {m: interval([x - y for x, y in zip(v, against[m])])
                                                       for m, v in values.items() if m in against},
                "latency_ms": {"median": round(st.median(times), 1), "p95": round(percentile(times, 0.95), 1)}})
    report(rows, baseline)
    if answers:
        n = len(answers)
        summary = {"model": llm.signature, "correct": sum(x["correct"] for x in answers),
                   "citation_ok": sum(x["citation_ok"] or 0 for x in answers), "questions": n,
                   "answerable": sum(x["citation_ok"] is not None for x in answers)}
        next(r for r in rows if r["name"] == names[-1])["answers"] = summary
        print(f"\nAnswers ({llm.signature}, {names[-1]}, k={settings.top_k}): correct {summary['correct']}/{n}, "
              f"citation supports it {summary['citation_ok']}/{summary['answerable']}. Read failures by hand:")
        for x in answers:
            if not x["correct"] or x["citation_ok"] is False:
                print(f"  {x['id']} [{x['status']}] {x['answer'][:300]}")
    if notice:
        print(f"NOTE: {notice}.")
    a.registry.parent.mkdir(parents=True, exist_ok=True)
    with a.registry.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    print(f"{len(rows)} rows added to {a.registry}")
    if a.out:
        a.out.write_text(json.dumps({"retrieval": rows, "answers": answers}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
