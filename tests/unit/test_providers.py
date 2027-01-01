import json

import httpx
import pytest

from app.config import ConfigError, load_settings
from app.interfaces import ProviderError
from app.providers import PROVIDERS, make_embedder, make_llm, make_reranker

KEY = "sk-very-secret-key-123456"


def configure(role, provider, **extra):
    env = {"RAG_AUTH": "off", f"{role}_PROVIDER": provider, f"{role}_MODEL": "some-model", f"{role}_API_KEY": KEY,
           f"{role}_BASE_URL": "http://server/v1" if provider == "custom" else ""} | extra
    return getattr(load_settings(env), role.lower())


def server(*replies):
    """Replays replies in order and records requests."""
    seen, queue = [], list(replies)

    def handle(request):
        seen.append(request)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)
    return seen, dict(client=httpx.Client(transport=httpx.MockTransport(handle)), sleep=lambda s: None)


CHAT = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2}}


@pytest.mark.parametrize("name", [n for n, p in PROVIDERS.items() if "llm" in p.roles and p.wire == "openai"])
def test_openai_style_chat(name):
    seen, http = server(CHAT)
    done = make_llm(configure("LLM", name), **http).complete("sys", "user")
    body = json.loads(seen[0].content)
    assert (done.text, done.input_tokens, done.output_tokens) == ("hi", 7, 2)
    assert str(seen[0].url).endswith("/chat/completions")
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert ("max_completion_tokens" in body) == (name == "openai")
    assert "temperature" not in body


def test_anthropic_chat():
    seen, http = server({"content": [{"type": "thinking", "thinking": "x"}, {"type": "text", "text": "hi"}],
                         "stop_reason": "end_turn", "usage": {"input_tokens": 7, "output_tokens": 2}})
    done = make_llm(configure("LLM", "anthropic"), **http).complete("sys", "user")
    body = json.loads(seen[0].content)
    assert done.text == "hi" and done.input_tokens == 7
    assert body["system"] == "sys" and seen[0].headers["x-api-key"] == KEY
    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages"


def test_embeddings_batch_restore_order_and_send_options():
    def reply(request):
        n = len(json.loads(request.content)["input"])
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [i, 1]} for i in reversed(range(n))]})
    seen = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: seen.append(r) or reply(r)))
    e = make_embedder(configure("EMBEDDING", "voyage", EMBEDDING_DIMENSIONS="256", EMBEDDING_BATCH_SIZE="2"), client=client)
    assert e.embed(["a", "b", "c"], "query") == [[0, 1], [1, 1], [0, 1]]
    assert json.loads(seen[0].content) == {"model": "some-model", "input": ["a", "b"], "output_dimension": 256,
                                           "input_type": "query"}


def test_embeddings_accept_servers_that_send_index_zero_for_all():
    _, http = server({"data": [{"index": 0, "embedding": [1]}, {"index": 0, "embedding": [2]}]})
    assert make_embedder(configure("EMBEDDING", "google"), **http).embed(["a", "b"], "document") == [[1], [2]]


@pytest.mark.parametrize("data", [[], [{"index": 0}], None, [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [1, 2]}]])
def test_bad_embeddings_are_rejected(data):
    _, http = server({"data": data})
    with pytest.raises(ProviderError):
        make_embedder(configure("EMBEDDING", "openai"), **http).embed(["a", "b"], "document")


def test_signature_changes_when_vectors_stop_being_comparable():
    sigs = {make_embedder(configure("EMBEDDING", p, **x)).signature for p, x in
            [("openai", {}), ("google", {}), ("openai", {"EMBEDDING_DIMENSIONS": "256"})]}
    assert len(sigs) == 3


def test_rerank_returns_scores_in_input_order():
    _, http = server({"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]})
    assert make_reranker(configure("RERANK", "openrouter"), **http).rerank("q", ["a", "b"]) == [0.1, 0.9]


def test_retries_transient_errors_then_succeeds():
    seen, http = server(httpx.Response(429, headers={"retry-after": "1"}), httpx.ConnectError("x"), CHAT)
    assert make_llm(configure("LLM", "openai"), **http).complete("s", "u").text == "hi"
    assert len(seen) == 3


def test_bad_key_is_not_retried_and_never_leaks():
    seen, http = server(httpx.Response(401, json={"error": {"message": f"Bad key {KEY}"}}))
    with pytest.raises(ProviderError) as e:
        make_llm(configure("LLM", "openai"), **http).complete("s", "u")
    assert len(seen) == 1 and KEY not in str(e.value) and "401" in str(e.value)


@pytest.mark.parametrize("reply", [{"choices": []}, {"choices": [{"message": {"content": None}, "finish_reason": "length"}]},
                                   httpx.Response(200, text="<html>"), {"error": {"message": "no"}}])
def test_malformed_answers_become_clear_errors(reply):
    _, http = server(reply)
    with pytest.raises(ProviderError):
        make_llm(configure("LLM", "openrouter"), **http).complete("s", "u")


@pytest.mark.parametrize("env,message", [
    ({}, "RAG_API_KEYS"),
    ({"RAG_API_KEYS": "a:short"}, "16"),
    ({"RAG_AUTH": "off", "LLM_PROVIDER": "nope", "LLM_MODEL": "m"}, "Unknown"),
    ({"RAG_AUTH": "off", "LLM_PROVIDER": "openai"}, "both"),
    ({"RAG_AUTH": "off", "LLM_PROVIDER": "openai", "LLM_MODEL": "m"}, "OPENAI_API_KEY"),
    ({"RAG_AUTH": "off", "EMBEDDING_PROVIDER": "anthropic", "EMBEDDING_MODEL": "m", "ANTHROPIC_API_KEY": "k"}, "cannot be used"),
    ({"RAG_AUTH": "off", "LLM_PROVIDER": "custom", "LLM_MODEL": "m"}, "BASE_URL"),
    ({"RAG_AUTH": "off", "TOP_K": "many"}, "numeric"),
])
def test_bad_configuration_is_explained(env, message):
    with pytest.raises(ConfigError, match=message):
        load_settings(env)


def test_keys_are_hidden_when_settings_are_printed():
    s = load_settings({"RAG_API_KEYS": "a:0123456789abcdefgh", "LLM_PROVIDER": "xai", "LLM_MODEL": "m", "XAI_API_KEY": KEY})
    assert KEY not in repr(s) and "0123456789abcdefgh" not in repr(s)


def test_local_server_needs_no_key():
    seen, http = server(CHAT)
    cfg = load_settings({"RAG_AUTH": "off", "LLM_PROVIDER": "ollama", "LLM_MODEL": "m"}).llm
    make_llm(cfg, **http).complete("s", "u")
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize("reason,finish", [("stop", "stop"), ("length", "length"), ("eos", "stop"), ("content_filter", "refusal"),
                                           ("something_new", "other"), (None, "stop")])
def test_finish_reasons(reason, finish):
    _, http = server({"choices": [{"message": {"content": "hi"}, "finish_reason": reason}]})
    assert make_llm(configure("LLM", "openrouter"), **http).complete("s", "u").finish == finish


def test_a_full_context_window_counts_as_cut_off():
    _, http = server({"content": [{"type": "text", "text": "hi"}], "stop_reason": "model_context_window_exceeded"})
    done = make_llm(configure("LLM", "anthropic"), **http).complete("s", "u")
    assert done.finish == "length" and done.truncated
