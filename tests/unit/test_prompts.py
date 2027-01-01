"""The prompt, and what code reads back from the answer."""
import hashlib
import re

import pytest

from app.generation import prompts
from app.generation.generator import DECLINED, NO_ANSWER, build_prompt, generate
from app.interfaces import Completion, Hit

# One entry for each released version. After changing the words sent to the model, raise prompts.VERSION and add a line.
RELEASED = {"2": "c4cf33298c6a0cb9"}


def source(text, **kw):
    return Hit(1, "d", "f.pdf", text, "", None, None, 0, len(text), **kw)


TWO = [source("The fee is 300."), source("The fee is 450.")]


class Model:
    signature = "fake"

    def __init__(self, reply, **kw):
        self.done, self.calls = Completion(reply, **kw), []

    def complete(self, system, user):
        self.calls.append((system, user))
        return self.done


def ask(reply, sources=TWO, question="q", **kw):
    a = generate(Model(reply, **kw), question, sources)
    assert all(a.text[c.start:c.end] == c.text for c in a.claims)
    assert all(x.end <= y.start for x, y in zip(a.claims, a.claims[1:]))
    return a


# ---------- the words sent ----------
def test_the_version_changes_with_the_words():
    shared = dict(parent_text="ab", parent_start=0, parent_end=2)
    hits = [source("a", dated="2026-04-01", **shared), source("b", **shared), source("c")]
    sent = [prompts.system(i) for i in [*prompts.FORMS, "other"]] + [build_prompt("q", hits, "q in full", "as asked")]
    digest = hashlib.sha256(re.sub(r"source-\w{8}", "source", "\0".join(sent)).encode()).hexdigest()[:16]
    assert RELEASED.get(prompts.VERSION) == digest, "The prompt changed: raise prompts.VERSION and add its digest here"


def test_only_the_form_of_the_intent_is_sent():
    for intent, form in prompts.FORMS.items():
        assert [f for f in prompts.FORMS.values() if f in prompts.system(intent)] == [form]
    assert prompts.system("unclear") == prompts.system("fact") and "{form}" not in prompts.system("fact")
    assert "complete unless a source says so" in prompts.system("list")


def test_one_call_with_the_typed_and_the_complete_question():
    m = Model("Yes [1].")
    generate(m, "and for the 300?", TWO, intent="how_to", standalone="What is the fee\nfor the KP-300?", assumption="You mean 2026.")
    (system, user), = m.calls
    assert system == prompts.system("how_to")
    assert user.index("The fee is 450") < user.index("Question: and for the 300?") < user.index("fee for the KP-300?")
    assert "You mean 2026." in user
    assert "made complete" not in build_prompt("What is it?", TWO, "what  is it?") + build_prompt("q", TWO)


def test_a_source_shows_its_date_only_when_known():
    user = build_prompt("q", [source("a", dated="2026-04-01"), source("b")])
    assert user.count("dated=") == 1 and 'from="f.pdf" dated="2026-04-01">' in user


# ---------- last lines ----------
@pytest.mark.parametrize("tail,missing,conflicts", [
    ("MISSING: who pays\nMISSING: the due date", ["who pays", "the due date"], []),
    ("\n**MISSING:** who pays [1]\n\n- CONFLICT: [1] [2]\n", ["who pays"], [[1, 2]]),
    ("CONFLICT: [2, 1, 9]\nCONFLICT: [1][2]", [], [[1, 2]]),
    ("CONFLICT: 1, 2", [], [[1, 2]]),
    ("MISSING：到期日", ["到期日"], []),
    ("MISSING:\n- who pays\n- the due date", ["who pays", "the due date"], []),
    ("MISSING: none\nCONFLICT: none", [], []),
    ("MISSING:\nCONFLICT: [1]\nCONFLICT: [1] [7]\nCONFLICT: [1", [], []),
])
def test_last_lines_are_taken_off(tail, missing, conflicts):
    a = ask(f"The fee is 300 [1].\n{tail}")
    assert a.text == "The fee is 300 [1]." and a.missing == missing
    assert [c["source_numbers"] for c in a.conflicts] == conflicts
    assert a.status == ("partial" if missing else "answered") and not a.warnings


