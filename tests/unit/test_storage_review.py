"""One test or more per storage finding in the second review in docs/REVIEW.md."""
import sqlite3
import time

import pytest

from app.interfaces import Chunk
from app.storage import conversations as module
from app.storage import sqlite as storage
from app.storage.cache import AnswerCache
from app.storage.conversations import Conversations, LimitError
from app.storage.sqlite import Store, sha

TYPED, COMPLETED = "Is parking free there?", "Is parking free at Kestrel Dynamics?"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def talks(store):
    return Conversations(store)


def publish(store, document_id, text):
    return store.publish(document_id, text, [Chunk(text, 0, len(text), 0)], [], "1", None, None)


def put(store, text, owner="ann"):
    document_id = store.add(owner, "a.txt", ".txt", text.encode())
    publish(store, document_id, text)
    return document_id


def replace(store, document_id, text):
    store.queue("ann", document_id, "b.txt", text.encode())
    publish(store, document_id, text)


def reply(text, *document_ids):
    return {"status": "answered", "answer": text, "sources": [{"document_id": d} for d in document_ids]}


def raw(store):
    return b"".join(f.read_bytes() for f in store.path.parent.glob("rag.db*")).lower()


def backdate(store, conversation_id, days):
    with store._db() as db:
        db.execute("UPDATE conversations SET updated=? WHERE id=?", (time.time() - days * 86400, conversation_id))


# ---------- R4 ----------
@pytest.mark.parametrize("change,removed", [(lambda s, d: s.delete("ann", d), "deleted"),
                                            (lambda s, d: replace(s, d, "New"), "replaced")])
def test_r4_later_turns_lose_the_text_too(store, talks, change, removed):
    secret, public = put(store, "Kestrel Dynamics"), put(store, "Parking is free")
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, "Who is the client?", "", reply("Kestrel Dynamics", secret), [secret])
    related = talks.linked("ann", c, 3)
    talks.add_turn("ann", c, TYPED, COMPLETED, reply("Free at Kestrel Dynamics", public), [public], related=related)
    talks.add_turn("ann", c, "And now?", "And now at Kestrel Dynamics?", reply("Yes", public), [public],
                   related=talks.linked("ann", c, 1))
    assert related == [secret] and set(talks.linked("ann", c, 1)) == {secret, public}
    assert talks.get("ann", c)["turns"][1]["document_ids"] == [public]
    assert talks.linked("bob", c, 3) == talks.linked("ann", c, 0) == []
    change(store, secret)
    turns = talks.get("ann", c)["turns"]
    assert [(t["standalone"], t["response"], t["removed"]) for t in turns] == [
        (q, None, removed) for q in ("Who is the client?", TYPED, "And now?")]
    assert talks.linked("ann", c, 3) == [] and b"kestrel" not in raw(store)


def test_r4_a_turn_written_during_the_delete_keeps_only_the_typed_question(store, talks):
    cache, secret, public = AnswerCache(store, 1), put(store, "Kestrel Dynamics"), put(store, "Parking is free")
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, "Who?", "", reply("Kestrel Dynamics", secret), [secret])
    before = cache.version("ann")
    assert talks.recent("ann", c, 3)[0].answer == "Kestrel Dynamics"
    store.delete("ann", secret)
    for related in (talks.linked("ann", c, 3), [secret]):  # read after the delete, and before it
        talks.add_turn("ann", c, TYPED, COMPLETED, reply("Kestrel", public), [public], before, related)
    talks.add_turn("ann", c, "Later?", "Later on?", reply("Yes", public), [public], cache.version("ann"))
    assert [(t["standalone"], t["removed"]) for t in talks.get("ann", c)["turns"]][1:] == [
        (TYPED, "deleted"), (TYPED, "deleted"), ("Later on?", None)]


def test_r4_query_vectors_are_forgotten(store):
    cache, first, second = AnswerCache(store, 1), put(store, "one"), put(store, "two")

    def after(change):
        for owner in ("ann", "bob"):
            cache.put_vector(owner, "m", COMPLETED, [1.0])
        change()
        assert cache.vector("bob", "m", COMPLETED) == [1.0]
        return cache.vector("ann", "m", COMPLETED)
    assert after(lambda: store.delete("bob", first))
    assert after(lambda: store.delete("ann", first)) is None
    assert after(lambda: replace(store, second, "three")) is None
    assert "Kestrel" not in str(cache.vectors)


def test_r4_turns_blanked_by_an_older_version_lose_the_completed_question(store, talks):
    c = talks.create("ann", "t")
    talks.add_turn("ann", c, TYPED, COMPLETED, reply("x"), [])
    with store._db() as db:
        db.execute("UPDATE turns SET response=NULL, removed='deleted'")
        db.execute("ALTER TABLE turns DROP COLUMN removed_at")
    assert Conversations(Store(store.path.parent)).get("ann", c)["turns"][0]["standalone"] == TYPED


