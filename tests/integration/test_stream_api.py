"""Answers in pieces, the second look after the search, and questions to ask next, through the API."""
import json
import threading
import time

import jsonschema
import pytest

from app.interfaces import Completion, ProviderError

POLICY = "# Notice\nThe notice period is 60 days.\n\n# Probation\nDuring probation the notice period is 30 days."
LISTS = "# Identity\n" + "\n".join(f"- accepted paper {w}" for w in ("passport", "licence", "voter card"))


@pytest.fixture
def ready(api):
    api.add("policy.md", POLICY)
    api.llm.reply = "The notice period is 60 days [1].\nMISSING: who signs"
    api.llm.gate = None

    def stream(system, user, on_text):
        api.llm.calls.append((system, user))
        for i in range(0, len(api.llm.reply), 5):
            on_text(api.llm.reply[i:i + 5])
            if api.llm.broken and i > 9:
                raise ProviderError("llm down")
        if api.llm.gate:
            api.llm.gate.wait(10)
        return Completion(api.llm.reply, 100, 10)
    api.llm.stream = stream
    return api


def events(text):
    out = []
    for part in text.split("\n\n"):
        if part and not part.startswith(":"):
            name, data = part.split("\n")
            out.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


def stream(api, question, **kw):
    r = api.call("POST", "/ask/stream", json={"question": question} | kw)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream"), r.text
    return events(r.text)


def test_the_draft_comes_first_and_the_checked_answer_last(ready):
    found = stream(ready, "What is the notice period?", format="both", conversation_id="new")
    names = [n for n, _ in found]
    assert names[0] == "reading" and names[-1] == "done" and set(names[1:-1]) == {"text"} and len(names) > 5
    assert "".join(d["text"] for n, d in found if n == "text").strip() == "The notice period is 60 days [1]."
    done = found[-1][1]
    assert done["machine"]["missing"] == ["who signs"] and done["machine"]["timings_ms"]["first_text"] >= 0
    jsonschema.Draft202012Validator(ready.client.get("/api/schemas/answer").json()).validate(done["machine"])
    saved = ready.call("GET", f"/conversations/{done['conversation_id']}").json()
    assert saved["turns"][0]["machine"]["answer"] == done["machine"]["answer"]


def test_a_saved_answer_has_no_draft(ready):
    ready.llm.reply = "The notice period is 60 days [1]."
    stream(ready, "What is the notice period?")
    assert [n for n, _ in stream(ready, "What is the notice period?")] == ["done"]
    assert [n for n, _ in stream(ready, "hello")] == ["done"]


def test_a_model_without_streaming_answers_at_once(api):
    api.add("policy.md", POLICY)
    assert [n for n, _ in stream(api, "What is the notice period?")] == ["reading", "done"]


def test_errors(ready, make_api):
    ready.llm.broken = True
    name, data = stream(ready, "What is the notice period?")[-1]
    assert name == "error" and data["status"] == 502 and "llm down" in data["detail"]
    name, data = stream(ready, "What is the notice period?", conversation_id="gone")[-1]
    assert name == "error" and data["status"] == 404
    assert ready.call("POST", "/ask/stream", json={"question": "  "}).status_code == 422
    assert ready.call("POST", "/ask/stream", "wrong", json={"question": "x"}).status_code == 401


def test_the_answer_is_saved_when_the_reader_leaves(ready):
    """The server finishes what was asked, as it does without streaming."""
    ready.llm.gate = threading.Event()
    result = []
    t = threading.Thread(target=lambda: result.append(stream(ready, "What is the notice period?", conversation_id="new")))
    t.start()
    time.sleep(0.3)
    assert ready.call("GET", "/health").status_code == 200  # a waiting reader does not hold up others
    ready.llm.gate.set()
    t.join(10)
    assert result and ready.call("GET", "/conversations").json()[0]["turns"] == 1


def test_the_passages_change_the_intent_without_a_second_search(ready):
    ready.add("ids.md", LISTS)
    ready.llm.reply = "Passport [1]."
    r = ready.ask("What identity papers work?", debug=True).json()
    assert r["intent"] == "list" and r["intent_before_search"] == "fact" and "one bullet" in r["debug"]["system_prompt"]
    assert len(ready.llm.calls) == 1
    r = ready.ask("What is the notice period?").json()
    assert r["intent"] == "fact" and r["intent_before_search"] == ""


def test_questions_to_ask_next(ready):
    both = ready.ask("summarise", format="both").json()  # one document: it is summarised
    assert both["machine"]["status"] != "needs_clarification"
    ready.add("ids.md", LISTS)
    both = ready.ask("summarise", format="both").json()
    assert sorted(both["human"]["try_asking"]) == ["Summarise ids.md", "Summarise policy.md"] == sorted(both["machine"]["suggestions"])
    assert "You could ask:" in both["human"]["plain_text"]
    r = ready.ask(both["human"]["try_asking"][0]).json()
    assert r["intent"] == "summary" and len({s["document_id"] for s in r["sources"]}) == 1
    ready.llm.reply = "NOT_IN_DOCUMENTS"
    r = ready.ask("What is the probation allowance?").json()
    assert r["status"] == "not_found" and 'What does policy.md say about "Probation"?' in r["suggestions"]


def test_a_suggestion_goes_with_the_document_it_names(ready):
    other = ready.add("ids.md", LISTS)
    turn = ready.ask("summarise", conversation_id="new").json()
    ready.call("DELETE", f"/documents/{other['id']}")
    saved = ready.call("GET", f"/conversations/{turn['conversation_id']}").json()
    assert "ids.md" not in json.dumps(saved)
