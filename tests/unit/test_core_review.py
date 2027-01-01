"""One test or more per finding in docs/REVIEW.md, for chunking, storage, retrieval and generation."""
import sqlite3
import struct
import time

import pytest

from app.chunking.chunkers import chunk_blocks
from app.config import Settings
from app.generation.generator import build_prompt, check, generate, location, select
from app.interfaces import Block, Chunk, Completion, Hit
from app.retrieval.pipeline import Retriever, fuse_weighted
from app.storage.sqlite import Store


def source(text, page=None, filename="f.pdf", section="", **kw):
    return Hit(1, "d", filename, text, section, page, page, 0, len(text), section, **kw)


def warnings(answer, *texts, question=""):
    return check(answer, [t if isinstance(t, Hit) else source(t) for t in texts], *([question] if question else []))[2]


def put(store, owner, name, text, parent=None):
    """One chunk per paragraph; with a parent, the first paragraph is the chunk and the whole text its parent."""
    document_id = store.add(owner, name, ".txt", f"{owner}{name}{text}".encode())
    chunks, at = [], 0
    for n, part in enumerate(text.split("\n\n")):
        chunks.append(Chunk(part, at, at + len(part), n, **(parent or {})))
        at += len(part) + 2
    store.publish(document_id, text, chunks, [], "1", None, None)
    return document_id


def search(store, owner, query, **kw):
    return Retriever(store, Settings(), None, None).retrieve(owner, query, **kw).hits


# ---------- H2 ----------
@pytest.mark.parametrize("strategy", ["recursive", "parent_child"])
def test_h2_many_short_paragraphs_are_split_quickly(strategy):
    start = time.perf_counter()
    text, chunks = chunk_blocks([Block("ab\n\n" * 100_000 + "x")], strategy=strategy)
    assert time.perf_counter() - start < 4 and chunks[-1].end == len(text)


# ---------- H7 ----------
def parent_hits():
    blocks = [Block(f"Page {n} text about valves. The limit is {n}{n}0 bar.", n, "S") for n in range(1, 5)]
    text, chunks = chunk_blocks(blocks, 14, 0, "parent_child", 400)
    return [Hit(n, "d", "f.pdf", c.text, c.section, c.page_start, c.page_end, c.start, c.end, c.context,
                parent_start=c.parent_start, parent_end=c.parent_end, parent_text=text[c.parent_start:c.parent_end],
                parent_page_start=c.parent_page_start, parent_page_end=c.parent_page_end) for n, c in enumerate(chunks)]


def test_h7_source_names_the_pages_read_and_the_page_that_matched():
    hits = parent_hits()
    first, last = hits[0], hits[-1]
    assert location(first) == "f.pdf, pages 1-4 (match on page 1), S"
    assert 'from="f.pdf, pages 1-4, S"' in build_prompt("q", [first])
    shared = build_prompt("q", [first, last])
    assert 'number="1, 2" from="f.pdf, pages 1-4, S"' in shared and 'number="2" from="f.pdf, page 4, S"/>' in shared
    alone, = select([first], 30)
    assert location(alone) == "f.pdf, page 1, S" and alone.parent_start is None


def test_h7_figure_from_the_surrounding_text_is_pointed_out():
    first = parent_hits()[0]
    assert warnings("The limit is 110 bar [1].", first) == []
    note, = warnings("The limit is 440 bar [1].", first)
    assert "only in the text around the cited passage" in note and "440" in note
    wrong, = warnings("The limit is 555 bar [1].", first)
    assert wrong.startswith("Not found in the cited text")


