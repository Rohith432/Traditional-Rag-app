"""Saved conversations: each user's questions with the answers the API returned."""
from __future__ import annotations

import json
import time
import uuid

from app.interfaces import Turn
from app.storage.sqlite import Store

TITLE, TURNS, CONVERSATIONS = 120, 200, 500


class ConversationError(Exception):
    """Nothing was saved. The message is safe to show."""


class TitleError(ConversationError):
    """The title is empty, too long or not valid text."""


class LimitError(ConversationError):
    """The conversation, or the user's list of them, is full."""


def _title(raw: str) -> str:
    title = " ".join(raw.replace("\0", "").split())
    try:
        title.encode()
    except UnicodeEncodeError:
        raise TitleError("The title contains invalid characters") from None
    if not 1 <= len(title) <= TITLE:
        raise TitleError(f"A title must have 1 to {TITLE} characters")
    return title


def _documents(value) -> set[str]:
    """Every document the response holds text from: sources that were read but not cited count too."""
    if isinstance(value, dict):
        own = value.get("document_id")
        return ({own} if isinstance(own, str) else set()).union(*map(_documents, value.values()))
    return set().union(*map(_documents, value)) if isinstance(value, (list, tuple)) else set()


class Conversations:
    def __init__(self, store: Store):
        self.store = store

    def create(self, owner: str, title: str) -> str:
        title, conversation_id, now = _title(title), uuid.uuid4().hex, time.time()
        with self.store._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM conversations WHERE owner=?", (owner,)).fetchone()[0] >= CONVERSATIONS:
                raise LimitError(f"You have {CONVERSATIONS} saved conversations, which is the limit. Delete one first.")
            db.execute("INSERT INTO conversations(id,owner,title,created,updated) VALUES(?,?,?,?,?)",
                       (conversation_id, owner, title, now, now))
        return conversation_id

    def list(self, owner: str) -> list[dict]:
        """Latest activity first."""
        with self.store._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,title,created,updated,(SELECT count(*) FROM turns t WHERE t.conversation_id=c.id) turns"
                " FROM conversations c WHERE owner=? ORDER BY updated DESC, n DESC", (owner,))]

    def get(self, owner: str, conversation_id: str) -> dict | None:
        """A turn's response is None once removed is 'deleted' or 'replaced': what happened to a document it used."""
        with self.store._db() as db:
            db.execute("BEGIN")  # both reads see the same moment
            row = db.execute("SELECT id,title,created,updated FROM conversations WHERE id=? AND owner=?",
                             (conversation_id, owner)).fetchone()
            if row is None:
                return None
            return dict(row) | {"turns": [
                {"id": t["id"], "question": t["question"], "standalone": t["standalone"],
                 "response": t["response"] and json.loads(t["response"]), "removed": t["removed"],
                 "document_ids": json.loads(t["live"]), "created": t["created"]}
                for t in reversed(self._turns(db, owner, conversation_id, TURNS))]}

    def rename(self, owner: str, conversation_id: str, title: str) -> bool:
        with self.store._db() as db:
            return db.execute("UPDATE conversations SET title=? WHERE id=? AND owner=?",
                              (_title(title), conversation_id, owner)).rowcount > 0

    def delete(self, owner: str, conversation_id: str) -> bool:
        with self.store._db() as db:
            return db.execute("DELETE FROM conversations WHERE id=? AND owner=?", (conversation_id, owner)).rowcount > 0

    def delete_all(self, owner: str) -> int:
        with self.store._db() as db:
            return db.execute("DELETE FROM conversations WHERE owner=?", (owner,)).rowcount

    def check_room(self, owner: str, conversation_id: str) -> bool:
        """Ask before paying for an answer. False if the conversation is gone; LimitError if it is full."""
        with self.store._db() as db:
            return self._room(db, owner, conversation_id)

    def add_turn(self, owner: str, conversation_id: str, question: str, standalone: str, response: dict,
                 document_ids: list[str], library_version: int | None = None) -> str | None:
        """Save an answer. Pass the library version read before the search (AnswerCache.version), so that an answer
        built on text that was replaced meanwhile is saved without that text."""
        turn_id, now, used = uuid.uuid4().hex, time.time(), set(document_ids) | _documents(response)
        with self.store._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self._room(db, owner, conversation_id):
                return None
            replaced = {r["id"]: r["replaced_at"] for r in db.execute(
                "SELECT id,replaced_at FROM documents WHERE owner=? AND id IN (SELECT value FROM json_each(?))",
                (owner, json.dumps(list(used))))}
            removed = None
            if used - replaced.keys():
                removed = "deleted"
            elif library_version is not None and any(at > library_version for at in replaced.values()):
                removed = "replaced"
            n = db.execute("INSERT INTO turns(id,conversation_id,owner,question,standalone,response,cited,removed,created)"
                           " VALUES(?,?,?,?,?,?,?,?,?)",
                           (turn_id, conversation_id, owner, question, standalone, None if removed else json.dumps(response),
                            json.dumps(list(dict.fromkeys(document_ids))), removed, now)).lastrowid
            db.executemany("INSERT INTO turn_documents VALUES(?,?)", [(d, n) for d in used])
            db.execute("UPDATE conversations SET updated=? WHERE id=?", (now, conversation_id))
        return turn_id

    def recent(self, owner: str, conversation_id: str, limit: int) -> list[Turn]:
        """The last turns, oldest first. Deleted documents are left out of document_ids."""
        with self.store._db() as db:
            rows = self._turns(db, owner, conversation_id, max(0, limit))
        return [Turn(r["question"], r["standalone"],
                     str(json.loads(r["response"]).get("answer") or "") if r["response"] else "",
                     tuple(json.loads(r["live"]))) for r in reversed(rows)]

    def expire(self, days: int) -> int:
        """Delete conversations of every user with no question for this many days. 0 keeps them."""
        if days <= 0:
            return 0
        with self.store._db() as db:
            return db.execute("DELETE FROM conversations WHERE updated<?", (time.time() - days * 86400,)).rowcount

    @staticmethod
    def _room(db, owner: str, conversation_id: str) -> bool:
        row = db.execute("SELECT (SELECT count(*) FROM turns WHERE conversation_id=c.id) used FROM conversations c"
                         " WHERE id=? AND owner=?", (conversation_id, owner)).fetchone()
        if row and row["used"] >= TURNS:
            raise LimitError(f"This conversation has {TURNS} questions, which is the limit. Start a new one.")
        return row is not None

    @staticmethod
    def _turns(db, owner: str, conversation_id: str, limit: int) -> list:
        return db.execute("SELECT t.*, (SELECT json_group_array(j.value) FROM json_each(t.cited) j JOIN documents d"
                          " ON d.id=j.value AND d.owner=t.owner) live FROM turns t"
                          " WHERE conversation_id=? AND owner=? ORDER BY n DESC LIMIT ?",
                          (conversation_id, owner, limit)).fetchall()
