"""One SQLite file: documents, chunks, keyword index, vectors and audit log.

Every read takes an owner and filters inside the query, so one user's rows never reach another.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import unicodedata
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

from app.interfaces import Chunk, Hit
from app.scripts import WIDE, query_terms, split_unspaced

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, filename TEXT NOT NULL, file_type TEXT NOT NULL,
  size INTEGER NOT NULL, file_hash TEXT NOT NULL, pending_hash TEXT, pending_name TEXT, text TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL, error TEXT, warnings TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
  parser_version TEXT, embedding TEXT, chunk_count INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, replaced_at INTEGER NOT NULL DEFAULT 0,
  dated TEXT NOT NULL DEFAULT '', UNIQUE(owner, file_hash));
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  owner TEXT NOT NULL, idx INTEGER NOT NULL, text TEXT NOT NULL, context TEXT NOT NULL, section TEXT NOT NULL,
  page_start INTEGER, page_end INTEGER, start INTEGER NOT NULL, "end" INTEGER NOT NULL, kind TEXT NOT NULL,
  content_hash TEXT NOT NULL, parent_start INTEGER, parent_end INTEGER, parent_page_start INTEGER,
  parent_page_end INTEGER, parent_hash TEXT);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document_id);
CREATE TABLE IF NOT EXISTS vector_tables(signature TEXT PRIMARY KEY, name TEXT NOT NULL, dimensions INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS keyword_tables(owner TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(at REAL NOT NULL, owner TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS library(owner TEXT PRIMARY KEY, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS conversations(
  n INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, owner TEXT NOT NULL, title TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS conversations_owner ON conversations(owner);
CREATE TABLE IF NOT EXISTS turns(
  n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, owner TEXT NOT NULL,
  question TEXT NOT NULL, standalone TEXT NOT NULL, response TEXT, cited TEXT NOT NULL, removed TEXT, created REAL NOT NULL,
  removed_at INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS turns_conversation ON turns(conversation_id);
CREATE TABLE IF NOT EXISTS turn_documents(
  document_id TEXT NOT NULL, turn INTEGER NOT NULL REFERENCES turns(n) ON DELETE CASCADE,
  PRIMARY KEY(document_id, turn)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS turn_documents_turn ON turn_documents(turn);
CREATE TABLE IF NOT EXISTS cached_answers(
  n INTEGER PRIMARY KEY, owner TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL, created REAL NOT NULL,
  response TEXT NOT NULL, UNIQUE(owner, key));
"""
# One table per owner: word rarity counted over everyone's text would reveal other users' words through the scores.
# M* keeps vowel signs inside words; without it Hindi and similar scripts break into fragments.
KEYWORDS = """CREATE VIRTUAL TABLE {} USING fts5(words, tokenize="porter unicode61 categories 'L* N* Co M*'")"""
ADDED = {"chunks": {"parent_start": "INTEGER", "parent_end": "INTEGER", "parent_page_start": "INTEGER",
                    "parent_page_end": "INTEGER", "parent_hash": "TEXT"},
         # columns newer than the first release
         "documents": {"replaced_at": "INTEGER NOT NULL DEFAULT 0", "dated": "TEXT NOT NULL DEFAULT ''"},
         "turns": {"removed_at": "INTEGER NOT NULL DEFAULT 0"}}
PUBLIC = ("id", "filename", "file_type", "size", "status", "error", "warnings", "version", "embedding",
          "chunk_count", "created", "updated", "file_hash", "parser_version", "dated")
# Otherwise FTS5 only marks deleted words, and they stay in the file. Older versions rebuild the index instead.
FORGETS_WORDS = sqlite3.sqlite_version_info >= (3, 42)
REBUILD_SHARE = 50  # removing more than 1/50 of an index word by word takes longer than rebuilding it
STOPWORDS = set("a an and are as at be by do does did for from has have how i in is it of on or that the their "
                "there this to was were what when where which who whom why will with".split())


