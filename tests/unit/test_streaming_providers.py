import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from app import providers
from app.interfaces import ProviderError
from app.providers import PROVIDERS, make_llm
from tests.unit.test_providers import CHAT, KEY, configure, server

OPENAI_LIKE = [n for n, p in PROVIDERS.items() if "llm" in p.roles and p.wire == "openai"]


class Body(httpx.SyncByteStream):
    """Sends the given chunks, raises if one is an error, and remembers being closed."""
    def __init__(self, *chunks):
        self.chunks, self.closed = chunks, False

    def __iter__(self):
        for c in self.chunks:
            if isinstance(c, Exception):
                raise c
            yield c

    def close(self):
        self.closed = True


def sse(*events, done=True):
    return b"".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n" for e in events) + (
        b"data: [DONE]\n\n" if done else b"")


def reply(*chunks):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body(*chunks))


def delta(finish=None, **fields):
    return {"choices": [{"index": 0, "delta": fields, "finish_reason": finish}]}


USAGE = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}}
START = {"type": "message_start", "message": {"content": [], "usage": {"input_tokens": 7, "output_tokens": 1}}}


def block(**fields):
    return {"type": "content_block_delta", "index": 0, "delta": fields}


def end(reason="end_turn"):
    return {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 2}}


def run(*replies, provider="openrouter"):
    seen, http = server(*replies)
    pieces = []
    return make_llm(configure("LLM", provider), **http).stream("sys", "user", pieces.append), pieces, seen


@pytest.mark.parametrize("name", OPENAI_LIKE)
def test_openai_style_stream(name):
    done, pieces, seen = run(reply(sse(delta(role="assistant", content=""), delta(content="Hel"), delta(content="lo "),
                                       delta("stop"), USAGE)), provider=name)
    assert pieces == ["Hel", "lo "]
    assert (done.text, done.input_tokens, done.output_tokens, done.finish, done.truncated) == ("Hello", 7, 2, "stop", False)
    plain, plain_http = server(CHAT)
    make_llm(configure("LLM", name), **plain_http).complete("sys", "user")
    assert json.loads(seen[0].content) == json.loads(plain[0].content) | {
        "stream": True, "stream_options": {"include_usage": True}}
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"


def test_anthropic_stream():
    done, pieces, seen = run(reply(b"event: message_start\n" + sse(
        START, {"type": "ping"}, block(type="thinking_delta", thinking="hmm"), block(type="signature_delta", signature="x"),
        block(type="text_delta", text="Hel"), block(type="text_delta", text="lo"), {"type": "new_kind"}, end(),
        {"type": "message_stop"}, done=False)), provider="anthropic")
    assert pieces == ["Hel", "lo"]
    assert (done.text, done.input_tokens, done.output_tokens, done.finish) == ("Hello", 7, 2, "stop")
    body = json.loads(seen[0].content)
    assert body["stream"] is True and "stream_options" not in body and seen[0].headers["x-api-key"] == KEY


def test_reasoning_and_null_content_are_ignored():
    done, pieces, _ = run(reply(sse(delta(content=None, reasoning="a"), delta(reasoning_content="b"), delta("stop", content="hi"))))
    assert pieces == ["hi"] and done.text == "hi"


def test_refusal_is_collected_and_shown_once():
    done, pieces, _ = run(reply(sse(delta(refusal="I can"), delta(refusal="not."), delta("stop"))))
    assert pieces == ["I cannot."] and (done.text, done.finish) == ("I cannot.", "refusal")


@pytest.mark.parametrize("reason,finish", [("stop", "stop"), ("length", "length"), ("content_filter", "refusal"),
                                           ("something_new", "other"), (None, "other")])
def test_finish_reasons(reason, finish):
    done, _, _ = run(reply(sse(delta(content="hi"), delta(reason))))
    assert done.finish == finish and done.truncated == (finish == "length")


@pytest.mark.parametrize("reason,finish", [("max_tokens", "length"), ("refusal", "refusal"), (None, "other")])
def test_anthropic_finish_reasons(reason, finish):
    done, _, _ = run(reply(sse(START, block(type="text_delta", text="hi"), end(reason), done=False)), provider="anthropic")
    assert done.finish == finish


@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
@pytest.mark.parametrize("size", [1, 2, 7, 10_000])
def test_any_line_ending_and_any_cut(newline, size):
    text = "é 漢 🙂 \u2028 \u0085 \x0b"
    first = json.dumps(delta(content=text), ensure_ascii=False).replace('"choices":', '"choices":\ndata:').encode()
    raw = (b": keep-alive\n\nevent: x\nid: 1\ndata: " + first + b"\n\n" + sse(delta("stop", content="end"))).replace(b"\n", newline)
    done, pieces, _ = run(reply(*(raw[i:i + size] for i in range(0, len(raw), size))))
    assert pieces == [text, "end"] and done.finish == "stop"


def test_last_event_without_a_blank_line_counts():
    done, _, _ = run(reply(sse(delta("stop", content="hi"), done=False).rstrip()))
    assert (done.text, done.finish) == ("hi", "stop")


