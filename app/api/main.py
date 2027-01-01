"""HTTP API and web interface. Run: uvicorn --factory app.api.main:create_app"""
import asyncio
import hmac
import json
import logging
import re
import time
import uuid
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from dataclasses import replace as changed
from http import HTTPStatus
from pathlib import Path
from textwrap import shorten
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.schema import SCHEMAS, Answer, Problem, human, published
from app.api.schema import VERSION as SCHEMA_VERSION
from app.config import Settings, load_settings
from app.generation import prompts
from app.generation.generator import generate, location, select
from app.ingestion.parsers import ParseError, check_type
from app.ingestion.pipeline import Ingestor
from app.interfaces import Hit, Issue, ProviderError, Understood
from app.providers import make_embedder, make_llm, make_reranker, make_rewriter
from app.query.evidence import reconsider, suggestions, to_summarise
from app.query.understand import summary_topic, understand
from app.retrieval.pipeline import WIDER, Retrieval, Retriever, settings_for
from app.storage.cache import AnswerCache, cacheable
from app.storage.conversations import ConversationError, Conversations, LimitError
from app.storage.sqlite import Busy, Duplicate, Store

log = logging.getLogger("rag")
WEB = Path(__file__).resolve().parents[2] / "web"
SAFE_VIEW = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp"}
HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"}


FIXED = {"small_talk": ("small_talk", "Hello. Ask me anything about your documents, and I will answer with the passages I used."),
         "unclear": ("needs_clarification", "What would you like to know about? Name a topic or a document, and I will search for it.")}


class Query(BaseModel):
    model_config = {"json_schema_extra": {"examples": [{"question": "What is the notice period?", "format": "human"}]}}
    question: str = Field(min_length=1, max_length=2000)
    document_ids: list[str] = Field(default=[], max_length=200)
    file_types: list[str] = Field(default=[], max_length=50)
    top_k: int | None = Field(default=None, ge=1, le=30)
    mode: Literal["hybrid", "vector", "keyword"] = "hybrid"
    rerank: bool = True
    debug: bool = False
    format: Literal["machine", "human", "both"] = Field("machine", description="machine: for programs. human: in reading order")
    conversation_id: str | None = Field(None, max_length=64, description="Continue a saved conversation, or 'new' to start one. "
                                        "Without it nothing is saved and the question stands alone")
    use_cache: bool = True


class Title(BaseModel):
    title: str = Field(min_length=1, max_length=120)


KEEP_ALIVE = 15  # seconds without an event before a comment is sent, so that no proxy closes the connection
WRITERS, EACH = 32, 4  # streamed answers written at the same time, in total and for one user


def trouble(status: int, detail: str, kind: str = "about:blank", request_id: str = "", errors=()) -> dict:
    return Problem(type=kind, title=HTTPStatus(status).phrase, status=status, detail=detail, instance=f"/requests/{request_id}",
                   errors=list(errors)).model_dump()


def problem(status: int, detail: str, kind: str = "about:blank", request_id: str = "", errors=(), headers=None) -> JSONResponse:
    return JSONResponse(trouble(status, detail, kind, request_id, errors), status, headers, media_type="application/problem+json")


class BodyGuard:
    """Check the key and the size before any of the body is stored. Chunked bodies have no honest length, so refuse them."""

    def __init__(self, app, max_bytes: int, allowed):
        self.app, self.max_bytes, self.allowed = app, max_bytes, allowed

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        length = headers.get("content-length", "")
        refused = None
        if "transfer-encoding" in headers or not (length.isascii() and length.isdigit()):
            refused = 411, "Content-Length is required, and chunked uploads are not accepted"
        elif not self.allowed(headers.get("authorization", "")):
            refused = 401, "A valid access key is required"
        elif int(length) > self.max_bytes:
            refused = 413, f"Uploads are limited to {self.max_bytes // 1024 // 1024} MB in total"
        if refused:
            rid = uuid.uuid4().hex[:12]
            response = problem(*refused, request_id=rid, headers=HEADERS | {"Connection": "close", "X-Request-ID": rid})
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


