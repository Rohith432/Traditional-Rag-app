"""Exact repeats of a question, per user. A near match is never used: it can return a wrong answer."""
from __future__ import annotations

import json
import time
import unicodedata
from array import array
from collections import OrderedDict, defaultdict
from threading import Lock

from app.storage.sqlite import Store, sha

ANSWERS, VECTORS = 200, 256  # kept per user


def cacheable(response: dict) -> bool:
    """Only answers with nothing to warn about. A response without a list of warnings is not trusted."""
    return response.get("status") == "answered" and response.get("warnings") == []


class AnswerCache:
    """Read version() before the search and give it to put(), so an answer from an older library is never kept."""

    def __init__(self, store: Store, hours: float):
        self.store, self.seconds = store, hours * 3600
        self.vectors: dict[str, OrderedDict[str, array]] = defaultdict(OrderedDict)
        self.lock = Lock()
        store.on_removal.append(self._forget_vectors)  # a completed question can repeat text of a removed document

    @staticmethod
    def key(owner: str, question: str, parts: dict) -> str:
        """parts is everything else that can change the answer, as plain JSON values."""
        question = " ".join(unicodedata.normalize("NFC", question).split())
        return sha(json.dumps([owner, question, parts], sort_keys=True))

    def version(self, owner: str) -> int:
        with self.store._db() as db:
            return self.store.library_version(db, owner)

    def get(self, owner: str, key: str) -> dict | None:
        now = time.time()
        with self.store._db() as db:
            row = db.execute("SELECT response FROM cached_answers WHERE owner=? AND key=? AND created>? AND created<=?"
                             " AND version=(SELECT coalesce(max(version),0) FROM library WHERE owner=?)",
                             (owner, key, now - self.seconds, now, owner)).fetchone()
        try:
            return json.loads(row["response"]) if row else None
        except ValueError:
            return None

    def put(self, owner: str, key: str, response: dict, version: int) -> bool:
        """False if the library changed since version was read. Call only when cacheable(response)."""
        now = time.time()
        with self.store._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM cached_answers WHERE created<=?", (now - self.seconds,))
            if version != self.store.library_version(db, owner):
                return False
            db.execute("INSERT OR REPLACE INTO cached_answers(owner,key,version,created,response) VALUES(?,?,?,?,?)",
                       (owner, key, version, now, json.dumps(response)))
            db.execute("DELETE FROM cached_answers WHERE owner=? AND n NOT IN"
                       " (SELECT n FROM cached_answers WHERE owner=? ORDER BY n DESC LIMIT ?)", (owner, owner, ANSWERS))
        return True

    def forget(self, owner: str, key: str):
        with self.store._db() as db:
            db.execute("DELETE FROM cached_answers WHERE owner=? AND key=?", (owner, key))

    def clear(self, owner: str):
        """Also raises the library version, so an answer being written now is not kept afterwards."""
        with self.store._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.store.raise_library_version(db, owner)
        self._forget_vectors(owner)

    def _forget_vectors(self, owner: str):
        with self.lock:
            self.vectors.pop(owner, None)

    # Per user, so a fast reply never shows that someone else asked the same thing. Questions are kept only as hashes.
    def vector(self, owner: str, signature: str, text: str) -> list[float] | None:
        key = sha(json.dumps([signature, text]))
        with self.lock:
            mine = self.vectors.get(owner, {})
            if (found := mine.get(key)) is None:
                return None
            mine.move_to_end(key)
            return found.tolist()

    def put_vector(self, owner: str, signature: str, text: str, vector: list[float]):
        key = sha(json.dumps([signature, text]))
        with self.lock:
            mine = self.vectors[owner]
            mine[key] = array("d", vector)
            mine.move_to_end(key)
            if len(mine) > VECTORS:
                mine.popitem(last=False)