@pytest.mark.parametrize("text", [
    "Missing: the invoice number [1].",
    "The log says MISSING: two pallets [1].",
    "MISSING: two pallets [1].\nThe fee is 300 [1].",
    "- FOUND: one pallet [1]\n- MISSING: two pallets [1]",
    "The log reads:\n\nMISSING: 2 pallets at dock 4",
    "MISSING: who pays\n- The fee is 300 [1]",
    "The steps are [1]:\n- Open it\n- Close it",
])
def test_answer_text_is_never_taken_for_a_last_line(text):
    a = ask(text + ("" if "[1]" in text else " [1]"), [source("The fee is 300. MISSING: 2 pallets at\ndock 4")])
    assert a.text.startswith(text) and not a.missing and a.status == "answered"


def test_an_explained_conflict_stays_visible_without_its_label():
    a = ask("It depends.\nCONFLICT: One file says 300 [1], the other 450 [2].")
    assert a.text == "It depends.\n\nOne file says 300 [1], the other 450 [2]."
    assert a.conflicts == [{"source_numbers": [1, 2], "claim_ids": ["c2"]}]


# ---------- claims ----------
def test_claims_follow_the_visible_answer():
    a = ask("# Fees\n\nThe fees differ:\n- The fee is 300 [1].\n- It was 450. It rose by 70. [2]\n\n"
            "1. Pay the fee early\n\n| Year | Fee |\n|---|---|\n| One | 300 [1] |\n| Two | 451 [2] |\n\nYes [9].")
    assert [(c.text, c.source_numbers, c.check) for c in a.claims] == [
        ("# Fees", [], "not_needed"), ("The fees differ:", [], "not_needed"), ("The fee is 300 [1].", [1], "passed"),
        ("It was 450.", [2], "passed"), ("It rose by 70. [2]", [2], "figures_missing"),
        ("Pay the fee early", [], "no_source"), ("| Year | Fee |", [1, 2], "not_needed"),
        ("| One | 300 [1] |", [1], "passed"), ("| Two | 451 [2] |", [2], "figures_missing"), ("Yes .", [], "not_needed")]
    assert [(i.code, i.claim_ids) for i in a.issues] == [
        ("unknown_source", ["c10"]), ("figure_missing", ["c5", "c9"]), ("no_source", ["c6"])]
    assert a.warnings == [i.message for i in a.issues] and "70, 451" in a.warnings[1]


def test_offsets_count_code_points_and_survive_odd_spacing():
    a = ask("  [9] \U0001f600 The fee is 300 [1].\r\n\r\n\t* नियम 300 है [1]।\n  費用は300です[1]。次に進む[2]。  ")
    assert [c.text for c in a.claims] == ["\U0001f600 The fee is 300 [1].", "नियम 300 है [1]।", "費用は300です[1]。", "次に進む[2]。"]


def test_a_figure_near_the_passage_is_reported_apart():
    a = ask("It is 88 [1].", [source("The fee.", parent_text="The fee. 88")])
    assert a.claims[0].check == "figures_nearby" and a.issues[0].code == "figure_nearby"
    a = ask("The fee is 3 [1].\n\nIt may be 88.", [source("The fee is 3.", parent_text="88")])
    assert a.claims[1].check == "no_source" and [i.code for i in a.issues] == ["figure_nearby", "no_source"]


# ---------- status ----------
@pytest.mark.parametrize("reply,kw,status,text", [
    ("NOT_IN_DOCUMENTS\nMISSING: the fee", {}, "not_found", NO_ANSWER),
    ("NOT_IN_DOCUMENTS. In general it is 200.", {}, "not_found", NO_ANSWER),
    ("MISSING: the fee", {}, "not_found", NO_ANSWER),
    ("The documents do not say what the fee is.", {}, "not_found", NO_ANSWER),
    ("The documents do not say, but it is usually 200.", {}, "uncited", None),
    ("I cannot help with that.", {"finish": "refusal"}, "not_found", DECLINED),
    ("The fee is 300 [1]. I cannot say more.", {"finish": "refusal"}, "answered", None),
    ("The fee is 300 [1]. NOT_IN_DOCUMENTS", {}, "partial", "The fee is 300 [1]."),
    ("The fee is 300.", {}, "uncited", "The fee is 300."),
])
def test_status(reply, kw, status, text):
    a = ask(reply, **kw)
    assert a.status == status and a.text == (text or reply) and a.finish == kw.get("finish", "stop")
    assert status != "not_found" or not (a.claims or a.citations or a.missing or a.conflicts or a.issues)


def test_cut_off_and_uncited_answers_say_so():
    a = ask("The fee is 300", truncated=True, finish="length")
    assert [(i.code, i.claim_ids) for i in a.issues] == [("uncited", ["c1"]), ("truncated", ["c1"])] and a.finish == "length"
    assert generate(Model(""), "q", []).finish == ""
