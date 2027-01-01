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


def _response(raw: str | None) -> dict | None:
    try:
        response = json.loads(raw or "null")
    except ValueError:
        return None
    return response if isinstance(response, dict) else None


class Conversations:
    """With days above 0, a conversation without a question for that long is treated as gone, even before expire()."""

    def __init__(self, store: Store, days: int = 0):
        self.store, self.days = store, days

    def _oldest(self) -> float:
        return time.time() - self.days * 86400 if self.days > 0 else 0

    def create(self, owner: str, title: str) -> str:
        title, conversation_id, now = _title(title), uuid.uuid4().hex, time.time()
        with self.store._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM conversations WHERE owner=? AND updated>=?",
                          (owner, self._oldest())).fetchone()[0] >= CONVERSATIONS:
                raise LimitError(f"You have {CONVERSATIONS} saved conversations, which is the limit. Delete one first.")
            db.execute("INSERT INTO conversations(id,owner,title,created,updated) VALUES(?,?,?,?,?)",
                       (conversation_id, owner, title, now, now))
        return conversation_id

    def list(self, owner: str) -> list[dict]:
        """Latest activity first."""
        with self.store._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,title,created,updated,(SELECT count(*) FROM turns t WHERE t.conversation_id=c.id) turns"
                " FROM conversations c WHERE owner=? AND updated>=? ORDER BY updated DESC, n DESC", (owner, self._oldest()))]

    def get(self, owner: str, conversation_id: str) -> dict | None:
        """A turn without a response says why in removed: 'deleted' or 'replaced' for what happened to a document it
        used, 'unreadable' if what was stored is damaged."""
        with self.store._db() as db:
            db.execute("BEGIN")  # both reads see the same moment
            row = db.execute("SELECT id,title,created,updated FROM conversations WHERE id=? AND owner=? AND updated>=?",
                             (conversation_id, owner, self._oldest())).fetchone()
            if row is None:
                return None
            return dict(row) | {"turns": [
                {"id": t["id"], "question": t["question"], "standalone": t["standalone"],
                 "response": (response := _response(t["response"])),
                 "removed": t["removed"] or (None if response is not None else "unreadable"),
                 "document_ids": json.loads(t["live"]), "created": t["created"]}
                for t in reversed(self._turns(db, owner, conversation_id, TURNS))]}

    def rename(self, owner: str, conversation_id: str, title: str) -> bool:
        with self.store._db() as db:
            return db.execute("UPDATE conversations SET title=? WHERE id=? AND owner=? AND updated>=?",
                              (_title(title), conversation_id, owner, self._oldest())).rowcount > 0

    def delete(self, owner: str, conversation_id: str) -> bool:
        with self.store._db() as db:
            found = db.execute("DELETE FROM conversations WHERE id=? AND owner=?", (conversation_id, owner)).rowcount > 0
        self.store.empty_log()
        return found

    def delete_all(self, owner: str) -> int:
        with self.store._db() as db:
            count = db.execute("DELETE FROM conversations WHERE owner=?", (owner,)).rowcount
        self.store.empty_log()
        return count

    def check_room(self, owner: str, conversation_id: str) -> bool:
        """Ask before paying for an answer. False if the conversation is gone; LimitError if it is full."""
        with self.store._db() as db:
            return self._room(db, owner, conversation_id)

    def add_turn(self, owner: str, conversation_id: str, question: str, standalone: str, response: dict,
                 document_ids: list[str], library_version: int | None = None, related: list[str] = ()) -> str | None:
        """Save an answer. Pass the library version read before the conversation and the documents were
        (AnswerCache.version), so that an answer built on text removed meanwhile is saved without that text.
        related: documents the turn may repeat text or names from without using them as a source, see linked()."""
        turn_id, now = uuid.uuid4().hex, time.time()
        used = {*document_ids, *related} | _documents(response)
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
            elif library_version is not None:
                if any(at > library_version for at in replaced.values()):
                    removed = "replaced"
                # An earlier turn lost its text after this one was completed from it.
                elif row := db.execute("SELECT removed FROM turns WHERE conversation_id=? AND removed_at>?",
                                       (conversation_id, library_version)).fetchone():
                    removed = row["removed"]
            n = db.execute("INSERT INTO turns(id,conversation_id,owner,question,standalone,response,cited,removed,created)"
                           " VALUES(?,?,?,?,?,?,?,?,?)",
                           (turn_id, conversation_id, owner, question, question if removed else standalone,
                            None if removed else json.dumps(response), json.dumps(list(dict.fromkeys(document_ids))),
                            removed, now)).lastrowid
            db.executemany("INSERT INTO turn_documents VALUES(?,?)", [(d, n) for d in used])
            db.execute("UPDATE conversations SET updated=? WHERE id=?", (now, conversation_id))
        return turn_id

    def recent(self, owner: str, conversation_id: str, limit: int) -> list[Turn]:
        """The last turns, oldest first. Deleted documents are left out of document_ids."""
        with self.store._db() as db:
            rows = self._turns(db, owner, conversation_id, max(0, limit))
        return [Turn(r["question"], r["standalone"], str((_response(r["response"]) or {}).get("answer") or ""),
                     tuple(json.loads(r["live"]))) for r in reversed(rows)]

    def linked(self, owner: str, conversation_id: str, limit: int) -> list[str]:
        """Documents the turns of recent() may hold text from. Turns already without their text count for nothing."""
        with self.store._db() as db:
            turns = [t["n"] for t in self._turns(db, owner, conversation_id, max(0, limit)) if t["response"]]
            return [r["document_id"] for r in db.execute(
                "SELECT DISTINCT document_id FROM turn_documents WHERE turn IN (SELECT value FROM json_each(?))"
                " ORDER BY document_id", (json.dumps(turns),))]

    def expire(self, days: int) -> int:
        """Delete conversations of every user with no question for this many days. 0 keeps them."""
        if days <= 0:
            return 0
        with self.store._db() as db:
            return db.execute("DELETE FROM conversations WHERE updated<?", (time.time() - days * 86400,)).rowcount

    def _room(self, db, owner: str, conversation_id: str) -> bool:
        row = db.execute("SELECT (SELECT count(*) FROM turns WHERE conversation_id=c.id) used FROM conversations c"
                         " WHERE id=? AND owner=? AND updated>=?", (conversation_id, owner, self._oldest())).fetchone()
        if row and row["used"] >= TURNS:
            raise LimitError(f"This conversation has {TURNS} questions, which is the limit. Start a new one.")
        return row is not None

    def _turns(self, db, owner: str, conversation_id: str, limit: int) -> list:
        return db.execute("SELECT t.*, (SELECT json_group_array(j.value) FROM json_each(t.cited) j JOIN documents d"
                          " ON d.id=j.value AND d.owner=t.owner) live FROM turns t"
                          " JOIN conversations c ON c.id=t.conversation_id AND c.updated>=?"
                          " WHERE t.conversation_id=? AND t.owner=? ORDER BY t.n DESC LIMIT ?",
                          (self._oldest(), conversation_id, owner, limit)).fetchall()