class Duplicate(Exception):
    def __init__(self, document_id: str):
        super().__init__("This file is already stored")
        self.document_id = document_id


class Busy(Exception):
    """The document is being processed."""


def sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def _words(text: str) -> list[str]:
    return "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in text.translate(WIDE).lower()).split()


class Store:
    def __init__(self, folder: Path):
        self.files = folder / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self.path = folder / "rag.db"
        self.on_removal: list[Callable[[str], None]] = []  # called with the owner once old text is gone
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            for table, columns in ADDED.items():
                present = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                for name, kind in columns.items():
                    if name not in present:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                        if name == "parent_hash":
                            self._describe_parents(db)
                        if name == "removed_at":  # answers removed earlier kept their completed question
                            db.execute("UPDATE turns SET standalone=question WHERE removed IS NOT NULL")
            db.execute("DROP TABLE IF EXISTS chunks_fts")  # the single index of earlier versions
            for row in db.execute("SELECT DISTINCT owner FROM chunks").fetchall():
                self._keyword_table(db, row["owner"])

    @staticmethod
    def _describe_parents(db):
        """Fill the newer parent columns for documents indexed before they existed."""
        for doc in db.execute("SELECT DISTINCT document_id id FROM chunks WHERE parent_start IS NOT NULL").fetchall():
            text = db.execute("SELECT text FROM documents WHERE id=?", (doc["id"],)).fetchone()["text"]
            parents = db.execute("SELECT parent_start a, parent_end b, min(page_start) first, max(page_end) last,"
                                 " json_group_array(id) ids FROM chunks WHERE document_id=? AND parent_start IS NOT NULL"
                                 " GROUP BY parent_start, parent_end", (doc["id"],)).fetchall()
            db.executemany("UPDATE chunks SET parent_page_start=?,parent_page_end=?,parent_hash=? WHERE id=?",
                           [(p["first"], p["last"], sha(text[p["a"]:p["b"]]), i) for p in parents for i in json.loads(p["ids"])])

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.row_factory = sqlite3.Row
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            db.create_function("split_unspaced", 1, split_unspaced, deterministic=True)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")  # overwrite deleted text in the file
            with db:  # commit, or roll back on error
                yield db
        finally:
            db.close()

    # ---------- files ----------
    def file_path(self, document_id: str, file_hash: str) -> Path:
        return self.files / f"{document_id}-{file_hash[:16]}"

    def read_file(self, owner: str, document_id: str) -> tuple[dict, bytes] | None:
        doc = self.get(owner, document_id)
        path = doc and self.file_path(document_id, doc["file_hash"])
        return (doc, path.read_bytes()) if path and path.exists() else None

    # ---------- documents ----------
    def add(self, owner: str, filename: str, file_type: str, data: bytes) -> str:
        document_id, digest, now = uuid.uuid4().hex, sha(data), time.time()
        self.file_path(document_id, digest).write_bytes(data)
        try:
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                self._reject_duplicate(db, owner, digest)
                db.execute("INSERT INTO documents(id,owner,filename,file_type,size,file_hash,status,created,updated)"
                           " VALUES(?,?,?,?,?,?,'queued',?,?)",
                           (document_id, owner, filename, file_type, len(data), digest, now, now))
        except Exception:
            self.file_path(document_id, digest).unlink(missing_ok=True)
            raise
        return document_id

    @staticmethod
    def _reject_duplicate(db, owner: str, digest: str):
        if row := db.execute("SELECT id FROM documents WHERE owner=? AND (file_hash=? OR pending_hash=?)",
                             (owner, digest, digest)).fetchone():
            raise Duplicate(row["id"])

    def queue(self, owner: str, document_id: str, filename: str | None = None, data: bytes | None = None) -> bool:
        """Queue a re-index, or a replacement when data is given. The old version stays searchable."""
        digest = sha(data) if data is not None else None
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM documents WHERE id=? AND owner=?", (document_id, owner)).fetchone()
            if row is None:
                return False
            if row["status"] in ("queued", "processing"):
                raise Busy
            if digest:
                self._reject_duplicate(db, owner, digest)
                self.file_path(document_id, digest).write_bytes(data)
            db.execute("UPDATE documents SET status='queued',error=NULL,pending_hash=?,pending_name=?,updated=? WHERE id=?",
                       (digest, filename if digest else None, time.time(), document_id))
        return True

    def start(self, document_id: str) -> tuple[dict, bytes] | None:
        with self._db() as db:
            db.execute("UPDATE documents SET status='processing',updated=? WHERE id=?", (time.time(), document_id))
            row = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
        if row is None:
            return None
        return dict(row), self.file_path(document_id, row["pending_hash"] or row["file_hash"]).read_bytes()

    def unfinished(self) -> list[str]:
        with self._db() as db:
            return [r["id"] for r in db.execute("SELECT id FROM documents WHERE status IN ('queued','processing')")]

    def publish(self, document_id: str, text: str, chunks: list[Chunk], warnings: list[str], parser_version: str,
                signature: str | None, vectors: list[list[float]] | None, dated: str = "") -> bool:
        """Swap in new content in one transaction. False if the document was deleted meanwhile."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            doc = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            if doc is None:
                return False
            self._clear(db, document_id)
            table = self._vector_table(db, signature, len(vectors[0])) if vectors else None
            keywords = self._keyword_table(db, doc["owner"])
            for n, c in enumerate(chunks):
                chunk_id = db.execute(
                    'INSERT INTO chunks(document_id,owner,idx,text,context,section,page_start,page_end,start,"end",kind,'
                    "content_hash,parent_start,parent_end,parent_page_start,parent_page_end,parent_hash)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (document_id, doc["owner"], c.index, c.text, c.context, c.section, c.page_start, c.page_end,
                     c.start, c.end, c.kind, sha(c.search_text), c.parent_start, c.parent_end, c.parent_page_start,
                     c.parent_page_end, None if c.parent_start is None else sha(text[c.parent_start:c.parent_end]))).lastrowid
                db.execute(f"INSERT INTO {keywords}(rowid,words) VALUES(?,?)", (chunk_id, split_unspaced(c.search_text)))
                if table:
                    db.execute(f"INSERT INTO {table}(rowid,owner,embedding) VALUES(?,?,?)",
                               (chunk_id, doc["owner"], sqlite_vec.serialize_float32(vectors[n])))
            new = doc["pending_hash"]
            size = self.file_path(document_id, new or doc["file_hash"]).stat().st_size
            name = doc["pending_name"] or doc["filename"]
            db.execute("UPDATE documents SET status='ready',error=NULL,text=?,warnings=?,parser_version=?,embedding=?,"
                       "chunk_count=?,dated=?,updated=?,filename=?,file_type=?,size=?,file_hash=?,version=version+?,"
                       "pending_hash=NULL,pending_name=NULL WHERE id=?",
                       (text, json.dumps(warnings), parser_version, signature if vectors else None, len(chunks),
                        dated, time.time(), name, Path(name).suffix.lower(), size, new or doc["file_hash"], bool(new),
                        document_id))
            self._changed(db, doc["owner"], document_id, "replaced" if new else None)
        if new:
            self.file_path(document_id, doc["file_hash"]).unlink(missing_ok=True)
            self._removed(doc["owner"])
        return True

    def fail(self, document_id: str, message: str):
        with self._db() as db:
            row = db.execute("SELECT pending_hash FROM documents WHERE id=?", (document_id,)).fetchone()
            db.execute("UPDATE documents SET status='failed',error=?,pending_hash=NULL,pending_name=NULL,updated=?"
                       " WHERE id=?", (message, time.time(), document_id))
        if row and row["pending_hash"]:
            self.file_path(document_id, row["pending_hash"]).unlink(missing_ok=True)

    def delete(self, owner: str, document_id: str) -> bool:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM documents WHERE id=? AND owner=?", (document_id, owner)).fetchone():
                return False
            self._clear(db, document_id)
            db.execute("DELETE FROM documents WHERE id=?", (document_id,))
            self._changed(db, owner, document_id, "deleted")
        for path in self.files.glob(f"{document_id}-*"):
            path.unlink(missing_ok=True)
        self._removed(owner)
        return True

    # ---------- what was built on the documents ----------
    def _removed(self, owner: str):
        for forget in self.on_removal:
            forget(owner)
        self.empty_log()

    def empty_log(self):
        """The write-ahead log still holds deleted text. If a reader is in the way, the last connection to close
        empties it."""
        with self._db() as db:
            db.execute("PRAGMA busy_timeout=1000")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    @staticmethod
    def library_version(db, owner: str) -> int:
        row = db.execute("SELECT version FROM library WHERE owner=?", (owner,)).fetchone()
        return row["version"] if row else 0

    @staticmethod
    def raise_library_version(db, owner: str):
        """Cached answers of the old version can never be served, so they go too."""
        db.execute("INSERT INTO library VALUES(?,1) ON CONFLICT(owner) DO UPDATE SET version=version+1", (owner,))
        db.execute("DELETE FROM cached_answers WHERE owner=?", (owner,))

    def _changed(self, db, owner: str, document_id: str, removed: str | None):
        """Call inside the transaction that changes a document. removed says why its old text must be forgotten."""
        self.raise_library_version(db, owner)
        if removed:
            version = self.library_version(db, owner)
            db.execute("UPDATE documents SET replaced_at=? WHERE id=?", (version, document_id))
            db.execute("UPDATE turns SET response=NULL,standalone=question,removed=?,removed_at=? WHERE owner=?"
                       " AND response IS NOT NULL AND n IN (SELECT turn FROM turn_documents WHERE document_id=?)",
                       (removed, version, owner, document_id))

    def _clear(self, db, document_id: str):
        doc = db.execute("SELECT owner,count(*) n FROM chunks WHERE document_id=?", (document_id,)).fetchone()
        if not doc["n"]:
            return
        mine = "(SELECT id FROM chunks WHERE document_id=?)"
        for row in db.execute("SELECT name FROM vector_tables").fetchall():
            db.execute(f"DELETE FROM {row['name']} WHERE rowid IN {mine}", (document_id,))
        fts = self._keyword_table(db, doc["owner"])
        total = db.execute(f"SELECT count(*) FROM {fts}_docsize").fetchone()[0]
        rebuild = not FORGETS_WORDS or doc["n"] * REBUILD_SHARE > total
        if rebuild and FORGETS_WORDS:
            db.execute(f"INSERT INTO {fts}({fts},rank) VALUES('secure-delete',0)")
        db.execute(f"DELETE FROM {fts} WHERE rowid IN {mine}", (document_id,))
        if rebuild:
            db.execute(f"INSERT INTO {fts}({fts}) VALUES('rebuild')")
        if rebuild and FORGETS_WORDS:
            db.execute(f"INSERT INTO {fts}({fts},rank) VALUES('secure-delete',1)")
        db.execute("DELETE FROM chunks WHERE document_id=?", (document_id,))

    def get(self, owner: str, document_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute(f"SELECT {','.join(PUBLIC)} FROM documents WHERE id=? AND owner=?",
                             (document_id, owner)).fetchone()
        return self._public(row) if row else None

    def list(self, owner: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute(f"SELECT {','.join(PUBLIC)} FROM documents WHERE owner=? ORDER BY created DESC", (owner,))
            return [self._public(r) for r in rows]

    @staticmethod
    def _public(row) -> dict:
        return dict(row) | {"warnings": json.loads(row["warnings"])}

    # ---------- vectors ----------
    def _vector_table(self, db, signature: str, dimensions: int) -> str:
        row = db.execute("SELECT * FROM vector_tables WHERE signature=?", (signature,)).fetchone()
        if row:
            if row["dimensions"] != dimensions:
                raise ValueError("The embedding model changed its vector size")
            return row["name"]
        name = "vec_" + sha(signature)[:16]
        db.execute(f"CREATE VIRTUAL TABLE {name} USING vec0(owner TEXT PARTITION KEY, "
                   f"embedding FLOAT[{int(dimensions)}] distance_metric=cosine)")
        db.execute("INSERT INTO vector_tables VALUES(?,?,?)", (signature, name, dimensions))
        return name

    def known_vectors(self, document_id: str, signature: str) -> dict[str, list[float]]:
        """Vectors this document already has, by content hash, so unchanged text is not paid for again."""
        with self._db() as db:
            row = db.execute("SELECT name,dimensions FROM vector_tables WHERE signature=?", (signature,)).fetchone()
            if not row:
                return {}
            found = db.execute(f"SELECT c.content_hash h, v.embedding e FROM chunks c JOIN {row['name']} v ON v.rowid=c.id"
                               " WHERE c.document_id=?", (document_id,)).fetchall()
        import struct
        return {r["h"]: list(struct.unpack(f"{row['dimensions']}f", r["e"])) for r in found}

    # ---------- search ----------
    @staticmethod
    def _keyword_table(db, owner: str) -> str:
        """The owner's keyword index, built from their chunks if it is missing or was made with other rules."""
        name = "fts_" + sha(owner)[:16]
        old = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()
        if not old or old["sql"] != KEYWORDS.format(name):
            db.execute(f"DROP TABLE IF EXISTS {name}")
            db.execute(KEYWORDS.format(name))
            db.execute("INSERT OR IGNORE INTO keyword_tables VALUES(?,?)", (owner, name))
            db.execute(f"INSERT INTO {name}(rowid,words) SELECT id, split_unspaced(CASE context WHEN '' THEN"
                       " text ELSE context||char(10)||text END) FROM chunks WHERE owner=?", (owner,))
        if FORGETS_WORDS and not db.execute(f"SELECT 1 FROM {name}_config WHERE k='secure-delete' AND v=1").fetchone():
            db.execute(f"INSERT INTO {name}({name},rank) VALUES('secure-delete',1)")
            if old:  # words of documents deleted before this option was on
                db.execute(f"INSERT INTO {name}({name}) VALUES('rebuild')")
        return name

    @staticmethod
    def _filter(owner: str, document_ids, file_types) -> tuple[str, list]:
        sql, args = "c.owner=?", [owner]
        if document_ids:
            sql += " AND c.document_id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(document_ids))
        if file_types:
            sql += " AND d.file_type IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(file_types))
        return sql, args

    def search_vectors(self, owner, signature, vector, k, document_ids=None, file_types=None) -> list[tuple[int, float]]:
        with self._db() as db:
            row = db.execute("SELECT name FROM vector_tables WHERE signature=?", (signature,)).fetchone()
            if not row:
                return []
            sql, args = "", []
            if document_ids or file_types:
                where, args = self._filter(owner, document_ids, file_types)
                sql = f" AND rowid IN (SELECT c.id FROM chunks c JOIN documents d ON d.id=c.document_id WHERE {where})"
            rows = db.execute(f"SELECT rowid,distance FROM {row['name']} WHERE embedding MATCH ? AND k=? AND owner=?{sql}"
                              " ORDER BY distance", (sqlite_vec.serialize_float32(vector), k, owner, *args))
            return [(r["rowid"], 1 - r["distance"]) for r in rows]

    def search_keywords(self, owner, query, k, document_ids=None, file_types=None) -> list[tuple[int, float]]:
        words = list(dict.fromkeys(_words(query)))
        words = [w for w in words if w not in STOPWORDS] or words
        if not words:
            return []
        where, args = self._filter(owner, document_ids, file_types)
        with self._db() as db:
            row = db.execute("SELECT name FROM keyword_tables WHERE owner=?", (owner,)).fetchone()
            if not row:
                return []
            fts = row["name"]
            rows = db.execute(f"SELECT c.id, bm25({fts}) s FROM {fts} JOIN chunks c ON c.id={fts}.rowid"
                              " JOIN documents d ON d.id=c.document_id"
                              f" WHERE {fts} MATCH ? AND {where} ORDER BY s, c.id LIMIT ?",
                              (" OR ".join(query_terms(words)[:64]), *args, k))
            return [(r["id"], -r["s"]) for r in rows]

    def passage_keys(self, owner: str, chunk_ids: list[int]) -> dict[int, str]:
        """Chunks with equal keys show the reader and the model the same text."""
        with self._db() as db:
            rows = db.execute("SELECT id, content_hash||coalesce(parent_hash,'') k FROM chunks"
                              " WHERE owner=? AND id IN (SELECT value FROM json_each(?))", (owner, json.dumps(chunk_ids)))
            return {r["id"]: r["k"] for r in rows}

    def documents_of(self, owner: str, chunk_ids: list[int]) -> dict[int, str]:
        with self._db() as db:
            rows = db.execute("SELECT id, document_id FROM chunks WHERE owner=? AND id IN (SELECT value FROM json_each(?))",
                              (owner, json.dumps(chunk_ids)))
            return {r["id"]: r["document_id"] for r in rows}

    def chunk_ids(self, owner: str, document_id: str, longest: int) -> list[int]:
        """A document's chunks in reading order. Empty if its text has more than longest characters."""
        with self._db() as db:
            db.execute("BEGIN")  # both reads see the same version
            row = db.execute("SELECT length(text) n FROM documents WHERE id=? AND owner=?", (document_id, owner)).fetchone()
            if row is None or row["n"] > longest:
                return []
            return [r["id"] for r in db.execute("SELECT id FROM chunks WHERE document_id=? AND owner=? ORDER BY start, idx",
                                                (document_id, owner))]

    def hits(self, owner: str, chunk_ids: list[int]) -> list[Hit]:
        """Load chunks in the order given."""
        with self._db() as db:
            rows = db.execute("SELECT c.*, d.filename, d.dated FROM chunks c JOIN documents d ON d.id=c.document_id"
                              " WHERE c.owner=? AND c.id IN (SELECT value FROM json_each(?))",
                              (owner, json.dumps(chunk_ids))).fetchall()
            # Each text is read once: it can be 20 MB, and many hits can share it.
            parents = {r["id"]: "" for r in rows}
            for document_id in {r["document_id"] for r in rows if r["parent_start"] is not None}:
                text = db.execute("SELECT text FROM documents WHERE id=?", (document_id,)).fetchone()["text"]
                parents |= {r["id"]: text[r["parent_start"]:r["parent_end"]] for r in rows
                            if r["document_id"] == document_id and r["parent_start"] is not None}
        found = {r["id"]: Hit(r["id"], r["document_id"], r["filename"], r["text"], r["section"], r["page_start"],
                              r["page_end"], r["start"], r["end"], r["context"], r["content_hash"],
                              parent_start=r["parent_start"], parent_end=r["parent_end"], dated=r["dated"],
                              parent_text=parents[r["id"]], parent_page_start=r["parent_page_start"],
                              parent_page_end=r["parent_page_end"]) for r in rows}
        return [found[i] for i in chunk_ids if i in found]

    # ---------- audit ----------
    def audit(self, owner: str, action: str, target: str | None = None, **detail):
        with self._db() as db:
            db.execute("INSERT INTO audit VALUES(?,?,?,?,?)", (time.time(), owner, action, target, json.dumps(detail)))
