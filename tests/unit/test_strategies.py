import random
import sqlite3
from pathlib import Path

import pytest

from app.chunking.chunkers import chunk_blocks, count_tokens
from app.config import Settings
from app.generation.generator import build_prompt, check, select
from app.interfaces import Block, Chunk, Hit
from app.retrieval.pipeline import Retriever, fuse_weighted
from app.storage.sqlite import Store

# The tables as the first release created them.
OLD_SCHEMA = """
CREATE TABLE documents(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, filename TEXT NOT NULL, file_type TEXT NOT NULL,
  size INTEGER NOT NULL, file_hash TEXT NOT NULL, pending_hash TEXT, pending_name TEXT, text TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL, error TEXT, warnings TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
  parser_version TEXT, embedding TEXT, chunk_count INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(owner, file_hash));
CREATE TABLE chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  owner TEXT NOT NULL, idx INTEGER NOT NULL, text TEXT NOT NULL, context TEXT NOT NULL, section TEXT NOT NULL,
  page_start INTEGER, page_end INTEGER, start INTEGER NOT NULL, "end" INTEGER NOT NULL, kind TEXT NOT NULL,
  content_hash TEXT NOT NULL);
CREATE INDEX chunks_document ON chunks(document_id);
CREATE VIRTUAL TABLE chunks_fts USING fts5(search_text, tokenize='porter unicode61');
CREATE TABLE vector_tables(signature TEXT PRIMARY KEY, name TEXT NOT NULL, dimensions INTEGER NOT NULL);
CREATE TABLE audit(at REAL NOT NULL, owner TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT);
INSERT INTO documents(id,owner,filename,file_type,size,file_hash,text,status,chunk_count,created,updated)
  VALUES('d1','alice','old.txt','.txt',12,'h','Walrus tusks','ready',1,1,1);
INSERT INTO chunks VALUES(1,'d1','alice',0,'Walrus tusks','','',NULL,NULL,0,12,'text','c');
INSERT INTO chunks_fts(rowid,search_text) VALUES(1,'Walrus tusks');
"""


def by_topic(texts):
    return [[1.0, 0.0] if "cat" in t else [0.0, 1.0] for t in texts]


def sentences(word, n):
    return " ".join(f"The {word} number {i} is here." for i in range(n))


def random_blocks():
    rng = random.Random(2)
    words = lambda n: " ".join(rng.choice(["cat", "beta", "gamma.", "delta", "x" * 30]) for _ in range(n))
    return [Block("\n\n".join(words(rng.randint(1, 200)) for _ in range(4)), page=n + 1, section=f"S{n // 2}")
            for n in range(6)] + [
        Block("h | v\n" + "\n".join(f"row{i} | {i}" for i in range(200)), kind="table", header="h | v"),
        Block("\n".join(f"x{i} = {i}" for i in range(200)), kind="code"), Block("z" * 3000),
        Block("हिन्दी वाक्य। 😀 " * 200)]


@pytest.mark.parametrize("strategy", ["semantic", "parent_child"])
@pytest.mark.parametrize("size,overlap", [(64, 0), (64, 16), (256, 64)])
def test_chunks_are_exact_slices_that_lose_nothing(strategy, size, overlap):
    blocks = random_blocks()
    text, chunks = chunk_blocks(blocks, size, overlap, strategy, 4 * size, embed=by_topic)
    covered = set()
    for c in chunks:
        assert c.text == text[c.start:c.end] and c.text.strip() and count_tokens(c.text) <= size * 1.1 + 2
        covered.update(range(c.start, c.end))
    assert all(i in covered for i, ch in enumerate(text) if not ch.isspace())
    fixed = chunk_blocks(blocks, size, overlap)[1]
    table = lambda found: [(c.text, c.context) for c in found if c.kind == "table"]
    assert table(chunks) == table(fixed)


def test_semantic_cuts_where_the_topic_changes():
    block = Block(sentences("cat", 25) + " " + sentences("bond", 25))
    _, chunks = chunk_blocks([block], 512, 64, "semantic", embed=by_topic)
    assert len(chunks) == 2 and "bond" not in chunks[0].text and "cat" not in chunks[1].text


def test_semantic_keeps_the_cap_and_a_minimum():
    alternating = " ".join(sentences(w, 1) for w in ["cat", "bond"] * 10)
    block = Block(alternating + " " + sentences("cat", 80))
    _, chunks = chunk_blocks([block], 128, 16, "semantic", percentile=50, embed=by_topic)
    assert len(chunks) > 3 and all(30 <= count_tokens(c.text) <= 130 for c in chunks)


def test_semantic_does_not_cut_uniform_text_or_embed_what_it_cannot_cut():
    assert len(chunk_blocks([Block(sentences("cat", 30))], 512, 64, "semantic", embed=by_topic)[1]) == 1
    asked = []
    chunk_blocks([Block("One. Two.")], 512, 64, "semantic", embed=lambda t: asked.append(t))
    assert asked == []
    with pytest.raises(ValueError):
        chunk_blocks([Block("One. Two.")], strategy="semantic")


def test_children_sit_inside_parents_of_one_section():
    blocks = [Block(sentences("cat", 100), 1, "A"), Block(sentences("bond", 100), 2, "B"),
              Block("h\n1", kind="table", section="B")]
    text, chunks = chunk_blocks(blocks, 64, 16, "parent_child", 256)
    prose = [c for c in chunks if c.kind == "text"]
    for c in prose:
        parent = text[c.parent_start:c.parent_end]
        assert c.parent_start <= c.start < c.end <= c.parent_end
        assert count_tokens(parent) <= 260 and ("cat" in parent) != ("bond" in parent)
    assert len({c.parent_start for c in prose}) < len(prose) / 2
    assert chunks[-1].parent_start is None