# ---------- R7 ----------
def test_r7_one_answer_can_be_forgotten(store):
    cache = AnswerCache(store, 1)
    for owner, key in (("ann", "a"), ("ann", "b"), ("bob", "a")):
        cache.put(owner, key, {"answer": key}, 0)
    cache.forget("ann", "a")
    assert [cache.get("ann", "a"), cache.get("ann", "b"), cache.get("bob", "a")] == [None, {"answer": "b"}, {"answer": "a"}]
    assert cache.put("ann", "a", {"answer": "new"}, 0)


# ---------- R18 ----------
@pytest.mark.parametrize("stored", ["{broken", "", "[]", "3"])
def test_r18_one_unreadable_response_does_not_hide_the_rest(store, talks, stored):
    c = talks.create("ann", "t")
    for q in ("first", "second"):
        talks.add_turn("ann", c, q, "", reply(q), [])
    cache = AnswerCache(store, 1)
    cache.put("ann", "k", {"answer": "x"}, 0)
    with store._db() as db:
        db.execute("UPDATE turns SET response=? WHERE question='first'", (stored,))
        db.execute("UPDATE cached_answers SET response='{broken'")
    first, second = talks.get("ann", c)["turns"]
    assert (first["question"], first["response"], first["removed"]) == ("first", None, "unreadable")
    assert second["response"]["answer"] == "second" and second["removed"] is None
    assert [t.answer for t in talks.recent("ann", c, 2)] == ["", "second"]
    assert cache.get("ann", "k") is None


# ---------- R21 ----------
@pytest.mark.parametrize("supported", [True, False])
@pytest.mark.parametrize("share", [0, 10**6])  # word by word, or by rebuilding
def test_r21_no_word_stays_in_the_file(store, monkeypatch, supported, share):
    if supported and not storage.FORGETS_WORDS:
        pytest.skip("SQLite is too old")
    monkeypatch.setattr(storage, "FORGETS_WORDS", supported)
    monkeypatch.setattr(storage, "REBUILD_SHARE", share)
    keep = put(store, "Pumps need oil")
    gone, changed = put(store, "Zanzibarium opens"), put(store, "Quokkaland closes")
    reader = sqlite3.connect(store.path)  # keeps the log file from being removed
    reader.execute("SELECT count(*) FROM documents").fetchall()
    store.delete("ann", gone)
    replace(store, changed, "Pumps and valves")
    assert store.path.with_name("rag.db-wal").exists()
    assert b"zanzibarium" not in raw(store) and b"quokkaland" not in raw(store)
    reader.close()
    assert len(store.search_keywords("ann", "pumps", 5)) == 2 and not store.search_keywords("ann", "zanzibarium", 5)
    with store._db() as db:
        name = "fts_" + sha("ann")[:16]
        db.execute(f"INSERT INTO {name}({name},rank) VALUES('integrity-check',1)")
    assert store.delete("ann", keep)


def test_r21_an_existing_index_is_cleaned_when_opened(store):
    if not storage.FORGETS_WORDS:
        pytest.skip("SQLite is too old")
    put(store, "Pumps need oil")
    gone, name = put(store, "Zanzibarium opens"), "fts_" + sha("ann")[:16]
    with store._db() as db:
        db.execute(f"DELETE FROM {name}_config WHERE k='secure-delete'")
    with store._db() as db:
        db.execute(f"DELETE FROM {name} WHERE rowid=(SELECT id FROM chunks WHERE document_id=?)", (gone,))
        db.execute("DELETE FROM documents WHERE id=?", (gone,))
    assert b"zanzibarium" in raw(store)
    store = Store(store.path.parent)
    assert b"zanzibarium" not in raw(store) and store.search_keywords("ann", "pumps", 5)


# ---------- R24 ----------
def test_r24_an_expired_conversation_is_gone_before_the_clean_up(store, monkeypatch):
    monkeypatch.setattr(module, "CONVERSATIONS", 2)
    talks = Conversations(store, 90)
    old, fresh = talks.create("ann", "old"), talks.create("ann", "fresh")
    talks.add_turn("ann", old, "q", "q", reply("x"), [put(store, "x")])
    backdate(store, old, 91)
    backdate(store, fresh, 89)
    assert [c["id"] for c in talks.list("ann")] == [fresh] and talks.get("ann", old) is None
    assert talks.recent("ann", old, 3) == talks.linked("ann", old, 3) == []
    assert not talks.check_room("ann", old) and not talks.rename("ann", old, "new")
    assert talks.add_turn("ann", old, "q", "q", reply("x"), []) is None
    assert talks.create("ann", "takes the free place")
    with pytest.raises(LimitError):
        talks.create("ann", "full")
    assert Conversations(store).get("ann", old) and talks.expire(90) == 1
