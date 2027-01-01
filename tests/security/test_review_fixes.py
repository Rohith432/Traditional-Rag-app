"""Faults found by the independent review in the API, settings and evaluation. See docs/REVIEW.md."""
import socket
import threading
import time

import pytest
import uvicorn

from app.api.main import create_app
from app.config import ConfigError, Settings, load_settings
from eval.run import states
from tests.conftest import ALICE


@pytest.fixture
def port(tmp_path):
    app = create_app(Settings(users={ALICE: "alice"}, data_dir=tmp_path, max_upload_mb=1))
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    yield server.servers[0].sockets[0].getsockname()[1]
    server.should_exit = True


def raw(port, headers, body=b""):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(b"POST /api/documents HTTP/1.1\r\nHost: x\r\n" + headers + b"\r\n\r\n" + body)
        return s.recv(4096).split(b"\r\n")[0]


@pytest.mark.parametrize("key", [b"", f"Authorization: Bearer {ALICE}\r\n".encode()])
def test_chunked_upload_cannot_hide_its_size(port, key):
    for extra in (b"Transfer-Encoding: chunked", b"Content-Length: 100\r\nTransfer-Encoding: chunked"):
        assert b" 4" in raw(port, key + extra, b"5\r\nhello\r\n")


def test_key_is_checked_before_the_body_is_sent(port):
    assert b"401" in raw(port, b"Content-Length: 900000")


def test_size_is_refused_before_the_body_is_sent(port):
    assert b"413" in raw(port, f"Authorization: Bearer {ALICE}\r\nContent-Length: 90000000".encode())


def test_invalid_characters_in_a_question(api):
    r = api.call("POST", "/search", content=b'{"question": "\\ud800"}')
    assert r.status_code == 422


@pytest.mark.parametrize("name,value", [("CANDIDATES", "5000"), ("MIN_SIMILARITY", "5"), ("MIN_SIMILARITY", "nan"),
                                        ("LLM_TEMPERATURE", "abc"), ("LLM_MAX_TOKENS", "0"), ("CONTEXT_TOKENS", "10")])
def test_settings_that_cannot_work_are_refused(name, value):
    with pytest.raises(ConfigError, match=name):
        load_settings({"RAG_AUTH": "off", "LLM_PROVIDER": "ollama", "LLM_MODEL": "m", name: value})


def test_spaces_around_access_keys_are_ignored():
    assert load_settings({"RAG_API_KEYS": "ann: 0123456789abcdef , bob:fedcba9876543210"}).users == {
        "0123456789abcdef": "ann", "fedcba9876543210": "bob"}


def test_same_model_name_on_two_servers_is_two_models():
    from app.providers import make_embedder
    sig = lambda url: make_embedder(load_settings({"RAG_AUTH": "off", "EMBEDDING_PROVIDER": "custom", "EMBEDDING_MODEL": "m",
                                                   "EMBEDDING_BASE_URL": url}).embedding).signature
    assert sig("http://a/v1") != sig("http://b/v1")


def test_expected_figures_match_whole_numbers():
    assert states("It is 24 days.", "24") and states("2,000 rupees", "2,000") and states("48.2 crore", "48.2")
    assert not states("240 days, or 2024", "24") and not states("24.5 days", "24")
