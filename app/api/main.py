"""HTTP API and web interface. Run: uvicorn --factory app.api.main:create_app"""
import hmac
import logging
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import Settings, load_settings
from app.generation.generator import SYSTEM, generate, location, select
from app.ingestion.parsers import ParseError, check_type
from app.ingestion.pipeline import Ingestor
from app.interfaces import Hit, ProviderError
from app.providers import make_embedder, make_llm, make_reranker
from app.retrieval.pipeline import Retriever
from app.storage.sqlite import Busy, Duplicate, Store

log = logging.getLogger("rag")
WEB = Path(__file__).resolve().parents[2] / "web"
SAFE_VIEW = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp"}
HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"}


class Query(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    document_ids: list[str] = Field(default=[], max_length=200)
    file_types: list[str] = Field(default=[], max_length=50)
    top_k: int | None = Field(default=None, ge=1, le=30)
    mode: Literal["hybrid", "vector", "keyword"] = "hybrid"
    rerank: bool = True
    debug: bool = False


class BodyGuard:
    """Check the key and the size before any of the body is stored. Chunked bodies have no honest length, so refuse them."""

    def __init__(self, app, max_bytes: int, allowed):
        self.app, self.max_bytes, self.allowed = app, max_bytes, allowed

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        length = headers.get("content-length", "")
        problem = None
        if "transfer-encoding" in headers or not (length.isascii() and length.isdigit()):
            problem = 411, "Content-Length is required, and chunked uploads are not accepted"
        elif not self.allowed(headers.get("authorization", "")):
            problem = 401, "A valid access key is required"
        elif int(length) > self.max_bytes:
            problem = 413, f"Uploads are limited to {self.max_bytes // 1024 // 1024} MB in total"
        if problem:
            response = JSONResponse({"detail": problem[1]}, problem[0], HEADERS | {"Connection": "close"})
            return await response(scope, receive, send)
        seen = 0

        async def counted():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > self.max_bytes:
                raise HTTPException(413, "The upload is larger than it claimed")
            return message
        await self.app(scope, counted, send)


class RateLimit:
    """Sliding one-minute window per user, in memory (one server process)."""

    def __init__(self, limit: int):
        self.limit, self.calls, self.lock = limit, defaultdict(deque), Lock()

    def check(self, user: str):
        now = time.monotonic()
        with self.lock:
            q = self.calls[user]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.limit:
                raise HTTPException(429, "Too many requests. Wait a minute and try again.", {"Retry-After": "60"})
            q.append(now)


def create_app(settings: Settings | None = None, llm=None, embedder=None, reranker=None) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = settings or load_settings()
    store = Store(s.data_dir)
    llm, embedder = llm or make_llm(s.llm), embedder or make_embedder(s.embedding)
    reranker = reranker or make_reranker(s.rerank)
    ingestor, retriever = Ingestor(store, s, embedder), Retriever(store, s, embedder, reranker)
    limiter, max_bytes = RateLimit(s.requests_per_minute), s.max_upload_mb * 1024 * 1024

    @asynccontextmanager
    async def lifespan(_):
        ingestor.resume()
        yield
        ingestor.close()

    app = FastAPI(title="Traditional RAG", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        start, rid = time.perf_counter(), uuid.uuid4().hex[:12]
        response = await call_next(request)
        for k, v in HEADERS.items():
            if not (k == "Content-Security-Policy" and request.url.path == "/docs"):
                response.headers.setdefault(k, v)
        response.headers["X-Request-ID"] = rid
        log.info("%s %s %s %s %.0fms", rid, request.method, request.url.path, response.status_code,
                 (time.perf_counter() - start) * 1000)
        return response

    @app.exception_handler(ProviderError)
    async def provider_error(_, e: ProviderError):
        log.warning("provider error: %s", e)
        return JSONResponse({"detail": f"The model provider failed. {e}"}, 502)

    def identify(authorization: str) -> str | None:
        if not s.auth:
            return "local"
        key, found = authorization.removeprefix("Bearer ").strip().encode(), None
        for known, name in s.users.items():
            if hmac.compare_digest(known.encode(), key):
                found = name
        return found

    def user(authorization: Annotated[str, Header()] = "") -> str:
        if (who := identify(authorization)) is None:
            raise HTTPException(401, "A valid access key is required", {"WWW-Authenticate": "Bearer"})
        return who

    app.add_middleware(BodyGuard, max_bytes=max_bytes + 64 * 1024, allowed=lambda header: identify(header) is not None)

    def limited(who: Annotated[str, Depends(user)]) -> str:
        limiter.check(who)
        return who

    User, Limited = Annotated[str, Depends(user)], Annotated[str, Depends(limited)]

    def clean_name(raw: str | None) -> str:
        name = re.sub(r"[\x00-\x1f\x7f<>\"]", "", (raw or "").replace("\\", "/").split("/")[-1]).strip()
        return (name[:-len(Path(name).suffix)] if Path(name).suffix else name)[:150] + Path(name).suffix[:12]

    def source(h: Hit, n: int) -> dict:
        return {"number": n, "chunk_id": h.chunk_id, "document_id": h.document_id, "filename": h.filename,
                "location": location(h), "section": h.section, "page_start": h.page_start, "page_end": h.page_end,
                "start": h.start, "end": h.end, "text": h.text, "parent_text": h.parent_text,
                "parent_page_start": h.parent_page_start, "parent_page_end": h.parent_page_end, "scores": h.scores}

    def find(who: str, q: Query):
        try:
            question = " ".join(q.question.replace("\0", "").split())
            question.encode()
        except UnicodeEncodeError:
            raise HTTPException(422, "The question contains invalid characters") from None
        if not question:
            raise HTTPException(422, "The question is empty")
        types = ["." + t.lower().lstrip(".") for t in q.file_types]
        return question, retriever.retrieve(who, question, q.top_k, q.document_ids, types, q.mode, q.rerank)

    @app.get("/api/health")
    def health():
        store.unfinished()
        return {"status": "ok"}

    @app.get("/api/config")
    def config(who: User):
        return {"user": who, "llm": llm and llm.signature,
                "embedding": embedder and {"model": f"{s.embedding.provider}/{s.embedding.model}" if s.embedding
                                           else embedder.signature, "signature": embedder.signature},
                "rerank": reranker and reranker.signature, "max_upload_mb": s.max_upload_mb}

    @app.get("/api/documents")
    def list_documents(who: User):
        return store.list(who)

    @app.post("/api/documents", status_code=202)
    def upload(who: Limited, files: Annotated[list[UploadFile], File()]):
        if len(files) > 20:
            raise HTTPException(422, "Upload at most 20 files at a time")
        results = []
        for f in files:
            name, data = clean_name(f.filename), f.file.read()
            try:
                document_id = store.add(who, name, check_type(name, data), data)
            except ParseError as e:
                results.append({"filename": name, "status": "rejected", "error": str(e)})
                continue
            except Duplicate as e:
                results.append({"filename": name, "status": "duplicate", "id": e.document_id})
                continue
            store.audit(who, "upload", document_id, filename=name, size=len(data))
            ingestor.submit(document_id)
            results.append({"filename": name, "status": "queued", "id": document_id})
        return results

    @app.get("/api/documents/{document_id}")
    def get_document(who: User, document_id: str):
        if not (doc := store.get(who, document_id)):
            raise HTTPException(404, "Document not found")
        return doc

    def requeue(who, document_id, *replacement):
        try:
            if not store.queue(who, document_id, *replacement):
                raise HTTPException(404, "Document not found")
        except Busy:
            raise HTTPException(409, "This document is still being processed") from None
        except Duplicate:
            raise HTTPException(409, "That file is already stored") from None
        ingestor.submit(document_id)
        return {"id": document_id, "status": "queued"}

    @app.put("/api/documents/{document_id}", status_code=202)
    def replace(who: Limited, document_id: str, file: UploadFile):
        name, data = clean_name(file.filename), file.file.read()
        try:
            check_type(name, data)
        except ParseError as e:
            raise HTTPException(422, str(e)) from None
        out = requeue(who, document_id, name, data)
        store.audit(who, "replace", document_id, filename=name, size=len(data))
        return out

    @app.post("/api/documents/{document_id}/reindex", status_code=202)
    def reindex(who: Limited, document_id: str):
        out = requeue(who, document_id)
        store.audit(who, "reindex", document_id)
        return out

    @app.delete("/api/documents/{document_id}", status_code=204)
    def delete(who: Limited, document_id: str):
        if not store.delete(who, document_id):
            raise HTTPException(404, "Document not found")
        store.audit(who, "delete", document_id)

    @app.get("/api/documents/{document_id}/file")
    def download(who: User, document_id: str):
        if not (found := store.read_file(who, document_id)):
            raise HTTPException(404, "Document not found")
        doc, data = found
        store.audit(who, "download", document_id)
        # HTML and SVG must never run in this origin, so everything else is a plain download.
        kind = SAFE_VIEW.get(doc["file_type"], "application/octet-stream")
        return Response(data, media_type=kind, headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc['filename'])}",
            "Content-Security-Policy": "sandbox; default-src 'none'"})

    @app.post("/api/search")
    def search(who: Limited, q: Query):
        _, r = find(who, q)
        store.audit(who, "search", results=len(r.hits))
        return {"results": [source(h, n) for n, h in enumerate(r.hits, 1)], "timings_ms": r.timings_ms,
                "warnings": r.warnings}

    @app.post("/api/ask")
    def ask(who: Limited, q: Query):
        if llm is None:
            raise HTTPException(503, "No answer model is configured. Set LLM_PROVIDER and LLM_MODEL, or use search.")
        start = time.perf_counter()
        question, r = find(who, q)
        sources = select(r.hits, s.context_tokens)
        before = time.perf_counter()
        a = generate(llm, question, sources)
        end = time.perf_counter()
        done = a.completion
        timings = r.timings_ms | {"generation": round((end - before) * 1000, 1), "total": round((end - start) * 1000, 1)}
        usage = {"input_tokens": done and done.input_tokens, "output_tokens": done and done.output_tokens}
        store.audit(who, "ask", status=a.status, model=llm.signature, **usage)
        out = {"status": a.status, "answer": a.text, "citations": a.citations, "warnings": r.warnings + a.warnings,
               "sources": [source(h, n) for n, h in enumerate(sources, 1)], "timings_ms": timings, "usage": usage,
               "model": llm.signature}
        if q.debug:
            out["debug"] = {"query": question, "mode": q.mode, "system_prompt": SYSTEM, "prompt": a.prompt,
                            "raw_answer": done and done.text,
                            "candidates": [source(h, n) for n, h in enumerate(r.candidates, 1)]}
        return out

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
