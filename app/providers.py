"""Model providers over plain HTTPS. Adding one is usually a single line in PROVIDERS.

Most vendors speak the OpenAI wire format, so they share one adapter. Anthropic has its own.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from itertools import chain

import httpx

from app.config import ModelConfig
from app.interfaces import LLM, Completion, Embedder, ProviderError, Reranker

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Provider:
    base_url: str
    key_env: str
    roles: tuple[str, ...]
    key_required: bool = True
    wire: str = "openai"
    max_tokens_field: str = "max_tokens"
    dimensions_field: str = "dimensions"
    input_type: bool = False  # sends input_type=query|document


PROVIDERS: dict[str, Provider] = {
    "openai": Provider("https://api.openai.com/v1", "OPENAI_API_KEY", ("llm", "embedding"),
                       max_tokens_field="max_completion_tokens"),
    "anthropic": Provider("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", ("llm",), wire="anthropic"),
    "google": Provider("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY",
                       ("llm", "embedding")),
    "xai": Provider("https://api.x.ai/v1", "XAI_API_KEY", ("llm",)),
    "groq": Provider("https://api.groq.com/openai/v1", "GROQ_API_KEY", ("llm",)),
    "openrouter": Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", ("llm", "embedding", "rerank")),
    "voyage": Provider("https://ai.mongodb.com/v1", "VOYAGE_API_KEY", ("embedding",),
                       dimensions_field="output_dimension", input_type=True),
    # Local or self-hosted servers that speak the OpenAI format.
    "ollama": Provider("http://localhost:11434/v1", "OLLAMA_API_KEY", ("llm", "embedding"), key_required=False),
    "custom": Provider("", "CUSTOM_API_KEY", ("llm", "embedding", "rerank"), key_required=False),
}

RETRYABLE = {408, 409, 429, 500, 502, 503, 504, 529}
NO_STREAMING = {400, 404, 405, 415, 422}  # the server may accept the same request without "stream"
MAX_STREAM = 2_000_000  # bytes in one event, characters in one answer
STREAM_SECONDS = 300  # for one answer, so that a server that only sends signs of life is given up


class Http:
    def __init__(self, cfg: ModelConfig, client: httpx.Client | None = None, attempts: int = 3, sleep=time.sleep):
        self.cfg, self.attempts, self.sleep = cfg, attempts, sleep
        self.client = client or httpx.Client(timeout=httpx.Timeout(90, connect=10))

    def post(self, path: str, body: dict, headers: dict[str, str] | None = None) -> dict:
        return self._json(self._open(path, body, headers))

    def stream(self, path: str, body: dict, headers: dict[str, str] | None, on_event: Callable[[dict], None]) -> dict | None:
        """Passes on each event as it arrives. Returns the whole answer if the server ignored "stream"."""
        who = self.cfg.provider
        r = self._open(path, body, headers, stream=True)
        try:
            if "application/json" in r.headers.get("content-type", "").lower():
                r.read()
                return self._json(r)
            for raw in _events(self._in_time(r), who):
                if raw.strip() == "[DONE]":
                    break
                try:
                    event = json.loads(raw)
                except ValueError:
                    event = None
                if not isinstance(event, dict):
                    raise ProviderError(f"{who} sent a part of the answer that cannot be read")
                if event.get("error") or event.get("type") == "error":
                    raise ProviderError(f"{who} reported an error: {self._reason(event)}")
                if event.get("type") == "message_stop":
                    break
                on_event(event)
        except httpx.HTTPError as e:
            raise ProviderError(f"The connection to {who} broke before the answer was complete ({type(e).__name__})") from None
        finally:
            r.close()
        return None

    def _open(self, path: str, body: dict, headers: dict[str, str] | None, stream: bool = False) -> httpx.Response:
        """Sends the request, with retries, until a good response starts."""
        who = self.cfg.provider
        headers = headers if headers is not None else (
            {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {})
        for n in range(self.attempts):
            last = n == self.attempts - 1
            try:
                r = self.client.send(self.client.build_request("POST", self.cfg.base_url + path, json=body, headers=headers),
                                     stream=stream)
                if r.status_code < 300:
                    return r
                try:
                    r.read()
                finally:
                    r.close()
            except httpx.HTTPError as e:
                if last:
                    raise ProviderError(f"{who} could not be reached ({type(e).__name__})") from None
                self.sleep(2 ** n)
                continue
            if r.status_code not in RETRYABLE or last:
                error = ProviderError(f"{who} returned {r.status_code}: {self._reason(r)}")
                error.status = r.status_code
                raise error
            try:
                wait = float(r.headers.get("retry-after", ""))
            except ValueError:
                wait = 2 ** n
            log.warning("%s returned %s, retrying", who, r.status_code)
            self.sleep(min(max(wait, 0), 20))
        raise AssertionError("unreachable")

    def _in_time(self, r: httpx.Response) -> Iterator[bytes]:
        end = time.monotonic() + STREAM_SECONDS
        for chunk in r.iter_bytes():
            yield chunk
            if time.monotonic() > end:
                raise ProviderError(f"{self.cfg.provider} took longer than {STREAM_SECONDS} seconds to answer")

    def _json(self, r: httpx.Response) -> dict:
        try:
            data = r.json()
        except ValueError:
            raise ProviderError(f"{self.cfg.provider} returned a response that is not JSON") from None
        if not isinstance(data, dict) or data.get("error"):
            raise ProviderError(f"{self.cfg.provider} reported an error: {self._reason(r)}")
        return data

    def _reason(self, r: httpx.Response | dict) -> str:
        try:
            data = r if isinstance(r, dict) else r.json()
            data = data[0] if isinstance(data, list) else data
            err = data.get("error", data)
            text = err.get("message", "") if isinstance(err, dict) else str(err)
        except (ValueError, AttributeError, IndexError):
            text = ""
        text = str(text or "no details given")
        if self.cfg.api_key:
            text = text.replace(self.cfg.api_key, "[key]")
        return text[:300]


def _events(chunks: Iterable[bytes], who: str) -> Iterator[str]:
    """The data of each server-sent event. Splits bytes, so characters cut between chunks and U+2028 in JSON are safe."""
    rest, data, size, after_cr = b"", [], 0, False
    for chunk in chain(chunks, [b"\n\n"]):  # some servers leave out the last blank line
        if after_cr:
            chunk = chunk.removeprefix(b"\n")  # the second half of a \r\n
        after_cr = chunk.endswith(b"\r")
        *lines, rest = re.split(rb"\r\n|\n|\r", rest + chunk)
        for line in lines:
            name, _, value = line.partition(b":")
            if name == b"data":
                data.append(value.removeprefix(b" "))
                size += len(value)
            if size > MAX_STREAM:
                break
            if not line and data:
                yield b"\n".join(data).decode("utf-8", "replace")
                data, size = [], 0
        if size + len(rest) > MAX_STREAM:
            raise ProviderError(f"{who} sent a part of the answer that is too large")


@dataclass
class Piece:
    """What one event adds to an answer."""
    text: str = ""
    refusal: str = ""
    reason: str | None = None
    usage: dict | None = None


class Chat:
    """What both wire formats share. Each one builds the request and reads the replies."""
    path: str
    stream_fields: dict = {"stream": True}
    token_keys: tuple[str, str]

    def __init__(self, cfg: ModelConfig, **http):
        self.cfg, self.http, self.signature = cfg, Http(cfg, **http), f"{cfg.provider}/{cfg.model}"

    def complete(self, system: str, user: str) -> Completion:
        return self._read(self.http.post(self.path, self._body(system, user), self._headers()))

    def stream(self, system: str, user: str, on_text: Callable[[str], None]) -> Completion:
        """Like complete(), and calls on_text with each piece of the answer as it arrives."""
        body, who = self._body(system, user), self.cfg.provider
        texts, refusals, reason, usage, size = [], [], None, {}, 0

        def on_event(event: dict) -> None:
            nonlocal reason, size
            try:
                piece = self._piece(event)
                size += len(piece.text + piece.refusal)
                usage.update({k: v for k, v in (piece.usage or {}).items() if v is not None})
            except (KeyError, IndexError, TypeError, AttributeError):
                raise ProviderError(f"{who} returned an unexpected response") from None
            if size > MAX_STREAM:
                raise ProviderError(f"{who} sent an answer that is too large")
            reason = piece.reason or reason
            refusals.append(piece.refusal)
            if piece.text:
                texts.append(piece.text)
                on_text(piece.text)

        try:
            whole = self.http.stream(self.path, body | self.stream_fields, self._headers(), on_event)
        except ProviderError as e:
            if getattr(e, "status", None) not in NO_STREAMING:
                raise
            log.warning("%s refused to stream, asking for the whole answer", who)
            whole = self.http.post(self.path, body, self._headers())
        if whole is not None:
            done = self._read(whole)
        else:
            refusal = "".join(refusals)
            done = self._done("".join(texts) or refusal, "refusal" if refusal else reason or "missing", usage)
        if not texts:
            on_text(done.text)
        return done

    def _done(self, text: str, reason: str | None, usage: dict | None) -> Completion:
        return _completion(self.cfg, text, reason, usage, *self.token_keys)

    def _headers(self) -> dict[str, str] | None:
        return None

    def _body(self, system: str, user: str) -> dict:
        raise NotImplementedError

    def _read(self, data: dict) -> Completion:
        raise NotImplementedError

    def _piece(self, event: dict) -> Piece:
        raise NotImplementedError


class OpenAIChat(Chat):
    path = "/chat/completions"
    stream_fields = {"stream": True, "stream_options": {"include_usage": True}}
    token_keys = ("prompt_tokens", "completion_tokens")

    def _body(self, system: str, user: str) -> dict:
        body = {"model": self.cfg.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                PROVIDERS[self.cfg.provider].max_tokens_field: int(self.cfg.option("max_tokens", "4000"))}
        if t := self.cfg.option("temperature"):  # off by default: many reasoning models reject it
            body["temperature"] = float(t)
        return body

    def _read(self, data: dict) -> Completion:
        try:
            choice = data["choices"][0]
            refusal = choice["message"].get("refusal")
            text = choice["message"].get("content") or refusal or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"{self.cfg.provider} returned an unexpected response") from None
        reason = "refusal" if refusal or choice.get("finish_reason") == "content_filter" else choice.get("finish_reason")
        return self._done(text, reason, data.get("usage"))

    def _piece(self, event: dict) -> Piece:
        choice = (event.get("choices") or [{}])[0]  # the chunk with the usage has no choices
        delta, reason = choice.get("delta") or {}, choice.get("finish_reason")
        return Piece(delta.get("content") or "", delta.get("refusal") or "",
                     "refusal" if reason == "content_filter" else reason, event.get("usage"))


class AnthropicChat(Chat):
    path = "/messages"
    token_keys = ("input_tokens", "output_tokens")

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.cfg.api_key, "anthropic-version": "2023-06-01"}

    def _body(self, system: str, user: str) -> dict:
        body = {"model": self.cfg.model, "system": system, "messages": [{"role": "user", "content": user}],
                "max_tokens": int(self.cfg.option("max_tokens", "4000"))}
        if t := self.cfg.option("temperature"):
            body["temperature"] = float(t)
        return body

    def _read(self, data: dict) -> Completion:
        text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        return self._done(text, data.get("stop_reason"), data.get("usage"))

    def _piece(self, event: dict) -> Piece:
        kind, delta = event.get("type"), event.get("delta") or {}
        if kind == "message_start":
            return Piece(usage=event["message"].get("usage"))
        if kind == "content_block_delta" and delta.get("type") == "text_delta":
            return Piece(delta.get("text") or "")
        if kind == "message_delta":
            return Piece(reason=delta.get("stop_reason"), usage=event.get("usage"))
        return Piece()  # thinking, ping and event types added later


FINISH = {"stop": "stop", "end_turn": "stop", "stop_sequence": "stop", None: "stop", "length": "length",
          "max_tokens": "length", "model_context_window_exceeded": "length", "model_length": "length", "refusal": "refusal",
          "eos": "stop", "eos_token": "stop"}  # some self-hosted servers


def _completion(cfg, text, reason, usage, in_key, out_key) -> Completion:
    finish = FINISH.get(reason, "other")
    truncated = finish == "length"
    if not text.strip() and finish == "refusal":
        text = "The model declined to answer this question."
    if not text.strip():
        hint = "; raise LLM_MAX_TOKENS" if truncated else ""
        raise ProviderError(f"{cfg.provider} returned an empty answer{hint}")
    usage = usage or {}
    return Completion(text.strip(), usage.get(in_key), usage.get(out_key), truncated, finish)


class CloudEmbedder:
    def __init__(self, cfg: ModelConfig, **http):
        self.cfg, self.http, self.provider = cfg, Http(cfg, **http), PROVIDERS[cfg.provider]
        self.dimensions = cfg.option("dimensions")
        self.prefix = {"query": cfg.option("query_prefix"), "document": cfg.option("document_prefix")}
        self.batch = int(cfg.option("batch_size", "64"))
        server = cfg.base_url if cfg.base_url != self.provider.base_url else ""  # the same name elsewhere is another model
        self.signature = "|".join((cfg.provider, cfg.model, self.dimensions, self.prefix["document"]) + ((server,) if server else ()))

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        out: list[list[float]] = []
        for group in self._batches([self.prefix[kind] + t for t in texts]):
            body: dict = {"model": self.cfg.model, "input": group}
            if self.dimensions:
                body[self.provider.dimensions_field] = int(self.dimensions)
            if self.provider.input_type:
                body["input_type"] = kind
            data = self.http.post("/embeddings", body).get("data")
            try:
                # Order by index when it is given; some servers omit it or send 0 for every item.
                if sorted(d.get("index", -1) for d in data) == list(range(len(group))):
                    data = sorted(data, key=lambda d: d["index"])
                vectors = [[float(x) for x in d["embedding"]] for d in data]
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ProviderError(f"{self.cfg.provider} returned unexpected embeddings") from None
            if len(vectors) != len(group) or len({len(v) for v in vectors}) != 1 or not vectors[0]:
                raise ProviderError(f"{self.cfg.provider} returned the wrong number or size of embeddings")
            out += vectors
        return out

    def _batches(self, texts: list[str], max_chars: int = 200_000):
        group, size = [], 0
        for t in texts:
            if group and (len(group) >= self.batch or size + len(t) > max_chars):
                yield group
                group, size = [], 0
            group.append(t)
            size += len(t)
        if group:
            yield group


class CloudReranker:
    def __init__(self, cfg: ModelConfig, **http):
        self.cfg, self.http, self.signature = cfg, Http(cfg, **http), f"{cfg.provider}/{cfg.model}"

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        data = self.http.post("/rerank", {"model": self.cfg.model, "query": query, "documents": texts,
                                          "top_n": len(texts)})
        try:
            scores = {int(r["index"]): float(r["relevance_score"]) for r in data["results"]}
            return [scores[i] for i in range(len(texts))]
        except (KeyError, TypeError, ValueError):
            raise ProviderError(f"{self.cfg.provider} returned unexpected rerank results") from None


def make_rewriter(s) -> LLM | None:
    """The model that completes follow-ups. It gets one short try: the question as typed is a fair fallback."""
    cfg = s.rewrite or s.llm
    if cfg is None or s.followups != "auto":
        return None
    cfg = replace(cfg, options=(*(o for o in cfg.options if o[0] != "max_tokens"), ("max_tokens", cfg.option("max_tokens", "1000")
                                                                               if s.rewrite else "1000")))
    return make_llm(cfg, client=httpx.Client(timeout=httpx.Timeout(4, connect=2)), attempts=1)


def make_llm(cfg: ModelConfig | None, **http) -> LLM | None:
    if cfg is None:
        return None
    return (AnthropicChat if PROVIDERS[cfg.provider].wire == "anthropic" else OpenAIChat)(cfg, **http)


def make_embedder(cfg: ModelConfig | None, **http) -> Embedder | None:
    return CloudEmbedder(cfg, **http) if cfg else None


def make_reranker(cfg: ModelConfig | None, **http) -> Reranker | None:
    return CloudReranker(cfg, **http) if cfg else None
