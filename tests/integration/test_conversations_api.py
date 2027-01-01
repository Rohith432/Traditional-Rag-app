"""Follow-ups, intent, caching, saved conversations and the two answer forms, through the API."""
import jsonschema
import pytest

from tests.conftest import BOB

POLICY = "# Notice\nThe notice period is 60 days.\n\n# Probation\nDuring probation the notice period is 30 days."


@pytest.fixture
def ready(api):
    api.add("policy.md", POLICY)
    api.llm.reply = "The notice period is 60 days [1]."
    return api


def test_default_answer_is_for_programs_and_matches_its_schema(ready):
    r = ready.ask("What is the notice period?").json()
    schema = ready.client.get("/api/schemas/answer").json()
    assert schema["$schema"].endswith("2020-12/schema")
    jsonschema.Draft202012Validator(schema).validate(r)
    c = r["claims"][0]
    assert r["answer"][c["start"]:c["end"]] == c["text"] and c["source_numbers"] == [1] and c["check"] == "passed"
    assert r["status"] == "answered" and r["finish_reason"] == "stop" and r["request_id"] and r["conversation_id"] is None
    assert r["sources"][0]["used"] and not any(s["used"] for s in r["sources"][1:]) and "debug" not in r


def test_human_form_comes_from_the_same_answer(ready):
    ready.llm.reply = "It is **60 days** [1].\n\n1. Tell your manager [1].\n2. Return the badge [1].\n\nMISSING: Who signs the form"
    both = ready.ask("What is the notice period?", format="both").json()
    jsonschema.Draft202012Validator(ready.client.get("/api/schemas/human-answer").json()).validate(both["human"])
    h = both["human"]
    assert [b["type"] for b in h["answer"]] == ["paragraph", "steps"] and h["missing"] == ["Who signs the form"]
    assert both["machine"]["status"] == h["status"] == "partial" and "MISSING" not in both["machine"]["answer"]
    assert h["sources"][0]["filename"] == "policy.md" and "1. Tell your manager [1]." in h["plain_text"]
    assert "machine" not in ready.ask("What is the notice period?", format="human").json()


def test_follow_up_is_completed_then_searched_once(ready):
    first = ready.ask("What is the notice period?", conversation_id="new").json()
    calls = len(ready.llm.calls)
    replies = iter(['{"topic_changed": false, "question": "What is the notice period during probation?"}',
                    "It is 30 days [1]."])
    complete = ready.llm.complete
    ready.llm.complete = lambda s, u: (setattr(ready.llm, "reply", next(replies)), complete(s, u))[1]
    r = ready.ask("What about during probation?", conversation_id=first["conversation_id"], debug=True).json()
    assert len(ready.llm.calls) == calls + 2, r
    assert "probation" in r["standalone_question"] and "notice" in r["standalone_question"], r["standalone_question"]
    assert r["question"] == "What about during probation?" and r["conversation_id"] == first["conversation_id"]
    assert "60 days [1]" not in r["debug"]["prompt"]  # an earlier answer is never evidence
    saved = ready.call("GET", f"/conversations/{first['conversation_id']}").json()
    assert [t["question"] for t in saved["turns"]] == ["What is the notice period?", "What about during probation?"]
    assert saved["turns"][0]["human"]["answer"] and saved["turns"][1]["machine"]["standalone_question"] == r["standalone_question"]


def test_follow_up_still_works_when_the_model_fails(make_api):
    api = make_api(followups="rules")
    api.add("policy.md", POLICY)
    first = api.ask("What is the notice period?", conversation_id="new").json()
    n = len(api.llm.calls)
    r = api.ask("What about during probation?", conversation_id=first["conversation_id"]).json()
    assert len(api.llm.calls) == n + 1 and "notice" in r["standalone_question"].lower()


def test_repeat_is_served_from_the_cache_until_something_changes(ready):
    ask = lambda **kw: ready.ask("What is the notice period?", **kw).json()
    first, n = ask(), len(ready.llm.calls)
    again = ask()
    assert again["cached"] and again["answer"] == first["answer"] and again["request_id"] != first["request_id"]
    assert len(ready.llm.calls) == n
    assert not ask(use_cache=False)["cached"] and not ask(top_k=2)["cached"] and not ask(debug=True)["cached"]
    ready.add("other.txt", "Unrelated.")
    assert not ask()["cached"]


def test_cache_is_private_and_skips_weak_answers(ready):
    ready.add("policy.md", POLICY, BOB)
    ready.ask("What is the notice period?")
    assert not ready.ask("What is the notice period?", BOB).json()["cached"]
    ready.llm.reply = "It is 60 days."
    for _ in range(2):
        assert not ready.ask("Notice period length?").json()["cached"]