PARENT = "Opening 2019. Rate is 55. Middle 77. Fee is 88."


def child(text, n, parent=PARENT, **kw):
    start = parent.index(text)
    return Hit(n, "d", "f.txt", text, "S", n, n, start, start + len(text), "S",
               parent_start=0, parent_end=len(parent), parent_text=parent, **kw)


def test_shared_parent_is_in_the_prompt_once_with_each_passage_numbered():
    other = Hit(9, "e", "g.txt", "Other text", "", None, None, 0, 10)
    prompt = build_prompt("q", [child("Fee is 88.", 1), other, child("Rate is 55.", 2)])
    assert prompt.count("Opening 2019.") == prompt.count("Middle 77.") == 1 and prompt.count("Other text") == 1
    tag = prompt[1:].split(" ")[0]
    assert f'<{tag}-passage number="1" from="f.txt, page 1, S"/>Fee is 88.' in prompt
    assert f'<{tag}-passage number="3" from="f.txt, page 2, S"/>Rate is 55.' in prompt
    assert "-passage" not in build_prompt("q", [child("Fee is 88.", 1)])


def test_shared_parent_uses_the_budget_once():
    parent = "start. " + "word " * 800 + "finish."
    first, second = child("start.", 1, parent), child("finish.", 2, parent)
    assert select([first, second], count_tokens(parent) + 100) == [first, second]


def test_parent_over_budget_gives_way_to_the_passage():
    parent = "start. " + "word " * 800
    kept = select([child("start.", 1, parent)], 100)
    assert [h.parent_text for h in kept] == [""] and "word" not in build_prompt("q", kept)


def test_numbers_are_checked_against_what_the_model_saw():
    hits = [child("Rate is 55.", 1)]
    note, = check("It was 77 [1].", hits)[2]
    assert "around the cited passage" in note and "77" in note
    hits[0].parent_text = ""
    assert "77" in check("It was 77 [1].", hits)[2][0]
    table = Hit(1, "d", "f.csv", "North | 10", "", None, None, 0, 10, "Region | 2024")
    assert check("In 2024 it was 10 [1].", [table])[2] == []


def test_weighted_fusion():
    vector, keyword = [(1, 0.9), (2, 0.5), (3, 0.1)], [(3, 8.0), (1, 2.0)]
    assert dict(fuse_weighted(vector, keyword, 0.75)) == pytest.approx({1: 0.75, 2: 0.375, 3: 0.25})
    assert [i for i, _ in fuse_weighted(vector, keyword, 0.1)] == [3, 1, 2]


def test_weighted_fusion_edge_cases():
    assert fuse_weighted([], [], 0.5) == []
    assert fuse_weighted([], [(1, 3.0), (2, 1.0)], 1.0) == [(1, 1.0), (2, 0.0)]
    assert fuse_weighted([(1, 0.2)], [], 0.0) == [(1, 0.5)]
    assert fuse_weighted([(1, 0.3), (2, 0.3)], [(2, 5.0)], 0.5) == [(2, 0.5), (1, 0.25)]


def stored(folder: Path, *texts) -> Store:
    store = Store(folder)
    for n, text in enumerate(texts):
        store.publish(store.add("alice", f"{n}.txt", ".txt", b"%d" % n), text,
                      [Chunk(text, 0, len(text), 0)], [], "1", None, None)
    return store


def test_dedupe_can_be_switched_off(tmp_path):
    r = Retriever(stored(tmp_path, "zebra fact", "zebra fact"), Settings(), None, None)
    assert len(r.retrieve("alice", "zebra").hits) == 1
    assert len(r.retrieve("alice", "zebra", dedupe=False).hits) == 2


def test_parent_text_matches_python_offsets(tmp_path):
    store, text = Store(tmp_path), "😀 हिन्दी intro. Match me. After."
    at = text.index("Match")
    store.publish(store.add("alice", "a.txt", ".txt", b"x"), text,
                  [Chunk("Match me.", at, at + 9, 0, parent_start=2, parent_end=at + 16)], [], "1", None, None)
    hit, = Retriever(store, Settings(), None, None).retrieve("alice", "match").hits
    assert hit.parent_text == text[2:at + 16] and (hit.parent_start, hit.parent_end) == (2, at + 16)


def test_database_from_the_first_release_still_opens(tmp_path):
    db = sqlite3.connect(tmp_path / "rag.db")
    db.executescript(OLD_SCHEMA)
    db.close()
    for _ in range(2):  # the second start finds the columns already there
        store = Store(tmp_path)
        hit, = store.hits("alice", [i for i, _ in store.search_keywords("alice", "walrus", 5)])
        assert (hit.text, hit.parent_start, hit.parent_text) == ("Walrus tusks", None, "")
    store.file_path("d1", "h").write_bytes(b"x")
    store.publish("d1", "Walrus tusks", [Chunk("Walrus", 0, 6, 0, parent_start=0, parent_end=12)], [], "1", None, None)
    hit, = store.hits("alice", [i for i, _ in store.search_keywords("alice", "walrus", 5)])
    assert hit.parent_text == "Walrus tusks"
