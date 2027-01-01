import pytest

from app.chunking.chunkers import chunk_blocks
from app.config import Settings
from app.generation.generator import select
from app.interfaces import Block, Chunk
from app.retrieval.pipeline import Retriever, settings_for
from app.storage.sqlite import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def put(store, name, parts, owner="ann"):
    text, chunks, at = "\n\n".join(parts), [], 0
    for n, part in enumerate(parts):
        chunks.append(Chunk(part, at, at + len(part), n))
        at += len(part) + 2
    document_id = store.add(owner, name, ".txt", f"{name}{text}".encode())
    store.publish(document_id, text, chunks, [], "1", None, None)
    return document_id


def put_blocks(store, blocks, **options):
    text, chunks = chunk_blocks(blocks, **options)
    document_id = store.add("ann", "d.txt", ".txt", text.encode())
    store.publish(document_id, text, chunks, [], "1", None, None)
    return document_id, text, chunks


class Backwards:
    signature = "fake"

    def rerank(self, query, texts):
        self.seen = texts
        return [float(i) for i in range(len(texts))]


def retriever(store, reranker=None, **settings):
    return Retriever(store, Settings(**settings), None, reranker)


@pytest.fixture
def three(store):
    """A long document full of the best matches, one with few weaker matches, and one nobody asked about."""
    long = put(store, "long.txt", [f"refund fee {i}" for i in range(60)])
    short = put(store, "short.txt", [f"The refund {'is described among many other words here ' * 5}{i}" for i in range(3)])
    other = put(store, "other.txt", [f"refund fee other {i}" for i in range(3)])
    return long, short, other


def test_intent_raises_top_k_and_never_lowers_it():
    assert [settings_for(i, 6) for i in ("fact", "how_to", "summary", "list", "comparison")] == [6, 6, 6, 12, 12]
    assert settings_for("list", 20) == 20


@pytest.mark.parametrize("fusion", ["rrf", "weighted"])
@pytest.mark.parametrize("reranker", [None, Backwards()])
def test_a_comparison_keeps_places_for_each_document(store, three, fusion, reranker):
    long, short, _ = three
    r = retriever(store, reranker, fusion=fusion)
    assert short not in {h.document_id for h in r.retrieve("ann", "refund fee", rerank=False).candidates}
    got = r.retrieve("ann", "refund fee", 6, cover=[long, short])
    found = [h.document_id for h in got.hits]
    assert len(found) == 6 and found.count(short) >= 2 and found.count(long) >= 2
    assert set(found[:2]) == {long, short}  # a token budget cuts the end of the list, not one of the documents
    assert len(got.candidates) == 30 and len({h.chunk_id for h in got.hits}) == 6


def test_one_search_per_index_for_a_comparison(store, three, monkeypatch):
    calls, search = [], store.search_keywords
    monkeypatch.setattr(store, "search_keywords", lambda *a: calls.append(a) or search(*a))
    retriever(store).retrieve("ann", "refund fee", cover=list(three))
    assert len(calls) == 1


def test_without_two_documents_nothing_changes(store, three):
    r = retriever(store)
    plain = r.retrieve("ann", "refund fee")
    for cover in ([], [three[1]], [three[1]] * 2):
        got = r.retrieve("ann", "refund fee", cover=cover)
        assert (got.hits, got.candidates) == (plain.hits, plain.candidates)


def test_more_documents_than_places_and_unknown_documents(store, three):
    r = retriever(store)
    assert len(r.retrieve("ann", "refund fee", 2, cover=list(three)).hits) == 2
    assert len(r.retrieve("ann", "refund fee", 6, cover=[three[0], "missing"]).hits) == 6


def test_a_passage_in_both_compared_documents_is_shown_for_both(store):
    a, b = (put(store, name, ["The fee is 40", f"Only in {name}"]) for name in ("a.txt", "b.txt"))
    r = retriever(store)
    assert len(r.retrieve("ann", "fee").hits) == 1
    assert {h.document_id for h in r.retrieve("ann", "fee", cover=[a, b]).hits} == {a, b}


def test_covering_another_users_document_finds_nothing_of_it(store, three):
    secret = put(store, "secret.txt", ["refund fee secret"], owner="bob")
    got = retriever(store).retrieve("ann", "refund fee", cover=[three[0], secret])
    assert secret not in {h.document_id for h in got.candidates}
    assert retriever(store).whole("ann", secret, 10_000).hits == []


@pytest.mark.parametrize("strategy", ["recursive", "fixed", "parent_child"])
def test_a_whole_document_is_read_once_and_in_order(store, strategy):
    blocks = [Block(" ".join(f"Sentence {p}-{i} is here." for i in range(120)), page=p) for p in (1, 2)] + [
        Block("h | v\n" + "\n".join(f"row{i} | {i}" for i in range(80)), kind="table", header="h | v"),
        Block("def f():\n" + "\n".join(f"    x{i} = {i}" for i in range(80)), kind="code")]
    document_id, text, chunks = put_blocks(store, blocks, size=128, overlap=32, strategy=strategy)
    got = retriever(store).whole("ann", document_id, 20_000)
    assert all(h.text == text[h.start:h.end] and not h.parent_text for h in got.hits)
    assert all(a.end <= b.start and not text[a.end:b.start].strip() for a, b in zip(got.hits, got.hits[1:]))
    assert "".join("".join(h.text for h in got.hits).split()) == "".join(text.split())
    assert sum(len(c.text) for c in chunks) > sum(len(h.text) for h in got.hits) or strategy == "parent_child"
    assert select(got.hits, 20_000) == got.hits


def test_a_document_over_the_budget_is_not_read(store):
    document_id, *_ = put_blocks(store, [Block("word " * 2000)])
    r = retriever(store)
    fits = next(b for b in range(2000, 4000) if r.whole("ann", document_id, b) is not None)
    got = r.whole("ann", document_id, fits)
    assert select(got.hits, fits) == got.hits and r.whole("ann", document_id, fits - 1) is None
    assert r.whole("ann", document_id, 0) is None and r.whole("ann", "missing", 9000).hits == []


@pytest.mark.parametrize("strategy", ["recursive", "parent_child"])
def test_a_long_document_is_read_in_evenly_spaced_passages(store, strategy):
    blocks = [Block(" ".join(f"Sentence {p}-{i} is here." for i in range(300)), page=p) for p in range(1, 9)]
    document_id, text, chunks = put_blocks(store, blocks, size=128, overlap=32, strategy=strategy)
    r = retriever(store)
    for budget in (600, 2000, 4000):
        assert r.whole("ann", document_id, budget) is None
        hits = r.spread("ann", document_id, budget).hits
        assert hits[0].start == 0 and hits[-1].end == len(text) and select(hits, budget) == hits
        assert all(h.text == text[h.start:h.end] for h in hits) and all(a.end <= b.start for a, b in zip(hits, hits[1:]))
        gaps = [b.start - a.start for a, b in zip(hits, hits[1:])]
        assert len(hits) > budget // 250 and max(gaps) < 2.5 * min(gaps) + 600
    assert sum(len(h.text) for h in r.spread("ann", document_id, 10**6).hits) > len(text) * 0.98


def test_spread_within_a_tiny_budget_and_for_unknown_documents(store):
    document_id, text, _ = put_blocks(store, [Block("नमस्ते word " * 3000)])
    r = retriever(store)
    hit, = r.spread("ann", document_id, 200).hits
    assert hit.text == text[hit.start:hit.end] and select([hit, hit], 200) == [hit]
    assert r.spread("ann", document_id, 0).hits == r.spread("ann", "missing", 900).hits == r.spread("bob", document_id, 900).hits == []
