"""Model providers over plain HTTPS. Adding one is usually a single line in PROVIDERS.

Most vendors speak the OpenAI wire format, so they share one adapter. Anthropic has its own.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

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


class Http:
    def __init__(self, cfg: ModelConfig, client: httpx.Client | None = None, attempts: int = 3, sleep=time.sleep):
        self.cfg, self.attempts, self.sleep = cfg, attempts, sleep
        self.client = client or httpx.Client(timeout=httpx.Timeout(90, connect=10))

    def post(self, path: str, body: dict, headers: dict[str, str] | None = None) -> dict:
        who = self.cfg.provider
        headers = headers if headers is not None else (
            {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {})
        for n in range(self.attempts):
            last = n == self.attempts - 1
            try:
                r = self.client.post(self.cfg.base_url + path, json=body, headers=headers)
            except httpx.HTTPError as e:
                if last:
                    raise ProviderError(f"{who} could not be reached ({type(e).__name__})") from None
                self.sleep(2 ** n)
                continue
            if r.status_code < 300:
                try:
                    data = r.json()
                except ValueError:
                    raise ProviderError(f"{who} returned a response that is not JSON") from None
                if not isinstance(data, dict) or data.get("error"):
                    raise ProviderError(f"{who} reported an error: {self._reason(r)}")
                return data
            if r.status_code not in RETRYABLE or last:
                raise ProviderError(f"{who} returned {r.status_code}: {self._reason(r)}")
            try:
                wait = float(r.headers.get("retry-after", ""))
            except ValueError:
                wait = 2 ** n
            log.warning("%s returned %s, retrying", who, r.status_code)
            self.sleep(min(max(wait, 0), 20))
        raise AssertionError("unreachable")

    def _reason(self, r: httpx.Response) -> str:
        try:
            data = r.json()
            data = data[0] if isinstance(data, list) else data
            err = data.get("error", data)
            text = err.get("message", "") if isinstance(err, dict) else str(err)
        except (ValueError, AttributeError, IndexError):
            text = ""
        text = str(text or "no details given")
        if self.cfg.api_key:
            text = text.replace(self.cfg.api_key, "[key]")
        return text[:300]


class OpenAIChat:
    def __init__(self, cfg: ModelConfig, **http):
        self.cfg, self.http, self.signature = cfg, Http(cfg, **http), f"{cfg.provider}/{cfg.model}"

    def complete(self, system: str, user: str) -> Completion:
        body = {"model": self.cfg.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                PROVIDERS[self.cfg.provider].max_tokens_field: int(self.cfg.option("max_tokens", "4000"))}
        if t := self.cfg.option("temperature"):  # off by default: many reasoning models reject it
            body["temperature"] = float(t)
        data = self.http.post("/chat/completions", body)
        try:
            choice = data["choices"][0]
            refusal = choice["message"].get("refusal")
            text = choice["message"].get("content") or refusal or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"{self.cfg.provider} returned an unexpected response") from None
        reason = "refusal" if refusal or choice.get("finish_reason") == "content_filter" else choice.get("finish_reason")
        return _completion(self.cfg, text, reason,
                           data.get("usage"), "prompt_tokens", "completion_tokens")


class AnthropicChat:
    def __init__(self, cfg: ModelConfig, **http):
        self.cfg, self.http, self.signature = cfg, Http(cfg, **http), f"{cfg.provider}/{cfg.model}"

    def complete(self, system: str, user: str) -> Completion:
        body = {"model": self.cfg.model, "system": system, "messages": [{"role": "user", "content": user}],
                "max_tokens": int(self.cfg.option("max_tokens", "4000"))}
        if t := self.cfg.option("temperature"):
            body["temperature"] = float(t)
        data = self.http.post("/messages", body,
                              {"x-api-key": self.cfg.api_key, "anthropic-version": "2023-06-01"})
        text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        return _completion(self.cfg, text, data.get("stop_reason"),
                           data.get("usage"), "input_tokens", "output_tokens")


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
