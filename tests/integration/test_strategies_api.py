import pytest

DOC = ("# Rates\n" + " ".join(f"Filler sentence {i} about nothing." for i in range(8)) + " The zebra rate is 5512. "
       + " ".join(f"Padding sentence {i} about nothing." for i in range(8)) + " The zebra fee is 7734.")


def test_parent_child_end_to_end(make_api):
    api = make_api(chunk_strategy="parent_child", chunk_tokens=32, chunk_overlap=0, parent_tokens=400)
    doc = api.add("a.md", DOC)
    assert doc["status"] == "ready" and doc["chunk_count"] > 5
    api.llm.reply = "The rate is 5512 [1] and the fee is 7734 [2]."
    r = api.ask("zebra", mode="keyword", debug=True).json()
    prompt = r["debug"]["prompt"]
    assert len(r["sources"]) == 2 and r["citations"] == [1, 2] and not r["warnings"]
    assert prompt.count("zebra rate") == prompt.count("zebra fee") == prompt.count("Filler sentence 0 ") == 1
    for source in r["sources"]:
        assert "zebra" in source["text"] and len(source["text"]) < 160
        at = prompt.index(f'-passage number="{source["number"]}"')
        assert prompt[prompt.index("/>", at) + 2:].startswith(source["text"])
    assert len(api.llm.calls) == 1


def test_switching_an_existing_document_to_parent_child(make_api):
    doc = make_api(chunk_tokens=32, chunk_overlap=0).add("a.md", DOC)
    api = make_api(chunk_strategy="parent_child", chunk_tokens=32, chunk_overlap=0, parent_tokens=400)
    prompt = lambda: api.ask("zebra", mode="keyword", top_k=1, debug=True).json()["debug"]["prompt"]
    assert "Filler sentence 0 " not in prompt()
    api.call("POST", f"/documents/{doc['id']}/reindex")
    assert api.wait(doc["id"])["status"] == "ready" and "Filler sentence 0 " in prompt()


def test_semantic_ingestion_uses_the_document_embedder(make_api):
    api = make_api(chunk_strategy="semantic", chunk_tokens=64, chunk_overlap=0)
    assert api.add("a.md", DOC)["status"] == "ready"
    assert "The zebra rate is 5512." in api.embedder.embedded
    api.embedder.broken = True
    assert api.add("b.md", DOC + " More.")["error"] == "embeddings down"


@pytest.mark.parametrize("mode,score", [("hybrid", 0.65), ("vector", 1), ("keyword", 0.5)])  # one keyword match counts half
def test_weighted_fusion_end_to_end(make_api, mode, score):
    api = make_api(fusion="weighted", fusion_weight=0.3)
    api.add("a.txt", "Zebras have stripes.")
    api.add("b.txt", "Lions have manes.")
    top = api.call("POST", "/search", json={"question": "zebras stripes", "mode": mode}).json()["results"][0]
    assert top["filename"] == "a.txt" and top["scores"]["fused"] == score
