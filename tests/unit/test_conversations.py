import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.interfaces import Chunk, Turn
from app.storage import conversations as module
from app.storage.cache import AnswerCache
from app.storage.conversations import Conversations, LimitError, TitleError
from app.storage.sqlite import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def talks(store):
    return Conversations(store)


def publish(store, document_id, text):
    return store.publish(document_id, text, [Chunk(text, 0, len(text), 0)], [], "1", None, None)


def put(store, owner="ann", text="The fee is 40"):
    document_id = store.add(owner, "a.txt", ".txt", f"{owner}{text}".encode())
    publish(store, document_id, text)
    return document_id


def reply(text="It is 40 [1].", *document_ids):
    return {"status": "answered", "answer": text, "warnings": [],
            "sources": [{"document_id": d, "text": "The fee is 40"} for d in document_ids]}


def backdate(store, conversation_id, days):
    with store._db() as db:
        db.execute("UPDATE conversations SET updated=? WHERE id=?", (time.time() - days * 86400, conversation_id))


def raw(store):
    with store._db() as db:
        return str([tuple(r) for r in db.execute("SELECT * FROM turns")])


def test_round_trip_survives_a_restart(store, talks):
    doc = put(store)
    c = talks.create("ann", "  The \n fee ")
    answer = reply("It is 40 [1].", doc)
    turn = talks.add_turn("ann", c, "and now?", "what is the fee now?", answer, [doc])
    again = Conversations(Store(store.path.parent))
    got = again.get("ann", c)
    assert got["title"] == "The fee"
    assert got["turns"][0] | {"created": 0} == {
        "id": turn, "question": "and now?", "standalone": "what is the fee now?", "response": answer, "removed": None,
        "document_ids": [doc], "created": 0}
    assert again.recent("ann", c, 3) == [Turn("and now?", "what is the fee now?", "It is 40 [1].", (doc,))]


def test_list_is_latest_activity_first(talks):
    a, b = talks.create("ann", "a"), talks.create("ann", "b")
    assert [x["id"] for x in talks.list("ann")] == [b, a]
    talks.add_turn("ann", a, "q", "q", reply(), [])
    assert [(x["id"], x["turns"]) for x in talks.list("ann")] == [(a, 1), (b, 0)]
    assert talks.rename("ann", b, "new") and [x["title"] for x in talks.list("ann")] == ["a", "new"]


def test_another_user_reaches_nothing(talks):
    c = talks.create("ann", "secret")
    talks.add_turn("ann", c, "q", "q", reply(), [])
    assert talks.list("bob") == [] and talks.get("bob", c) is None and talks.recent("bob", c, 5) == []
    assert not talks.rename("bob", c, "x") and not talks.delete("bob", c) and talks.delete_all("bob") == 0
    assert talks.add_turn("bob", c, "q", "q", reply(), []) is None and not talks.check_room("bob", c)
    got = talks.get("ann", c)
    assert got["title"] == "secret" and len(got["turns"]) == 1


def test_recent_is_the_last_turns_oldest_first(talks):
    c = talks.create("ann", "t")
    for n in range(5):
        talks.add_turn("ann", c, f"q{n}", "", reply(), [])
    assert [t.question for t in talks.recent("ann", c, 3)] == ["q2", "q3", "q4"]
    assert talks.recent("ann", c, 0) == talks.recent("ann", c, -1) == []


def test_delete_removes_every_row(store, talks):
    doc = put(store)
    ids = [talks.create("ann", "t") for _ in range(3)]
    for c in ids:
        talks.add_turn("ann", c, "q", "q", reply("a", doc), [doc])
    assert talks.delete("ann", ids[0]) and not talks.delete("ann", ids[0]) and talks.delete_all("ann") == 2
    with store._db() as db:
        assert [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in ("conversations", "turns", "turn_documents")] == [0, 0, 0]


# ---------- documents that change ----------
def test_deleting_a_document_blanks_the_answers_that_hold_its_text(store, talks):
    doc, other = put(store), put(store, text="Other")
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, "cited", "", reply("It is 40", doc, other), [doc, other])
    talks.add_turn("ann", c, "only read", "", reply("No idea", doc, other), [other])
    talks.add_turn("ann", c, "unrelated", "", reply("Fine", other), [other])
    assert store.delete("ann", doc)
    turns = talks.get("ann", c)["turns"]
    assert [(t["question"], t["removed"], t["response"] is None) for t in turns] == [
        ("cited", "deleted", True), ("only read", "deleted", True), ("unrelated", None, False)]
    assert [(t.answer, t.document_ids) for t in talks.recent("ann", c, 3)] == [("", (other,)), ("", (other,)),
                                                                              ("Fine", (other,))]
    assert "It is 40" not in raw(store) and "No idea" not in raw(store)


