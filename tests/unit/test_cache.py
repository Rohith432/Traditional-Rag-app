from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.interfaces import Chunk
from app.storage import cache as module
from app.storage.cache import AnswerCache, cacheable
from app.storage.sqlite import Store

ANSWER = {"status": "answered", "answer": "It is 40 [1].", "warnings": []}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def cache(store):
    return AnswerCache(store, 24)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1_000_000.0

        def time(self):
            return self.now
    clock = Clock()
    monkeypatch.setattr(module, "time", clock)
    return clock


def publish(store, document_id, text="The fee is 40"):
    return store.publish(document_id, text, [Chunk(text, 0, len(text), 0)], [], "1", None, None)


def rows(store):
    with store._db() as db:
        return db.execute("SELECT count(*) FROM cached_answers").fetchone()[0]


def test_key_normalises_only_what_is_safe():
    def key(question="Is the café fee 40?", owner="ann", **parts):
        return AnswerCache.key(owner, question, {"model": "m", "top_k": 6} | parts)
    assert key() == key("  Is the   cafe\u0301\nfee 40? ") == key(top_k=6)
    others = [key("is the café fee 40?"), key("Is the café fee 40"), key("Is the café fee 41?"), key("Is the cafe fee 40?"),
              key(owner="bob"), key(model="n"), key(top_k=7), key(standalone="x")]
    assert len({key(), *others}) == len(others) + 1
    with pytest.raises(TypeError):
        key(bad=object())


def test_hit_survives_a_restart_and_stays_with_its_owner(store, cache):
    assert cache.get("ann", "k") is None and cache.put("ann", "k", ANSWER, cache.version("ann"))
    assert AnswerCache(Store(store.path.parent), 24).get("ann", "k") == ANSWER
    assert cache.get("bob", "k") is None


def test_every_library_change_misses_and_removes_the_rows(store, cache):
    document_id = store.add("ann", "a.txt", ".txt", b"one")

    def replace():
        store.queue("ann", document_id, "a.txt", b"two")
        publish(store, document_id, "two")

    def reindex():
        store.queue("ann", document_id)
        publish(store, document_id, "two")
    for change in (lambda: publish(store, document_id), reindex, replace, lambda: store.delete("ann", document_id)):
        before = cache.version("ann")
        cache.put("ann", "k", ANSWER, before)
        cache.put("bob", "k", ANSWER, cache.version("bob"))
        assert cache.get("ann", "k")
        change()
        assert cache.get("ann", "k") is None and cache.version("ann") > before and rows(store) == 1
        assert not cache.put("ann", "k", ANSWER, before) and cache.get("ann", "k") is None
        assert cache.get("bob", "k") == ANSWER


def test_a_change_that_rolls_back_keeps_the_version(store, cache):
    document_id = store.add("ann", "a.txt", ".txt", b"one")
    cache.put("ann", "k", ANSWER, cache.version("ann"))
    with pytest.raises(Exception):
        store.publish(document_id, "x", [Chunk("x", 0, 1, 0)], [], "1", "s", [["bad"]])
    assert cache.get("ann", "k") == ANSWER


def test_racing_puts_never_leave_a_stale_answer(store, cache):
    for n in range(15):
        document_id, gate = store.add("ann", "a.txt", ".txt", b"%d" % n), Barrier(3)
        publish(store, document_id)
        before = cache.version("ann")

        def save():
            gate.wait()
            cache.put("ann", "k", ANSWER, before)

        def drop():
            gate.wait()
            store.delete("ann", document_id)
            return cache.get("ann", "k")
        with ThreadPoolExecutor(3) as pool:
            pool.submit(save), pool.submit(save)
            assert pool.submit(drop).result() is None
        assert cache.get("ann", "k") is None and rows(store) == 0


def test_entries_expire(store, cache, clock):
    cache.put("ann", "k", ANSWER, 0)
    clock.now += 24 * 3600 - 1
    assert cache.get("ann", "k")
    clock.now += 1
    assert cache.get("ann", "k") is None
    cache.put("bob", "k", ANSWER, 0)
    assert rows(store) == 1


def test_oldest_entries_leave_first_per_owner(cache, monkeypatch):
    monkeypatch.setattr(module, "ANSWERS", 3)
    cache.put("bob", "0", ANSWER, 0)
    for k in "0120345":  # 0 is stored again, so it is newer than 1 and 2
        cache.put("ann", k, ANSWER, 0)
    assert [k for k in "012345" if cache.get("ann", k)] == ["3", "4", "5"] and cache.get("bob", "0")


def test_clear_also_refuses_an_answer_in_progress(cache):
    before = cache.version("ann")
    for owner in ("ann", "bob"):
        cache.put(owner, "k", ANSWER, 0)
        cache.put_vector(owner, "m", "q", [1.0])
    cache.clear("ann")
    assert not cache.put("ann", "k", ANSWER, before)
    assert cache.get("ann", "k") is None and cache.vector("ann", "m", "q") is None
    assert cache.get("bob", "k") and cache.vector("bob", "m", "q") == [1.0]


def test_vectors_are_exact_private_and_limited(cache, monkeypatch):
    monkeypatch.setattr(module, "VECTORS", 2)
    given = [0.1, 1 / 3]
    cache.put_vector("ann", "m", "a", given)
    cache.vector("ann", "m", "a").append(9)
    given.append(9)
    assert cache.vector("ann", "m", "a") == [0.1, 1 / 3]
    assert cache.vector("bob", "m", "a") is cache.vector("ann", "n", "a") is cache.vector("ann", "m", "A") is None
    cache.put_vector("ann", "m", "b", [1.0])
    cache.vector("ann", "m", "a")
    cache.put_vector("ann", "m", "c", [1.0])
    assert [t for t in "abc" if cache.vector("ann", "m", t)] == ["a", "c"]


def test_vectors_under_threads(cache):
    def work(n):
        for i in range(400):
            text = str((n * 7 + i) % 300)
            cache.put_vector("ann", "m", text, [float(text)])
            assert cache.vector("ann", "m", text) in ([float(text)], None)
            if i % 100 == 0:
                cache.clear("ann")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, range(8)))
    assert len(cache.vectors["ann"]) <= module.VECTORS


@pytest.mark.parametrize("change,expected", [
    ({}, True), ({"warnings": ["x"]}, False), ({"warnings": None}, False), ({"status": "uncited"}, False),
    ({"status": "not_found"}, False), ({"status": None}, False)])
def test_only_clean_answers_are_cacheable(change, expected):
    assert cacheable(ANSWER | change) is expected
    assert not cacheable({"status": "answered"})
