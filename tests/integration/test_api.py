import json
import sqlite3

import pytest

from app.interfaces import ProviderError

LEAVE = "# Leave\nEmployees receive 24 days of annual leave.\n\n# Travel\nFlights need manager approval."


def test_upload_ask_cite_and_trace_to_source(api):
    doc = api.add("policy.md", LEAVE)
    assert doc["status"] == "ready" and doc["chunk_count"] == 2
    api.llm.reply = "You get 24 days [1]."
    r = api.ask("How many days of annual leave?", debug=True).json()
    top = r["sources"][0]
    assert r["status"] == "answered" and r["citations"] == [1] and not r["warnings"]
    assert "24 days" in top["text"] and top["section"] == "Leave" and top["filename"] == "policy.md"
    assert {"vector", "keyword", "fused"} <= top["scores"].keys()
    assert {"embed_query", "vector_search", "keyword_search", "generation", "total"} <= r["timings_ms"].keys()
    assert r["usage"] == {"input_tokens": 100, "output_tokens": 10} and "24 days" in r["debug"]["prompt"]
    assert len(api.llm.calls) == 1


def test_not_in_documents_and_empty_library(api):
    assert api.ask("anything?").json()["status"] == "not_found" and api.llm.calls == []
    api.add("a.txt", "Cats sleep a lot.")
    api.llm.reply = "NOT_IN_DOCUMENTS"
    assert api.ask("What is the capital of France?").json()["status"] == "not_found"


def test_uncited_answer_is_flagged(api):
    api.add("a.txt", "Cats sleep a lot.")
    api.llm.reply = "Cats sleep."
    r = api.ask("cats?").json()
    assert r["status"] == "uncited" and "do not rely" in r["warnings"][0]


def test_duplicates_and_mixed_batches(api):
    first = api.add("a.txt", "Same content")
    again = api.upload("b.txt", "Same content")
    assert again["status"] == "duplicate" and again["id"] == first["id"]
    r = api.call("POST", "/documents", files=[("files", ("x.exe", b"MZ")), ("files", ("c.txt", b"fine"))]).json()
    assert [x["status"] for x in r] == ["rejected", "queued"]


def test_same_passage_in_two_files_is_shown_once(api):
    api.add("a.md", "# S\nThe shared passage about zebras.")
    api.add("b.md", "# S\nThe shared passage about zebras.\n\n# T\nOther.")
    r = api.call("POST", "/search", json={"question": "zebras"}).json()["results"]
    assert sum("zebras" in h["text"] for h in r) == 1


def test_replace_updates_answers_and_keeps_old_version_on_failure(api):
    doc = api.add("rate.txt", "The rate is 5 percent.")
    assert api.call("PUT", f"/documents/{doc['id']}", files={"file": ("rate.pdf", b"%PDF-1.4 broken")}).status_code == 202
    assert api.wait(doc["id"])["status"] == "failed"
    search = lambda: " ".join(h["text"] for h in api.call("POST", "/search", json={"question": "rate percent"}).json()["results"])
    assert "5 percent" in search()
    assert api.call("PUT", f"/documents/{doc['id']}", files={"file": ("rate2.txt", b"The rate is 7 percent.")}).status_code == 202
    new = api.wait(doc["id"])
    assert (new["version"], new["filename"], new["status"]) == (2, "rate2.txt", "ready")
    assert "7 percent" in search() and "5 percent" not in search()


def test_reindex_does_not_pay_for_unchanged_text(api):
    doc = api.add("policy.md", LEAVE)
    before = len(api.embedder.embedded)
    assert api.call("POST", f"/documents/{doc['id']}/reindex").status_code == 202
    assert api.wait(doc["id"])["status"] == "ready" and len(api.embedder.embedded) == before


def test_delete_removes_every_trace(api, tmp_path):
    doc = api.add("a.txt", "Unique platypus fact.")
    assert api.call("DELETE", f"/documents/{doc['id']}").status_code == 204
    assert api.call("POST", "/search", json={"question": "platypus"}).json()["results"] == []
    assert list((tmp_path / "files").iterdir()) == []
    import sqlite_vec
    db = sqlite3.connect(tmp_path / "rag.db")
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    vec = db.execute("SELECT name FROM vector_tables").fetchone()[0]
    fts = db.execute("SELECT name FROM keyword_tables").fetchone()[0]
    for table in ("documents", "chunks", fts, vec):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_filters_and_modes(api):
    a, _ = api.add("a.txt", "Budget is 100."), api.add("b.md", "Budget is 200.")
    names = lambda **kw: {h["filename"] for h in api.call("POST", "/search", json={"question": "budget"} | kw).json()["results"]}
    for mode in ("hybrid", "vector", "keyword"):
        assert names(mode=mode) == {"a.txt", "b.md"}
        assert names(mode=mode, document_ids=[a["id"]]) == {"a.txt"}
        assert names(mode=mode, file_types=["md"]) == {"b.md"}