def test_replacing_blanks_when_the_new_text_is_live_and_a_reindex_never_does(store, talks):
    doc = put(store)
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, "q", "", reply("It is 40", doc), [doc])
    store.queue("ann", doc)
    publish(store, doc, "The fee is 40")
    store.queue("ann", doc, "b.txt", b"new")
    store.fail(doc, "broken")
    assert talks.get("ann", c)["turns"][0]["removed"] is None
    store.queue("ann", doc, "b.txt", b"new")
    assert talks.get("ann", c)["turns"][0]["response"]
    publish(store, doc, "The fee is 50")
    turn = talks.get("ann", c)["turns"][0]
    assert (turn["removed"], turn["response"], turn["document_ids"]) == ("replaced", None, [doc])


def test_blanking_rolls_back_with_the_document_change(store, talks):
    doc = put(store)
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, "q", "", reply("It is 40", doc), [doc])
    with store._db() as db:
        db.execute("CREATE TRIGGER stop BEFORE UPDATE ON turns BEGIN SELECT raise(ABORT, 'stop'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.delete("ann", doc)
    assert store.get("ann", doc) and talks.get("ann", c)["turns"][0]["response"]


def test_an_answer_saved_after_the_change_is_blank_too(store, talks):
    cache, gone, doc = AnswerCache(store, 1), put(store), put(store, text="Second")
    c, before = talks.create("ann", "t"), cache.version("ann")
    store.delete("ann", gone)
    talks.add_turn("ann", c, "q", "", reply("It is 40", gone), [gone])
    store.queue("ann", doc)
    publish(store, doc, "Second")
    talks.add_turn("ann", c, "reindexed", "", reply("ok", doc), [doc], before)
    store.queue("ann", doc, "b.txt", b"new")
    publish(store, doc, "Third")
    talks.add_turn("ann", c, "old", "", reply("Second", doc), [doc], before)
    talks.add_turn("ann", c, "new", "", reply("Third", doc), [doc], cache.version("ann"))
    assert [t["removed"] for t in talks.get("ann", c)["turns"]] == ["deleted", "replaced", "replaced", None]


def test_racing_answers_never_keep_deleted_text(store, talks):
    c = talks.create("ann", "t")
    for n in range(15):
        doc, gate = put(store, text=f"secret {n}"), Barrier(2)

        def save():
            gate.wait()
            return talks.add_turn("ann", c, "q", "", reply("secret", doc), [doc])

        def drop():
            gate.wait()
            return store.delete("ann", doc)
        with ThreadPoolExecutor(2) as pool:
            assert all(f.result() for f in [pool.submit(save), pool.submit(drop)])
    assert "secret" not in raw(store) and len(talks.get("ann", c)["turns"]) == 15


# ---------- limits ----------
@pytest.mark.parametrize("title", ["", " \n\0", "x" * 121, "\ud800"])
def test_bad_titles_are_refused(talks, title):
    c = talks.create("ann", "x" * 120)
    with pytest.raises(TitleError):
        talks.create("ann", title)
    with pytest.raises(TitleError):
        talks.rename("ann", c, title)
    assert [x["title"] for x in talks.list("ann")] == ["x" * 120]


def test_limits_hold_under_threads_and_lose_nothing(talks, monkeypatch):
    monkeypatch.setattr(module, "TURNS", 5)
    monkeypatch.setattr(module, "CONVERSATIONS", 3)

    def attempt(call):
        try:
            return call()
        except LimitError:
            return None
    with ThreadPoolExecutor(8) as pool:
        made = [c for c in pool.map(lambda _: attempt(lambda: talks.create("ann", "t")), range(12)) if c]
        saved = [t for t in pool.map(lambda n: attempt(lambda: talks.add_turn("ann", made[0], str(n), "", reply(), [])),
                                     range(12)) if t]
    assert sorted(x["id"] for x in talks.list("ann")) == sorted(made) and len(made) == 3
    assert sorted(t["id"] for t in talks.get("ann", made[0])["turns"]) == sorted(saved) and len(saved) == 5
    with pytest.raises(LimitError, match="Start a new one"):
        talks.check_room("ann", made[0])
    assert talks.check_room("ann", made[1]) and talks.create("bob", "t")
    talks.delete("ann", made[0])
    assert talks.create("ann", "t")


def test_expiry_counts_from_the_last_question(store, talks):
    old, active = talks.create("ann", "old"), talks.create("bob", "active")
    backdate(store, old, 91)
    backdate(store, active, 91)
    talks.add_turn("bob", active, "q", "", reply(), [])
    assert talks.expire(0) == 0 and talks.expire(90) == 1
    assert talks.list("ann") == [] and len(talks.list("bob")) == 1
    assert talks.add_turn("ann", old, "q", "", reply(), []) is None


def test_a_database_from_before_opens_and_gains_the_tables(store):
    doc = put(store)
    with store._db() as db:
        for table in ("turn_documents", "turns", "conversations", "library", "cached_answers"):
            db.execute(f"DROP TABLE {table}")
        db.execute("ALTER TABLE documents DROP COLUMN replaced_at")
    store = Store(store.path.parent)
    talks = Conversations(store)
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, "q", "", reply("It is 40", doc), [doc])
    assert store.search_keywords("ann", "fee", 5) and store.delete("ann", doc)
    assert talks.get("ann", c)["turns"][0]["removed"] == "deleted"