def test_retries_until_a_good_response_starts():
    waits = []
    seen, http = server(httpx.Response(429, headers={"retry-after": "3"}), httpx.ConnectError("x"), reply(sse(delta("stop", content="hi"))))
    done = make_llm(configure("LLM", "openai"), **http | {"sleep": waits.append}).stream("s", "u", lambda t: None)
    assert done.text == "hi" and len(seen) == 3 and waits == [3, 2]


def test_gives_up_after_the_last_attempt():
    seen, http = server(httpx.Response(503))
    with pytest.raises(ProviderError, match="503"):
        make_llm(configure("LLM", "openai"), **http).stream("s", "u", lambda t: None)
    assert len(seen) == 3


@pytest.mark.parametrize("bad,message", [
    (httpx.ReadError("x"), "broke before the answer was complete"),
    (httpx.ReadTimeout("x"), "broke before the answer was complete"),
    (sse({"error": {"message": f"Overloaded {KEY}"}}), r"Overloaded \[key\]"),
    (sse({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}), "Overloaded"),
    (b"data: {oops\n\n", "cannot be read"),
    (b"data: [1]\n\n", "cannot be read"),
    (sse({"choices": ["x"]}), "unexpected response"),
    (sse(delta(content=["x"])), "unexpected response"),
])
def test_failures_after_the_start_are_clear_and_not_retried(bad, message):
    r = reply(sse(delta(content="hi"), done=False), bad)
    body = r.stream
    seen, http = server(r)
    pieces = []
    with pytest.raises(ProviderError, match=message) as e:
        make_llm(configure("LLM", "openai"), **http).stream("s", "u", pieces.append)
    assert pieces == ["hi"] and len(seen) == 1 and body.closed and KEY not in str(e.value)


def test_empty_stream_is_an_error():
    with pytest.raises(ProviderError, match="empty answer"):
        run(reply(sse(delta("stop"))))


def test_server_that_ignores_stream():
    done, pieces, seen = run(CHAT)
    assert pieces == ["hi"] and (done.text, done.input_tokens, done.finish) == ("hi", 7, "stop") and len(seen) == 1


@pytest.mark.parametrize("status", [400, 404, 405, 415, 422])
def test_falls_back_when_streaming_is_refused(status):
    done, pieces, seen = run(httpx.Response(status, json={"error": {"message": "no stream"}}), CHAT)
    assert pieces == ["hi"] and done.text == "hi" and len(seen) == 2
    assert "stream" not in json.loads(seen[1].content) and "stream_options" not in json.loads(seen[1].content)


@pytest.mark.parametrize("status,requests", [(400, 2), (401, 1)])
def test_refusals_that_stay_are_reported(status, requests):
    seen, http = server(httpx.Response(status, json={"error": {"message": f"Bad {KEY}"}}))
    with pytest.raises(ProviderError, match=str(status)) as e:
        make_llm(configure("LLM", "openai"), **http).stream("s", "u", lambda t: None)
    assert len(seen) == requests and KEY not in str(e.value)


def test_closes_the_response_when_on_text_fails():
    def fail(text):
        raise RuntimeError("client left")
    r = reply(sse(delta(content="hi"), delta(content="more")))
    body = r.stream
    _, http = server(r)
    with pytest.raises(RuntimeError, match="client left"):
        make_llm(configure("LLM", "openai"), **http).stream("s", "u", fail)
    assert body.closed


@pytest.mark.parametrize("chunks", [
    [sse(delta(content="x" * 300))],                      # one event in one chunk
    [b"data: "] + [b"x" * 50] * 10,                       # a line that never ends
    [b"data: " + b"x" * 50 + b"\n"] * 10,                 # an event that never ends
    [sse(delta(content="x" * 50), done=False)] * 10,      # many small events
])
def test_size_is_bounded(monkeypatch, chunks):
    monkeypatch.setattr(providers, "MAX_STREAM", 200)
    r = reply(*chunks)
    body = r.stream
    _, http = server(r)
    with pytest.raises(ProviderError, match="too large"):
        make_llm(configure("LLM", "openai"), **http).stream("s", "u", lambda t: None)
    assert body.closed


def test_text_arrives_before_the_answer_ends():
    got_first, ended = threading.Event(), []

    class Slow(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            self.send(sse(delta(content="one"), done=False))
            ended.append(got_first.wait(5))  # the rest is sent only once the client has the first piece
            time.sleep(0.05)
            self.send(sse(delta("stop", content=" two")))
            self.send(b"")

        def send(self, data):
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        def log_message(self, *args):
            pass

    web = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        cfg = configure("LLM", "custom", LLM_BASE_URL=f"http://127.0.0.1:{web.server_port}/v1")
        with httpx.Client(trust_env=False) as client:
            done = make_llm(cfg, client=client).stream("s", "u", lambda t: got_first.set())
    finally:
        web.shutdown()
        web.server_close()
    assert ended == [True] and done.text == "one two"


def test_a_stream_of_nothing_but_pings_is_given_up(monkeypatch):
    monkeypatch.setattr(providers, "STREAM_SECONDS", -1)
    _, http = server(reply(b": ping\n\n", b": ping\n\n"))
    with pytest.raises(ProviderError, match="took longer"):
        make_llm(configure("LLM", "openai"), **http).stream("s", "u", lambda t: None)