def test_h7_parent_pages_are_stored_and_filled_in_for_older_databases(tmp_path):
    store = Store(tmp_path)
    text = "Alpha one.\n\nBeta two."
    chunks = [Chunk("Alpha one.", 0, 10, 0, page_start=1, page_end=1, parent_start=0, parent_end=21, parent_page_start=1, parent_page_end=3),
              Chunk("Beta two.", 12, 21, 1, page_start=3, page_end=3, parent_start=0, parent_end=21, parent_page_start=1, parent_page_end=3)]
    store.publish(store.add("ann", "a.txt", ".txt", b"x"), text, chunks, [], "1", None, None)

    def pages(s):
        hit, = search(s, "ann", "alpha")
        return hit.parent_page_start, hit.parent_page_end, hit.parent_text
    assert pages(store) == (1, 3, text)
    db = sqlite3.connect(tmp_path / "rag.db")
    key = db.execute("SELECT parent_hash FROM chunks").fetchone()
    for column in ("parent_page_start", "parent_page_end", "parent_hash"):
        db.execute(f"ALTER TABLE chunks DROP COLUMN {column}")
    db.commit()
    assert pages(Store(tmp_path)) == (1, 3, text)
    assert db.execute("SELECT parent_hash FROM chunks").fetchone() == key and key[0]


# ---------- M1 ----------
@pytest.mark.parametrize("answer,texts", [
    ("The limit is 8 bar [1].", ["The limit is 5 bar."]),
    ("The limit is 125 bar [1].", ["The limit is 12,5 bar."]),
    ("The limit is 12 bar [1].", [source("The limit is high.", page=12)]),
    ("It starts in 2031 [1].", [source("It starts soon.", filename="plan-2031.pdf")]),
    ("450. That is the fee [1].", ["The fee is 300."]),
    ("450.\n[1]", ["The fee is 300."]),
    ("Use the KP300 pump [1].", ["Use the KP110 pump."]),
    ("Use the KP-300 pump [1].", ["Use the KP110 pump."]),
    ("The fee is 300 [1]. The fine is 70 [2].", ["The fine is 70.", "The fee is 300."]),
    ("The fee is 1.5 million [1].", ["The fee is 1.5 thousand."]),
    ("Version 1.2.4 is needed [1].", ["Version 1.2.3 is needed, with 4 cores."]),
    ("It opens at 9:30 [1].", ["It opens at 9:00."]),
    ("सीमा 8 बार है [1]।", ["सीमा 5 बार है।"]),
])
def test_m1_wrong_figures_are_found(answer, texts):
    found = warnings(answer, *texts)
    assert len(found) == 1 and found[0].startswith("Not found in the cited text"), found


@pytest.mark.parametrize("answer,texts", [
    ("Revenue was 1250 [1].", ["Revenue was 1,250."]),
    ("Revenue was 1,250 [1].", ["Revenue was 1250."]),
    ("Revenue was 1,250 [1].", ["Revenue was 1.250 euros."]),
    ("Revenue was 1250 [1].", ["Revenue was 1 250 euros."]),
    ("Revenue was 1,250,000 [1].", ["Revenue was 1.25 million."]),
    ("Revenue was 1.2 million [1].", ["Revenue was 1,200,000."]),
    ("The limit is 12.5 bar [1].", ["The limit is 12,5 bar."]),
    ("The limit is 5 bar [1].", ["The limit is 5.0bar."]),
    ("The total is 1250.50 [1].", ["The total is 1.250,50."]),
    ("Keep 16 weeks and 3 copies [1].", ["Sixteen weeks. Keep three copies."]),
    ("You get 24 days [1].", ["Staff get twenty-four days."]),
    ("The fee is 250 [1].", ["The fee is two hundred and fifty."]),
    ("It ended on 05.01.2024 [1].", ["It ended on 5 January 2024."]),
    ("It ended on 5 January 2024 [1].", ["It ended on 2024-01-05."]),
    ("It opens at 9 am [1].", ["It opens at 9:00."]),
    ("Use the KP300 and KP-110 pumps [1].", ["Use KP-300 or KP 110."]),
    ("The KP 300 is allowed [1].", ["KP300 is allowed."]),
    ("CO2 must stay below 5% [1].", ["CO₂ must stay below 5 %."]),
    ("The room is 20 m2 [1].", ["The room is 20 m²."]),
    ("Use version 2.1 [1].", ["Use v2.1."]),
    ("1. Close the valve [1].\n2. Wait 30 seconds [1].\n3. Open it [1].", ["Close the valve, wait 30 seconds, open it."]),
    ("There are 3 steps [1]:\n- Close\n- Wait\n- Open", ["Close, wait, open."]),
    ("There are 3 steps:\n- Close [1]\n- Wait [1]\n- Open [1]", ["Close, wait, open."]),
    ("**Step 1:** close the valve [1].", ["Close the valve."]),
    ("According to source 1, the fee is 300 [1].", ["The fee is 300."]),
    ("On page 12 the fee is 300 [1].", [source("The fee is 300.", page=12)]),
    ("In plan-2031.pdf the fee is 300 [1].", [source("The fee is 300.", filename="plan-2031.pdf")]),
    ("In 2024 it was 10 [1].", [source("North | 10", section="Region | 2024")]),
    ("The fee is 300 and the fine is 70 [1][2].", ["The fee is 300.", "The fine is 70."]),
    ("The fee is 300 [1], the fine is 70 [2].", ["The fee is 300.", "The fine is 70."]),
    ("See No. 5 and e.g. Dr. Smith, approx. 20 days [1].", ["No. 5. Dr. Smith. 20 days."]),
    ("सीमा 5 बार है [1]।", ["सीमा ५ बार है।"]),
    ("費用は300円です[1]。", ["費用は300円です。"]),
])
def test_m1_correct_answers_give_no_warning(answer, texts):
    assert warnings(answer, *texts) == []


