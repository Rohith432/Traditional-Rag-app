"""Failure cases from the brief that the other suites do not cover."""
import sqlite3

import pytest

from app.interfaces import Chunk
from app.storage.sqlite import Store


def chunk(text, n=0):
    return Chunk(text, 0, len(text), n)


def search(api, q, **kw):
    return api.call("POST", "/search", json={"question": q} | kw).json()["results"]


def test_large_file_is_indexed_completely(api):
    lines = [f"Record {n} belongs to customer C{n * 7919 % 1000003}." for n in range(20000)]
    doc = api.add("large.txt", "\n".join(lines))
    assert doc["status"] == "ready" and doc["chunk_count"] > 300
    assert f"C{19999 * 7919 % 1000003}" in search(api, f"C{19999 * 7919 % 1000003}", mode="keyword")[0]["text"]


def test_interrupted_publish_changes_nothing(tmp_path):
    store = Store(tmp_path)
    doc = store.add("u", "a.txt", ".txt", b"x")
    store.publish(doc, "old fact", [chunk("old fact")], [], "1", "sig", [[1.0, 0.0]])
    with pytest.raises(Exception):  # the second vector has the wrong size, after the first row was written
        store.publish(doc, "new", [chunk("new one"), chunk("new two", 1)], [], "1", "sig", [[1.0, 0.0], [1.0]])
    assert [h.text for h in store.hits("u", [i for i, _ in store.search_keywords("u", "old", 5)])] == ["old fact"]
    assert store.search_keywords("u", "new", 5) == [] and len(store.search_vectors("u", "sig", [1.0, 0.0], 5)) == 1


def test_busy_database_waits_then_works(tmp_path):
    import threading
    store = Store(tmp_path)
    lock = sqlite3.connect(tmp_path / "rag.db", check_same_thread=False)
    lock.execute("BEGIN IMMEDIATE")
    threading.Timer(0.5, lock.rollback).start()
    assert store.add("u", "a.txt", ".txt", b"x")


def test_missing_vectors_still_allow_keyword_search(api, tmp_path):
    import sqlite_vec
    api.add("a.txt", "Narwhals have one long tusk.")
    db = sqlite3.connect(tmp_path / "rag.db")
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    table = db.execute("SELECT name FROM vector_tables").fetchone()[0]
    db.execute(f"DELETE FROM {table}")
    db.commit()
    hits = search(api, "narwhals tusk")
    assert hits and "vector" not in hits[0]["scores"]


def test_missing_original_file_fails_clearly_and_keeps_the_index(api, tmp_path):
    doc = api.add("a.txt", "Otters hold hands.")
    for f in (tmp_path / "files").iterdir():
        f.unlink()
    assert api.call("GET", f"/documents/{doc['id']}/file").status_code == 404
    api.call("POST", f"/documents/{doc['id']}/reindex")
    assert api.wait(doc["id"])["status"] == "failed"
    assert search(api, "otters")


def test_many_pdfs_at_once_do_not_crash_the_server(api):
    """PDFium is not thread-safe: parsing in threads once killed the process."""
    from tests.unit.test_text import make_pdf
    ids = [api.upload(f"{n}.pdf", make_pdf([[f"File {n} page {p} line {i}" for i in range(30)] for p in range(8)]))["id"]
           for n in range(6)]
    assert [api.wait(i)["status"] for i in ids] == ["ready"] * 6
