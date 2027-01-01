import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import orchestrator as o

AGENTS = [{"id": "a", "owns": ["app/a/*"]}]


def task(id="T1", **kw):
    base = dict(id=id, objective="build chunking overlap", agent="a", kind="code", depends_on=[],
                inputs=[], outputs=[f"app/a/{id}.py"], acceptance=["works"], status="pending")
    return base | kw


def test_repository_plan_is_valid():
    assert o.validate(o.load("task_registry.json"), o.load("agent_registry.json")) == []


@pytest.mark.parametrize("tasks,expected", [
    ([task(outputs=["app/b/x.py"])], "does not own"),
    ([task(depends_on=["T9"])], "unknown dependency"),
    ([task("T1", depends_on=["T2"]), task("T2", depends_on=["T1"])], "cycle"),
    ([task(), task()], "duplicate"),
    ([task(agent="zzz")], "unknown agent"),
    ([{"id": "T1"}], "missing"),
])
def test_validate_catches_bad_plans(tasks, expected):
    assert any(expected in e for e in o.validate(tasks, AGENTS))


def test_ready_respects_dependencies_and_output_conflicts():
    tasks = [task("T1", status="done"), task("T2", depends_on=["T1"]), task("T3", depends_on=["T2"]),
             task("T4", outputs=["app/a/T2.py"])]
    assert [t["id"] for t in o.ready(tasks)] == ["T2"]


def test_context_selects_relevant_research_and_reports_skips():
    full = o.build_context(task(tags=["chunking"]))
    assert "ADR-2" in full["text"] and "ADR-3" not in full["text"]
    assert "# Research R0" in full["text"]
    assert full["estimated_tokens"] <= 6000
    tight = o.build_context(task(tags=["chunking"]), budget=320)
    assert tight["skipped"] and "build chunking overlap" in tight["text"]


def test_context_refuses_oversized_essentials_and_outside_paths():
    with pytest.raises(ValueError, match="split"):
        o.build_context(task(), budget=10)
    with pytest.raises(ValueError, match="outside"):
        o.build_context(task(inputs=["../../etc/passwd"]))


def test_secrets_are_redacted_from_context(tmp_path):
    (tmp_path / "x.txt").write_text("API_KEY=abcd1234efgh5678")
    assert "abcd1234" not in o.build_context(task(inputs=["x.txt"]), root=tmp_path)["text"]


def test_route_escalates_only_after_two_failures():
    assert [o.route("code", n)["tier"] for n in (0, 1, 2, 9)] == ["medium", "medium", "high", "high"]
    assert o.route("deterministic", 5)["tier"] == "none"


def test_cache_hits_invalidates_and_survives_damage(tmp_path):
    c, calls = o.Cache(tmp_path), []
    run = lambda k: c.get_or_compute(k, lambda: calls.append(1) or {"v": 1})
    k = c.key("parse", "doc", "v1", size=512)
    run(k), run(k)
    assert (c.hits, c.misses, len(calls)) == (1, 1, 1)
    assert len({k, c.key("parse", "doc", "v2", size=512), c.key("parse", "doc", "v1", size=256),
                c.key("parse", "doc2", "v1", size=512)}) == 4
    (tmp_path / f"{k}.json").write_text("{broken")
    assert run(k) == {"v": 1} and len(calls) == 2


def test_cache_never_stores_secrets(tmp_path):
    c = o.Cache(tmp_path)
    c.get_or_compute("k", lambda: "token=supersecretvalue")
    assert list(tmp_path.iterdir()) == []


def test_ledger_keeps_measured_and_estimated_apart(tmp_path):
    led = o.Ledger(tmp_path / "u.jsonl")
    base = dict(task="T1", agent="a", phase="1", model="m")
    led.record(**base, source="measured", input_tokens=10, output_tokens=5)
    led.record(**base, source="estimated", input_tokens=99)
    rep = led.report("agent")
    assert rep["measured"]["a"]["input"] == 10 and rep["estimated"]["a"]["unknown"] == 1
    with pytest.raises(ValueError):
        led.record(**base, source="guess")


def test_retry_backs_off_passes_focused_error_and_stops():
    waits, notes = [], []

    def flaky(n, note):
        notes.append(note)
        if n < 2:
            raise RuntimeError("503 overloaded")
        return "ok"
    assert o.run_with_retry(flaky, sleep=waits.append) == "ok"
    assert waits == [1.0, 2.0] and notes[1].startswith("transient")
    for message, expected in (("403 forbidden", 1), ("assertion failed", 3)):
        count = []

        def bad(n, note):
            count.append(1)
            raise RuntimeError(message)
        with pytest.raises(RuntimeError):
            o.run_with_retry(bad, sleep=waits.append)
        assert len(count) == expected


def test_checkpoint_lists_blockers(tmp_path):
    (tmp_path / "project.json").write_text(json.dumps({"phase": "p", "decisions": [], "next": "n"}))
    (tmp_path / "task_registry.json").write_text(json.dumps([task(status="blocked", blocker="needs a key")]))
    assert "Blocker: needs a key" in o.checkpoint(tmp_path)