def test_m1_figure_from_the_question_is_not_flagged():
    assert warnings("No, 48 hours is too long [1].", "The maximum is a day.", question="Can I wait 48 hours?") == []


# ---------- M3 ----------
def test_m3_fixed_chunks_carry_their_own_section():
    blocks = [Block(f"{s} text number {n} is here for a while, with more words.", section=s)
              for s in ("Leave", "Pumps") for n in range(2)]
    _, chunks = chunk_blocks(blocks, 16, 0, "fixed")
    assert [c.section for c in chunks] == [c.text.split()[0] for c in chunks] == ["Leave"] * 2 + ["Pumps"] * 2
    assert all(c.search_text.startswith(c.section) for c in chunks)


# ---------- M4 ----------
def test_m4_other_users_files_do_not_change_keyword_scores(tmp_path):
    store = Store(tmp_path)
    put(store, "ann", "a.txt", "zenith report\n\nother words here")
    before = store.search_keywords("ann", "zenith", 5)
    bobs = [put(store, "bob", "b.txt", "nothing related at all"), put(store, "bob", "c.txt", "zenith zenith")]
    assert store.search_keywords("ann", "zenith", 5) == before
    assert len(store.search_keywords("bob", "zenith", 5)) == 1 and store.search_keywords("cat", "zenith", 5) == []
    for document_id in bobs:
        assert store.delete("bob", document_id)
    assert store.search_keywords("ann", "zenith", 5) == before and store.search_keywords("bob", "zenith", 5) == []


def test_m4_the_shared_index_is_split_once_and_then_removed(tmp_path):
    store = Store(tmp_path)
    for owner in ("ann", "bob"):
        put(store, owner, "a.txt", f"zenith of {owner}\n\nother")
    expected = [store.search_keywords(o, "zenith", 5) for o in ("ann", "bob")]
    db = sqlite3.connect(tmp_path / "rag.db")
    for name, in db.execute("SELECT name FROM keyword_tables").fetchall():
        db.execute(f"DROP TABLE {name}")
    db.executescript("DROP TABLE keyword_tables; CREATE VIRTUAL TABLE chunks_fts USING fts5(search_text);"
                     "INSERT INTO chunks_fts(rowid,search_text) SELECT id,text FROM chunks;")
    for _ in range(2):
        store = Store(tmp_path)
        assert [store.search_keywords(o, "zenith", 5) for o in ("ann", "bob")] == expected
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='chunks_fts'").fetchone()


def test_m4_a_failed_publish_leaves_every_index_as_it_was(tmp_path):
    store = Store(tmp_path)
    document_id = put(store, "ann", "a.txt", "zenith")
    with pytest.raises(struct.error):
        store.publish(document_id, "new", [Chunk("new", 0, 3, 0)], [], "1", "s", [["x"]])
    assert [h.text for h in search(store, "ann", "zenith")] == ["zenith"] and not search(store, "ann", "new")