def create_app(settings: Settings | None = None, llm=None, embedder=None, reranker=None, rewriter=None) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = settings or load_settings()
    store = Store(s.data_dir)
    conversations, cache = Conversations(store, s.conversation_days), AnswerCache(store, s.cache_hours)
    rewriter = rewriter or (llm if llm and s.followups == "auto" else make_rewriter(s))
    llm, embedder = llm or make_llm(s.llm), embedder or make_embedder(s.embedding)
    reranker = reranker or make_reranker(s.rerank)
    ingestor, retriever = Ingestor(store, s, embedder), Retriever(store, s, embedder, reranker, cache)
    writers, writing, counting = ThreadPoolExecutor(WRITERS, "answer"), Counter(), Lock()
    limiter, max_bytes = RateLimit(s.requests_per_minute), s.max_upload_mb * 1024 * 1024

    # Everything besides the question that can change an answer. Keys are left out: they do not.
    def identity(cfg):
        return cfg and [cfg.provider, cfg.model, cfg.base_url, list(map(list, cfg.options))]
    cache_parts = {"schema": SCHEMA_VERSION, "prompt": prompts.VERSION, "llm": [llm and llm.signature, identity(s.llm)],
                   "embedding": [embedder and embedder.signature, identity(s.embedding)],
                   "reranker": [reranker and reranker.signature, identity(s.rerank)],
                   "settings": [s.candidates, s.top_k, s.context_tokens, s.wide_context_tokens, s.min_similarity, s.fusion,
                                s.fusion_weight, s.rrf_k]}

    @asynccontextmanager
    async def lifespan(_):
        ingestor.resume()
        conversations.expire(s.conversation_days)
        yield
        writers.shutdown(wait=True, cancel_futures=True)
        ingestor.close()

    app = FastAPI(title="Traditional RAG", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        start, rid = time.perf_counter(), uuid.uuid4().hex[:12]
        request.state.id = rid
        try:
            response = await call_next(request)
        except Exception:
            log.exception("%s failed", rid)
            response = failed(request, 500, "Something went wrong on the server. Try again.", "/problems/internal")
        for k, v in HEADERS.items():
            if not (k == "Content-Security-Policy" and request.url.path == "/docs"):
                response.headers.setdefault(k, v)
        response.headers["X-Request-ID"] = rid
        log.info("%s %s %s %s %.0fms", rid, request.method, request.url.path, response.status_code,
                 (time.perf_counter() - start) * 1000)
        return response

    def failed(request: Request, status: int, detail: str, kind: str = "about:blank", **more):
        return problem(status, detail, kind, getattr(request.state, "id", ""), **more)

    @app.exception_handler(ProviderError)
    async def provider_error(request: Request, e: ProviderError):
        log.warning("provider error: %s", e)
        return failed(request, 502, f"The model provider failed. {e}", "/problems/provider-failed")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException):
        return failed(request, e.status_code, str(e.detail), headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, e: RequestValidationError):
        errors = [{"field": ".".join(map(str, x["loc"][1:])), "message": x["msg"]} for x in e.errors()]
        return failed(request, 422, "; ".join(f"{x['field']}: {x['message']}" for x in errors)[:500], "/problems/invalid-request", errors=errors)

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

    def source(h: Hit, n: int, used: bool = False) -> dict:
        return {"number": n, "used": used, "dated": h.dated, "chunk_id": h.chunk_id, "document_id": h.document_id, "filename": h.filename,
                "location": location(h), "section": h.section, "page_start": h.page_start, "page_end": h.page_end,
                "start": h.start, "end": h.end, "text": h.text, "parent_text": h.parent_text,
                "parent_page_start": h.parent_page_start, "parent_page_end": h.parent_page_end, "scores": h.scores}

    def typed(q: Query) -> str:
        try:
            question = " ".join(q.question.replace("\0", "").split())
            question.encode()
        except UnicodeEncodeError:
            raise HTTPException(422, "The question contains invalid characters") from None
        if not question:
            raise HTTPException(422, "The question is empty")
        return question

    def file_types(q: Query) -> list[str]:
        return ["." + t.lower().lstrip(".") for t in q.file_types]

    def ms(since: float) -> float:
        return round((time.perf_counter() - since) * 1000, 1)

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
        r = retriever.retrieve(who, typed(q), q.top_k, q.document_ids, file_types(q), q.mode, q.rerank)
        store.audit(who, "search", results=len(r.hits))
        return {"results": [source(h, n) for n, h in enumerate(r.hits, 1)], "timings_ms": r.timings_ms,
                "warnings": r.warnings}

    def previous(who: str, conversation_id: str | None):
        """Earlier turns, after checking that there is room for one more."""
        if not conversation_id or conversation_id == "new":
            return []
        try:
            if not conversations.check_room(who, conversation_id):
                raise HTTPException(404, "Conversation not found")
        except LimitError as e:
            raise HTTPException(409, str(e)) from None
        return conversations.recent(who, conversation_id, s.history_turns) if s.followups != "off" else []

    def save(who: str, q: Query, out: dict, version: int, related: list[str] = ()):
        """Keep the turn. A full or deleted conversation must not cost the user the answer."""
        try:
            target = q.conversation_id
            if target == "new":
                conversations.expire(s.conversation_days)
                target = conversations.create(who, shorten(out["question"], 80, placeholder="…") or out["question"][:80])
            stored = {k: v for k, v in out.items() if k not in ("debug", "conversation_id", "turn_id")}
            turn = conversations.add_turn(who, target, out["question"], out["standalone_question"], stored,
                                          list(dict.fromkeys(x["document_id"] for x in out["sources"] if x["used"])), version, related)
            if turn is None:
                raise LimitError("the conversation or a document it uses was deleted meanwhile")
            out["conversation_id"], out["turn_id"] = target, turn
        except ConversationError as e:
            out["issues"].append({"code": "not_saved", "message": f"This answer was not saved: {e}", "claim_ids": []})
            out["warnings"].append(out["issues"][-1]["message"])

    def reply(q: Query, out: dict) -> dict:
        out = Answer.model_validate(out).model_dump(exclude=None if q.debug else {"debug"})
        if q.format == "machine":
            return out
        view = human(out).model_dump()
        ids = {k: out[k] for k in ("request_id", "conversation_id", "turn_id")}
        return ids | {"human": view} | ({"machine": out} if q.format == "both" else {})

    def ready():
        if llm is None:
            raise HTTPException(503, "No answer model is configured. Set LLM_PROVIDER and LLM_MODEL, or use search.")

    def answer(who: str, q: Query, request_id: str, tell=lambda event, data: None) -> dict:
        """One question, one search, one answer. tell gets what there is to show meanwhile."""
        start, question = time.perf_counter(), typed(q)
        version, history = cache.version(who), previous(who, q.conversation_id)
        base = {"request_id": request_id, "question": question, "standalone_question": question}
        # An answer to a follow-up depends on the conversation, so only questions without one are looked up.
        key = None
        if s.cache and not history:
            key = cache.key(who, question, cache_parts | q.model_dump(include={"document_ids", "file_types", "top_k", "mode", "rerank"}))
            if not q.use_cache:
                cache.forget(who, key)  # the old answer must not come back, even if the new one is not kept
            elif not q.debug and (found := cache.get(who, key)):
                out = found | base | {"cached": True, "timings_ms": {"total": ms(start)}}
                store.audit(who, "ask", status=out["status"], model=llm.signature, cached=True)
                if q.conversation_id:
                    save(who, q, out, version)
                return reply(q, out)

        # Text of these may be in the completed question, so this turn goes when one of them goes.
        related = conversations.linked(who, q.conversation_id, s.history_turns) if history else []
        library = [{"id": d["id"], "filename": d["filename"]} for d in store.list(who) if d["chunk_count"]]
        before = time.perf_counter()
        u = understand(question, history, library, rewriter, s.followups)
        timings = {"understand": ms(before)}
        base |= {"standalone_question": u.standalone, "intent": u.intent, "assumption": u.assumption}
        fixed, offered = FIXED.get(u.intent), library[:3] if u.intent == "unclear" else []
        if u.intent == "summary" and not q.document_ids and not u.document_ids:
            if len(library) == 1:
                u = changed(u, document_ids=(library[0]["id"],), assumption=f"Summarising {library[0]['filename']}, your only document.")
                base["assumption"] = u.assumption
            elif library and not summary_topic(u.standalone):
                offered = library[:3]
                fixed = "needs_clarification", "Which document should I summarise? Give its name, or choose it in the list."
        if fixed:
            status, text = fixed
            out = Answer(status=status, answer=text, suggestions=to_summarise([d["filename"] for d in offered]), timings_ms=timings | {"total": ms(start)}, **base).model_dump()
            if q.conversation_id:
                save(who, q, out, version, [*related, *u.document_ids, *(d["id"] for d in offered)])
            return reply(q, out)

        r, budget, notes = gather(who, q, u, library)
        if (intent := reconsider(u, r.hits)) != u.intent:  # use more of the same search; there is never a second one
            base |= {"intent": intent, "intent_before_search": u.intent}
            u, budget = changed(u, intent=intent), room(intent)
            r.hits = r.hits if q.top_k else r.candidates[:settings_for(intent, s.top_k)]
        sources = select(r.hits, budget)
        if sources:
            tell("reading", {"passages": len(sources)})
        before = time.perf_counter()

        def write(text: str):
            timings.setdefault("first_text", ms(start))
            tell("text", {"text": text})
        a = generate(llm, question, sources, intent=u.intent, standalone=u.standalone, assumption=u.assumption, on_text=write)
        done = a.completion
        timings |= r.timings_ms | {"generation": ms(before), "total": ms(start)}
        issues = [Issue("search_degraded", w) for w in r.warnings + notes] + a.issues
        usage = {"input_tokens": done and done.input_tokens, "output_tokens": done and done.output_tokens}
        out = base | {
            "schema_version": SCHEMA_VERSION, "status": a.status, "finish_reason": a.finish if done else None, "answer": a.text,
            "claims": [asdict(c) for c in a.claims], "citations": a.citations, "missing": a.missing, "conflicts": a.conflicts,
            "suggestions": suggestions(u, a.status, sources, a.citations),
            "issues": [asdict(i) for i in issues], "warnings": [i.message for i in issues],
            "sources": [source(h, n, n in a.citations) for n, h in enumerate(sources, 1)], "model": llm.signature,
            "usage": usage, "timings_ms": timings, "cached": False, "conversation_id": None, "turn_id": None, "debug": None}
        store.audit(who, "ask", status=a.status, model=llm.signature, intent=u.intent, **usage)
        if key and not q.debug and cacheable(out):
            cache.put(who, key, out, version)
        if q.conversation_id:
            save(who, q, out, version, [*related, *u.document_ids])
        if q.debug:
            out["debug"] = {"query": u.standalone, "intent": u.intent, "rewritten_by": u.rewritten_by, "topic_changed": u.topic_changed,
                            "mode": q.mode, "system_prompt": prompts.system(u.intent), "prompt": a.prompt,
                            "raw_answer": done and done.text,
                            "candidates": [source(h, n, False) for n, h in enumerate(r.candidates, 1)]}
        return reply(q, out)

    @app.post("/api/ask", responses={200: {"description": "See /api/schemas/answer and /api/schemas/human-answer"}})
    def ask(who: Limited, q: Query, request: Request):
        ready()
        return answer(who, q, request.state.id)

    @app.post("/api/ask/stream", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}, "description":
              "Events: reading, text (a draft whose sources are not checked yet), then done with what /api/ask returns, or error"}})
    async def ask_stream(who: Limited, q: Query, request: Request):
        ready()
        typed(q)  # a bad question is refused before the stream starts
        loop, events = asyncio.get_running_loop(), asyncio.Queue()

        def tell(event: str, data: dict):
            with suppress(RuntimeError):  # the server is stopping
                loop.call_soon_threadsafe(events.put_nowait, (event, data))

        def work():  # goes on when the reader leaves, so that the answer is in the conversation when they come back
            rid = request.state.id
            try:
                tell("done", answer(who, q, rid, tell))
            except HTTPException as e:
                tell("error", trouble(e.status_code, str(e.detail), request_id=rid))
            except ProviderError as e:
                log.warning("provider error: %s", e)
                tell("error", trouble(502, f"The model provider failed. {e}", "/problems/provider-failed", rid))
            except Exception:
                log.exception("%s failed", rid)
                tell("error", trouble(500, "Something went wrong on the server. Try again.", "/problems/internal", rid))
            finally:
                with counting:
                    writing[who] -= 1

        async def sent():
            while True:
                try:
                    event, data = await asyncio.wait_for(events.get(), KEEP_ALIVE)
                except TimeoutError:
                    yield ": still working\n\n"
                    continue
                yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
                if event in ("done", "error"):
                    return
        with counting:
            if writing[who] >= EACH:
                raise HTTPException(429, f"{EACH} of your answers are still being written. Wait for one to finish.", {"Retry-After": "10"})
            writing[who] += 1
        writers.submit(work)
        return StreamingResponse(sent(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def room(intent: str) -> int:
        """How many tokens of passages may be sent."""
        return max(s.context_tokens, s.wide_context_tokens) if intent in ("list", "comparison", "summary") else s.context_tokens

    def gather(who: str, q: Query, u: Understood, library: list[dict]):
        """One search, directed by what was asked. Returns the hits, how much text may be sent, and notes for the user."""
        types, named = file_types(q), q.document_ids or list(u.document_ids)
        names = {d["id"]: d["filename"] for d in library}
        budget = room(u.intent)
        if u.intent == "summary" and len(named) == 1:
            name = names.get(named[0], "")
            if not name or types and Path(name).suffix.lower() not in types:
                return Retrieval([], []), budget, []
            if (found := retriever.whole(who, named[0], budget)) is not None:
                return found, budget, []
            if summary_topic(u.standalone):  # passages from across it could miss the topic
                return retriever.retrieve(who, u.standalone, q.top_k or WIDER["list"], named, types, q.mode, q.rerank), budget, []
            return retriever.spread(who, named[0], budget), budget, [
                "The document is too long to read whole, so this summary is based on passages from across it"]
        cover = named if u.intent == "comparison" and len(named) > 1 else []
        found = retriever.retrieve(who, u.standalone, q.top_k or settings_for(u.intent, s.top_k), named, types, q.mode, q.rerank,
                                   cover=cover)
        present = {h.document_id for h in select(found.hits, budget)}
        absent = [names[d] for d in cover if d in names and d not in present]
        return found, budget, [f"Nothing relevant was found in {', '.join(absent)}, so this comparison may be one-sided"] if absent else []

    # ---------- saved conversations ----------
    @app.get("/api/conversations")
    def list_conversations(who: User):
        return conversations.list(who)

    @app.get("/api/conversations/{conversation_id}")
    def get_conversation(who: User, conversation_id: str, format: Literal["machine", "human", "both"] = "both"):
        if not (found := conversations.get(who, conversation_id)):
            raise HTTPException(404, "Conversation not found")
        for turn in found["turns"]:
            stored = turn.pop("response")
            try:
                out = stored and Answer.model_validate(stored).model_dump(exclude={"debug"})
            except ValidationError:  # saved by a version this one cannot read: only this turn is lost
                out, turn["removed"] = None, "unreadable"
            turn["machine"] = out if format != "human" else None
            turn["human"] = human(out).model_dump() if out and format != "machine" else None
        return found

    @app.patch("/api/conversations/{conversation_id}")
    def rename_conversation(who: Limited, conversation_id: str, body: Title):
        try:
            if not conversations.rename(who, conversation_id, body.title):
                raise HTTPException(404, "Conversation not found")
            title = next(c["title"] for c in conversations.list(who) if c["id"] == conversation_id)
        except ConversationError as e:
            raise HTTPException(422, str(e)) from None
        return {"id": conversation_id, "title": title}

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    def delete_conversation(who: Limited, conversation_id: str):
        if not conversations.delete(who, conversation_id):
            raise HTTPException(404, "Conversation not found")
        cache.clear(who)  # the same answers may be kept there
        store.audit(who, "delete_conversation", conversation_id)

    @app.delete("/api/conversations", status_code=200)
    def delete_conversations(who: Limited):
        count = conversations.delete_all(who)
        cache.clear(who)
        store.audit(who, "delete_conversations", count=count)
        return {"deleted": count}

    # ---------- published schemas ----------
    @app.get("/api/schemas")
    def schemas():
        return {"schema_version": SCHEMA_VERSION, "schemas": {n: f"/api/schemas/{n}" for n in SCHEMAS}}

    @app.get("/api/schemas/{name}")
    def schema(name: str):
        if name not in SCHEMAS:
            raise HTTPException(404, "Schema not found")
        return published(name)

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