def test_provider_failures(api):
    api.embedder.broken = True
    assert api.add("a.txt", "Cats.")["error"] == "embeddings down"
    api.embedder.broken = False
    api.add("b.txt", "Dogs bark loudly.")
    api.embedder.broken = True
    r = api.ask("dogs bark").json()
    assert r["status"] == "answered" and "only keyword search" in r["warnings"][0]
    assert api.ask("dogs", mode="vector").status_code == 502
    api.llm.broken = True
    assert api.ask("dogs bark").status_code == 502


def test_reranker_orders_and_falls_back(make_api):
    class Reranker:
        signature, broken = "fake", False

        def rerank(self, q, texts):
            if self.broken:
                raise ProviderError("down")
            return [float("gold" in t) for t in texts]
    rr = Reranker()
    api = make_api(reranker=rr)
    for n, t in enumerate(["apple apple apple", "apple gold", "apple pie"]):
        api.add(f"{n}.txt", t)
    search = lambda **kw: api.call("POST", "/search", json={"question": "apple"} | kw).json()
    assert search()["results"][0]["text"] == "apple gold"
    assert "rerank" not in search(rerank=False)["results"][0]["scores"]
    rr.broken = True
    assert len(search()["results"]) == 3 and search()["warnings"]


def test_works_with_keywords_only(make_api):
    api = make_api(embedder=False)
    api.add("a.txt", "Cats sleep.")
    assert api.ask("cats").json()["status"] == "answered"


def test_switching_embedding_model_keeps_old_documents_findable(make_api):
    first = make_api()
    doc = first.add("a.txt", "Walrus tusks.")
    second = make_api()
    second.embedder.signature = "fake|2"
    hits = second.call("POST", "/search", json={"question": "walrus"}).json()["results"]
    assert hits and "vector" not in hits[0]["scores"]
    second.call("POST", f"/documents/{doc['id']}/reindex")
    second.wait(doc["id"])
    assert "vector" in second.call("POST", "/search", json={"question": "walrus"}).json()["results"][0]["scores"]


def test_interrupted_work_resumes(make_api, tmp_path):
    from app.storage.sqlite import Store
    document_id = Store(tmp_path).add("alice", "a.txt", ".txt", b"Left over")
    assert make_api().wait(document_id)["status"] == "ready"


@pytest.mark.parametrize("q", ['"', "AND OR NOT", "a* NEAR(b)", "'; DROP TABLE chunks;--", "???", "\u0939\u093f"])
def test_odd_queries_do_not_break_search(api, q):
    api.add("a.txt", "Cats and dogs")
    assert api.ask(q).status_code == 200


def test_invalid_requests(make_api):
    api = make_api(max_upload_mb=1)
    assert api.ask("").status_code == 422 and api.ask("  ").status_code == 422 and api.ask("x" * 2001).status_code == 422
    assert api.call("POST", "/documents", files={"files": ("a.txt", b"x" * 2_000_000)}).status_code == 413
    assert api.call("GET", "/documents/none").status_code == 404


def test_audit_has_no_question_text(api, tmp_path):
    api.add("a.txt", "Cats")
    api.ask("my private question about cats")
    rows = sqlite3.connect(tmp_path / "rag.db").execute("SELECT action, detail FROM audit").fetchall()
    assert {"upload", "ask"} <= {r[0] for r in rows} and "private" not in json.dumps(rows)


def test_hindi_keyword_search_matches_whole_words(api):
    api.add("a.txt", "कैंटीन दोपहर में खुलती है।")
    api.add("b.txt", "गोदाम का दरवाज़ा बंद है।")
    hits = api.call("POST", "/search", json={"question": "कैंटीन", "mode": "keyword"}).json()["results"]
    assert [h["filename"] for h in hits] == ["a.txt"]


def test_old_keyword_index_is_rebuilt(make_api, tmp_path):
    make_api().add("policy.md", LEAVE)
    db = sqlite3.connect(tmp_path / "rag.db")
    fts = db.execute("SELECT name FROM keyword_tables").fetchone()[0]
    db.executescript(f"DROP TABLE {fts}; CREATE VIRTUAL TABLE {fts} USING fts5(search_text, tokenize='porter unicode61')")
    db.close()
    r = make_api().call("POST", "/search", json={"question": "travel approval", "mode": "keyword"}).json()["results"]
    assert "manager approval" in r[0]["text"]