# ---------- M5 ----------
def test_m5_copies_do_not_push_out_other_passages(tmp_path):
    store = Store(tmp_path)
    for n in range(35):
        put(store, "ann", f"{n}.txt", "zebra")
    put(store, "ann", "other.txt", "the zebra enclosure opens at noon and has many other words in it")
    assert len(search(store, "ann", "zebra")) == 2
    assert len(search(store, "ann", "zebra", top_k=30, dedupe=False)) == 30


def test_m5_looking_past_copies_has_a_limit():
    asked = []

    class Copies:
        def search_keywords(self, owner, query, k, *_):
            asked.append(k)
            return [(i, 1.0) for i in range(k)]

        def passage_keys(self, owner, ids):
            return dict.fromkeys(ids, "same")

        def hits(self, owner, ids):
            return [Hit(i, "d", "f", "x", "", None, None, 0, 1) for i in ids]
    r = Retriever(Copies(), Settings(), None, None)
    assert len(r.retrieve("ann", "zebra").hits) == 1
    assert asked[-1] == 4096 and len(asked) <= 4


# ---------- M6 ----------
def test_m6_same_passage_with_different_surroundings_is_kept(tmp_path):
    store = Store(tmp_path)
    for name, days in (("2023.txt", 10), ("2024.txt", 30), ("copy.txt", 30)):
        text = f"Refund policy.\n\nClaims close after {days} days."
        put(store, "ann", name, text, {"parent_start": 0, "parent_end": len(text)})
    hits = search(store, "ann", "refund")
    assert len(hits) == 2 and {"10 days" in h.parent_text for h in hits} == {True, False}


# ---------- L1 ----------
def test_l1_a_single_weak_match_does_not_tie_with_the_best():
    vector = [(1, 0.9), (2, 0.88), (3, 0.2)]
    scores = dict(fuse_weighted(vector, [(9, 0.001)], 0.5))
    assert scores[9] < scores[1]
    assert [i for i, _ in fuse_weighted(vector, [(9, 1.0)], 1)] == [1, 2, 3]
    assert [i for i, _ in fuse_weighted(vector, [(9, 1.0)], 0)] == [9]


# ---------- L3 ----------
@pytest.mark.parametrize("reply", ["NOT_IN_DOCUMENTS [1]", "NOT_IN_DOCUMENTS. [1, 2]", "**NOT_IN_DOCUMENTS**"])
def test_l3_not_found_with_a_citation_is_still_not_found(reply):
    class Model:
        signature = "fake"

        def complete(self, system, user):
            return Completion(reply)
    assert generate(Model(), "q", [source("x")]).status == "not_found"


# ---------- L4 ----------
@pytest.mark.parametrize("answer", [
    "Fee is 300 [1]. Smoking is allowed in the lab.",
    "Smoking is allowed in the lab. Fee is 300 [1].",
    "Fee is 300 [1].\n\nSmoking is allowed in the lab.",
    "- Fee is 300 [1]\n- Smoking is allowed in the lab",
])
def test_l4_sentences_without_a_source_are_named(answer):
    note, = warnings(answer, "Fee is 300.")
    assert note.startswith("No source is given for") and "Smoking is allowed in the lab" in note


@pytest.mark.parametrize("answer", [
    "The fee is 300. It is due in May each year. [1]",
    "The fee is 300.[1] It is due in May each year.[1]",
    "Yes. The fee is 300 [1].",
    "Here is what the policy says:\n- The fee is 300 [1]\n- It is due in May each year [1]",
    "The rules for everyone are [1]:\n- The fee is 300\n- It is due in May each year",
    "- The fee is 300\n- It is due in May each year\n\n[1]",
    "## Fees for the whole year\n\nThe fee is 300 [1].",
    "**Fees for the whole year**\n\nThe fee is 300 [1].",
    "| Item | Price |\n|---|---|\n| Annual fee | 300 [1] |",
    "The fee is 300 [1]. The documents do not say when it is due.",
    "The fee is 300 [1]. There is no information about discounts for students.",
    "The fee is 300 [1]. The due date is not stated in your documents.",
    "The sources disagree about the fee. One says 300 [1].",
    "The fee is 300 [1]. Would you like to know more about it?",
])
def test_l4_ordinary_answers_give_no_warning(answer):
    assert warnings(answer, "The fee is 300. It is due in May each year. One says so.") == []
