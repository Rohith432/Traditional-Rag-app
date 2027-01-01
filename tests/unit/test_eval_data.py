import json
from collections import Counter
from functools import cache
from pathlib import Path

import pytest

from app.chunking.chunkers import assemble
from app.ingestion.parsers import parse
from eval import run
from eval.build_corpus import build
from eval.match import find, found_at, score
from eval.standin import StandinLsaEmbedder

HERE = Path(__file__).parents[2] / "eval"
QUESTIONS = json.loads((HERE / "questions.json").read_text())
LABELS = [(q["id"], r["file"], r["contains"]) for q in QUESTIONS for r in q["relevant"]]


@cache
def text_of(name):
    return assemble(parse(name, (HERE / "corpus" / name).read_bytes()).blocks)[0]


@pytest.mark.parametrize("question,file,passage", LABELS)
def test_labelled_passage_is_in_the_parsed_corpus(question, file, passage):
    assert find(passage, text_of(file))


def test_questions_are_unique_complete_and_balanced():
    assert len({q["id"] for q in QUESTIONS}) == len({q["question"] for q in QUESTIONS}) == len(QUESTIONS) >= 80
    assert all(set(q) == {"id", "category", "question", "relevant", "answer_contains", "split"} for q in QUESTIONS)
    split = {s: Counter(q["category"] for q in QUESTIONS if q["split"] == s) for s in ("dev", "test")}
    assert split["dev"] == split["test"] and len(split["dev"]) == 14
    unanswerable = [q for q in QUESTIONS if not q["relevant"]]
    assert len(unanswerable) >= 10 and all(q["category"] == "absent" for q in unanswerable)


def test_corpus_is_large_and_mixed():
    files = list((HERE / "corpus").iterdir())
    assert len(files) >= 25 and {".md", ".html", ".csv", ".txt", ".docx", ".pdf"} <= {f.suffix for f in files}
    assert sum(len(text_of(f.name).split()) for f in files) >= 25_000


def test_split_passage_counts_only_when_all_of_it_is_returned():
    texts = {"a": "one two\nthree four", "b": "one two three"}
    label = [{"file": "a", "contains": "two three"}]
    assert found_at(label, texts, [("a", (0, 7))]) == [None]
    assert found_at(label, texts, [("a", (0, 7)), ("b", (0, 13)), ("a", (8, 18))]) == [3]
    assert found_at(label, texts, [("b", (0, 13)), ("a", (0, 18))]) == [2]


def test_scores():
    assert score([1, None], 2) == pytest.approx({"recall": 0.5, "precision": 0.5, "hit": 1, "mrr": 1, "ndcg": 0.6131}, abs=1e-4)
    assert score([1, 1], 2)["ndcg"] == 1 and score([4], 3)["recall"] == 0


def test_committed_corpus_matches_its_sources():
    for name, data in build().items():
        if not name.endswith((".docx", ".pdf")):  # these also depend on library versions
            assert (HERE / "corpus" / name).read_bytes() == data, name


def test_run_writes_complete_registry_rows(tmp_path, monkeypatch):
    for role in ("LLM", "EMBEDDING", "RERANK"):
        monkeypatch.delenv(f"{role}_PROVIDER", raising=False)
        monkeypatch.delenv(f"{role}_MODEL", raising=False)
    path = tmp_path / "registry.jsonl"
    run.main(["--sizes", "256", "--overlaps", "0", "12%", "--k", "6", "--registry", str(path)])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["name"] for r in rows] == ["recursive-256-0-keyword", "recursive-256-30-keyword"]
    for r in rows:
        assert {"id", "date", "config", "dataset", "models", "scores", "git"} <= set(r)
        assert r["scores"]["recall"]["low"] <= r["scores"]["recall"]["mean"] <= r["scores"]["recall"]["high"]
    assert rows[0]["difference"] is None and "recall" in rows[1]["difference"]


@pytest.mark.parametrize("args", [["--modes", "hybrid"], ["--split", "test", "--sizes", "128", "256", "512"],
                                  ["--baseline", "nope"], ["--overlaps", "50%"]])
def test_unfair_or_impossible_runs_are_refused(args, monkeypatch):
    monkeypatch.delenv("EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    with pytest.raises(SystemExit) as e:
        run.main(args)
    assert e.value.code == 2


def test_standin_embedder_says_what_it_is():
    pytest.importorskip("numpy")
    e = StandinLsaEmbedder(["red pump seal", "blue pump hose", "leave policy"], 2)
    vectors = e.embed(["pump", "unknown words"], "query")
    assert e.signature.startswith("standin-lsa|") and all(sum(x * x for x in v) == pytest.approx(1) for v in vectors)
