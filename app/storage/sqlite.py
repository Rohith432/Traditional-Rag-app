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
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

from app.interfaces import Chunk, Hit

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, filename TEXT NOT NULL, file_type TEXT NOT NULL,
  size INTEGER NOT NULL, file_hash TEXT NOT NULL, pending_hash TEXT, pending_name TEXT, text TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL, error TEXT, warnings TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
  parser_version TEXT, embedding TEXT, chunk_count INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(owner, file_hash));
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  owner TEXT NOT NULL, idx INTEGER NOT NULL, text TEXT NOT NULL, context TEXT NOT NULL, section TEXT NOT NULL,
  page_start INTEGER, page_end INTEGER, start INTEGER NOT NULL, "end" INTEGER NOT NULL, kind TEXT NOT NULL,
  content_hash TEXT NOT NULL, parent_start INTEGER, parent_end INTEGER);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document_id);
CREATE TABLE IF NOT EXISTS vector_tables(signature TEXT PRIMARY KEY, name TEXT NOT NULL, dimensions INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit(at REAL NOT NULL, owner TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT);
"""
# M* keeps vowel signs inside words; without it Hindi and similar scripts break into fragments.
KEYWORDS = """CREATE VIRTUAL TABLE chunks_fts USING fts5(search_text, tokenize="porter unicode61 categories 'L* N* Co M*'")"""
ADDED = {"chunks": {"parent_start": "INTEGER", "parent_end": "INTEGER"}}  # columns newer than the first release
PUBLIC = ("id", "filename", "file_type", "size", "status", "error", "warnings", "version", "embedding",
          "chunk_count", "created", "updated", "file_hash", "parser_version")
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
    return "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in text.lower()).split()


class Store:
    def __init__(self, folder: Path):
        self.files = folder / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self.path = folder / "rag.db"
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            for table, columns in ADDED.items():
                present = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                for name, kind in columns.items():
                    if name not in present:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            old = db.execute("SELECT sql FROM sqlite_master WHERE name='chunks_fts'").fetchone()
            if not old or old["sql"] != KEYWORDS:
                db.execute("DROP TABLE IF EXISTS chunks_fts")
                db.execute(KEYWORDS)
                db.execute("INSERT INTO chunks_fts(rowid,search_text) SELECT id, CASE context WHEN '' THEN text"
                           " ELSE context||char(10)||text END FROM chunks")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.row_factory = sqlite3.Row
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            db.execute("PRAGMA foreign_keys=ON")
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
                signature: str | None, vectors: list[list[float]] | None) -> bool:
        """Swap in new content in one transaction. False if the document was deleted meanwhile."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            doc = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            if doc is None:
                return False
            self._clear(db, document_id)
            table = self._vector_table(db, signature, len(vectors[0])) if vectors else None
            for n, c in enumerate(chunks):
                chunk_id = db.execute(
                    'INSERT INTO chunks(document_id,owner,idx,text,context,section,page_start,page_end,start,"end",kind,'
                    "content_hash,parent_start,parent_end) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (document_id, doc["owner"], c.index, c.text, c.context, c.section, c.page_start, c.page_end,
                     c.start, c.end, c.kind, sha(c.search_text), c.parent_start, c.parent_end)).lastrowid
                db.execute("INSERT INTO chunks_fts(rowid,search_text) VALUES(?,?)", (chunk_id, c.search_text))
                if table:
                    db.execute(f"INSERT INTO {table}(rowid,owner,embedding) VALUES(?,?,?)",
                               (chunk_id, doc["owner"], sqlite_vec.serialize_float32(vectors[n])))
            new = doc["pending_hash"]
            size = self.file_path(document_id, new or doc["file_hash"]).stat().st_size
            name = doc["pending_name"] or doc["filename"]
            db.execute("UPDATE documents SET status='ready',error=NULL,text=?,warnings=?,parser_version=?,embedding=?,"
                       "chunk_count=?,updated=?,filename=?,file_type=?,size=?,file_hash=?,version=version+?,"
                       "pending_hash=NULL,pending_name=NULL WHERE id=?",
                       (text, json.dumps(warnings), parser_version, signature if vectors else None, len(chunks),
                        time.time(), name, Path(name).suffix.lower(), size, new or doc["file_hash"], bool(new),
                        document_id))
        if new:
            self.file_path(document_id, doc["file_hash"]).unlink(missing_ok=True)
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
        for path in self.files.glob(f"{document_id}-*"):
            path.unlink(missing_ok=True)
        return True

    def _clear(self, db, document_id: str):
        mine = "(SELECT id FROM chunks WHERE document_id=?)"
        for row in db.execute("SELECT name FROM vector_tables").fetchall():
            db.execute(f"DELETE FROM {row['name']} WHERE rowid IN {mine}", (document_id,))
        db.execute(f"DELETE FROM chunks_fts WHERE rowid IN {mine}", (document_id,))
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
            rows = db.execute("SELECT c.id, bm25(chunks_fts) s FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid"
                              " JOIN documents d ON d.id=c.document_id"
                              f" WHERE chunks_fts MATCH ? AND {where} ORDER BY s, c.id LIMIT ?",
                              (" OR ".join(f'"{w}"' for w in words[:64]), *args, k))
            return [(r["id"], -r["s"]) for r in rows]

    def hits(self, owner: str, chunk_ids: list[int]) -> list[Hit]:
        """Load chunks in the order given."""
        with self._db() as db:
            rows = db.execute("SELECT c.*, d.filename, substr(d.text, c.parent_start+1, c.parent_end-c.parent_start) parent_text"
                              " FROM chunks c JOIN documents d ON d.id=c.document_id"
                              " WHERE c.owner=? AND c.id IN (SELECT value FROM json_each(?))",
                              (owner, json.dumps(chunk_ids))).fetchall()
        found = {r["id"]: Hit(r["id"], r["document_id"], r["filename"], r["text"], r["section"], r["page_start"],
                              r["page_end"], r["start"], r["end"], r["context"], r["content_hash"],
                              parent_start=r["parent_start"], parent_end=r["parent_end"],
                              parent_text=r["parent_text"] or "") for r in rows}
        return [found[i] for i in chunk_ids if i in found]

    # ---------- audit ----------
    def audit(self, owner: str, action: str, target: str | None = None, **detail):
        with self._db() as db:
            db.execute("INSERT INTO audit VALUES(?,?,?,?,?)", (time.time(), owner, action, target, json.dumps(detail)))