def test_cached_answers_can_join_a_conversation(ready):
    ready.ask("What is the notice period?")
    r = ready.ask("What is the notice period?", conversation_id="new").json()
    assert r["cached"] and len(ready.call("GET", f"/conversations/{r['conversation_id']}").json()["turns"]) == 1


def test_small_talk_and_empty_questions_need_no_search_or_model(ready):
    n = len(ready.llm.calls)
    assert ready.ask("Hello!").json()["status"] == "small_talk"
    assert ready.ask("tell me more").json()["status"] == "needs_clarification"
    assert len(ready.llm.calls) == n


def test_comparison_covers_both_documents(make_api):
    api = make_api(top_k=2)
    api.add("alpha-plan.md", "\n\n".join(f"# Part {n}\nThe alpha plan refund window is {n} days for refunds." for n in range(30, 45)))
    api.add("beta-plan.md", "# Terms\nBeta gives back money within a week.")
    r = api.ask("Compare the refund window in alpha-plan and beta-plan").json()
    assert {s["filename"] for s in r["sources"]} == {"alpha-plan.md", "beta-plan.md"} and r["intent"] == "comparison"


def test_summary_reads_the_whole_document(make_api):
    api = make_api(top_k=1)
    api.add("handbook.md", "\n\n".join(f"# Rule {n}\nRule {n} says something specific about item{n}." for n in range(12)))
    r = api.ask("Summarise handbook.md").json()
    assert r["intent"] == "summary" and len(r["sources"]) == 12


def test_conversations_are_private_and_deletable(ready):
    cid = ready.ask("What is the notice period?", conversation_id="new").json()["conversation_id"]
    for method, path, kw in [("GET", "", {}), ("DELETE", "", {}), ("PATCH", "", {"json": {"title": "x"}})]:
        assert ready.call(method, f"/conversations/{cid}{path}", BOB, **kw).status_code == 404
    assert ready.ask("And then?", BOB, conversation_id=cid).status_code == 404
    assert ready.call("GET", "/conversations", BOB).json() == []
    assert ready.call("PATCH", f"/conversations/{cid}", json={"title": "Leaving"}).json()["title"] == "Leaving"
    assert ready.call("GET", "/conversations").json()[0]["title"] == "Leaving"
    assert ready.call("DELETE", f"/conversations/{cid}").status_code == 204
    assert ready.call("GET", f"/conversations/{cid}").status_code == 404
    assert not ready.ask("What is the notice period?").json()["cached"]


def test_deleting_a_document_removes_answers_built_on_it(ready, tmp_path):
    cid = ready.ask("What is the notice period?", conversation_id="new").json()["conversation_id"]
    doc = ready.call("GET", "/documents").json()[0]["id"]
    ready.call("DELETE", f"/documents/{doc}")
    turn = ready.call("GET", f"/conversations/{cid}").json()["turns"][0]
    assert turn["removed"] == "deleted" and turn["machine"] is None and turn["human"] is None


def test_errors_are_problem_details(ready):
    for r in (ready.ask("x", conversation_id="nope"), ready.ask(""), ready.call("GET", "/conversations/none")):
        body = r.json()
        assert r.headers["content-type"] == "application/problem+json" and body["status"] == r.status_code
        assert isinstance(body["detail"], str) and body["detail"] and body["instance"].startswith("/requests/")
    ready.llm.broken = True
    assert ready.ask("notice?").json()["type"] == "/problems/provider-failed"


def test_hostile_answers_stay_text(ready):
    ready.llm.reply = "<script>alert(1)</script> is **<b>60</b>** days [1]."
    h = ready.ask("notice period?", format="human").json()["human"]
    assert h["answer"][0]["content"][0]["text"].startswith("<script>")


def test_vague_summary_asks_which_document(ready):
    assert ready.ask("Summarise this").json()["sources"]  # the only document
    ready.add("other.txt", "Unrelated text.")
    r = ready.ask("Summarise this").json()
    assert r["status"] == "needs_clarification" and "Which document" in r["answer"]
    doc = ready.call("GET", "/documents").json()[0]
    assert ready.ask("Summarise this", document_ids=[doc["id"]]).json()["sources"]


def test_a_guessed_document_does_not_hide_the_answer(ready):
    first = ready.ask("What is the notice period?", conversation_id="new").json()
    ready.add("travel.md", "# Hotels\nHotel stays are limited to 120 euros a night.")
    r = ready.ask("What is the hotel limit in euros?", conversation_id=first["conversation_id"]).json()
    assert r["sources"][0]["filename"] == "travel.md"


def test_same_question_is_embedded_once(ready):
    calls = []
    embed = ready.embedder.embed
    ready.embedder.embed = lambda t, k: calls.append(k) or embed(t, k)
    for _ in range(3):
        ready.call("POST", "/search", json={"question": "notice period"})
    assert calls == ["query"]


def test_disagreements_say_who_says_what(ready):
    ready.add("old.md", "# Notice\nThe notice period is 45 days.")
    ready.llm.reply = "| Policy | Days |\n|---|---|\n| One | 60 [1] |\n| Two | 45 [2] |\n\nCONFLICT: [1] [2]"
    d = ready.ask("notice period days?", format="human").json()["human"]["disagreements"][0]
    assert [(s["text"], s["source_numbers"]) for s in d["statements"]] == [("One; 60", [1]), ("Two; 45", [2])]


def test_asking_again_replaces_the_saved_answer(ready):
    ready.ask("What is the notice period?")
    ready.llm.reply = "Sixty days [1]."
    assert ready.ask("What is the notice period?", use_cache=False).json()["answer"] == "Sixty days [1]."
    again = ready.ask("What is the notice period?").json()
    assert again["cached"] and again["answer"] == "Sixty days [1]."


def test_a_chosen_context_limit_holds_for_every_question():
    from app.config import load_settings
    base = {"RAG_AUTH": "off"}
    assert load_settings(base | {"CONTEXT_TOKENS": "2000"}).wide_context_tokens == 2000
    assert load_settings(base).wide_context_tokens == 12000
    assert load_settings(base | {"CONTEXT_TOKENS": "2000", "WIDE_CONTEXT_TOKENS": "5000"}).wide_context_tokens == 5000


def test_asking_again_drops_the_old_answer_even_if_the_new_one_is_weaker(ready):
    ready.ask("What is the notice period?")
    ready.llm.reply = "I am not sure."
    ready.ask("What is the notice period?", use_cache=False)
    assert not ready.ask("What is the notice period?").json()["cached"]


def test_every_error_matches_the_published_schema(ready, monkeypatch):
    schema = ready.client.get("/api/schemas/problem").json()
    boom = ready.llm.complete
    ready.llm.complete = lambda *a: 1 / 0
    crash = ready.ask("notice period?")
    ready.llm.complete = boom
    errors = [crash, ready.ask("x", key="wrong"), ready.ask(""), ready.call("GET", "/nothing"),
              ready.client.post("/api/ask", headers={"Transfer-Encoding": "chunked"}),
              ready.client.request("POST", "/api/ask", headers={"Content-Length": "999999999"})]
    assert [e.status_code for e in errors[:3]] == [500, 401, 422] and "division" not in crash.text
    for e in errors:
        assert e.headers["content-type"] == "application/problem+json", e.status_code
        jsonschema.Draft202012Validator(schema).validate(e.json())


def test_one_unreadable_turn_does_not_hide_the_others(ready, tmp_path):
    import json
    import sqlite3
    cid = ready.ask("What is the notice period?", conversation_id="new").json()["conversation_id"]
    ready.ask("How long is probation?", conversation_id=cid)
    db = sqlite3.connect(tmp_path / "rag.db")
    n, raw = db.execute("SELECT n, response FROM turns ORDER BY n LIMIT 1").fetchone()
    old = json.loads(raw)
    del old["sources"][0]["used"]
    db.execute("UPDATE turns SET response=? WHERE n=?", (json.dumps(old), n))
    db.commit()
    turns = ready.call("GET", f"/conversations/{cid}").json()["turns"]
    assert turns[0]["removed"] == "unreadable" and turns[0]["human"] is None and turns[1]["human"]


def test_schemas_let_later_versions_add_fields(ready):
    for name in ("answer", "human-answer", "problem"):
        assert "\"additionalProperties\": false" not in ready.client.get(f"/api/schemas/{name}").text.replace(":false", ": false")


def test_a_one_sided_comparison_says_so(make_api):
    api = make_api(embedder=False)
    api.add("north.md", "# Leave\nAnnual leave is 20 days.")
    api.add("south.md", "# Vacations\nStaff get 25 days off.")
    r = api.ask("Compare annual leave in north.md and south.md").json()
    assert any("south.md" in w and "one-sided" in w for w in r["warnings"])


def test_long_documents_are_summarised_from_passages_across_them(make_api):
    api = make_api(embedder=False, wide_context_tokens=600, context_tokens=600)
    api.add("long.md", "\n\n".join(f"# Part {n}\n" + f"Topic{n} is described here in some detail. " * 20 for n in range(30)))
    r = api.ask("Summarise long.md").json()
    found = [s["section"] for s in r["sources"]]
    assert found[0] == "Part 0" and found[-1] == "Part 29" and any("too long" in w for w in r["warnings"])
    assert not api.ask("Summarise this", document_ids=["unknown"]).json()["sources"]


def test_renaming_returns_the_stored_title(ready):
    cid = ready.ask("What is the notice period?", conversation_id="new").json()["conversation_id"]
    assert ready.call("PATCH", f"/conversations/{cid}", json={"title": "  a   b "}).json()["title"] == "a b"
