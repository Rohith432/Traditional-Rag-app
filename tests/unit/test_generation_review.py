"""One test or more per finding about generation and dates in the second review in docs/REVIEW.md."""
import pytest

from app.generation.generator import NO_ANSWER, generate
from app.ingestion.dates import document_date
from app.interfaces import Completion, Hit

TEXTS = ("The fee is 5. The late fee is 10 euros. Invoice 3 was found. Invoice 4 is missing.", "The fee is 7.")


def ask(reply, **kw):
    class Model:
        signature = "fake"

        def complete(self, system, user):
            return Completion(reply, **kw)
    return generate(Model(), "q", [Hit(n, "d", "f", t, "", None, None, 0, len(t)) for n, t in enumerate(TEXTS, 1)])


# ---------- R12 ----------
@pytest.mark.parametrize("reply", [
    "PRESENT: Invoice 3 [1]\nMISSING: Invoice 4 [1]",
    "PRESENT: Invoice 3 [1]\nMISSING: Invoice 4",
    "PRESENT: Invoice 3 [1]\nMISSING: Invoice 4 [1]\nMISSING: Invoice 5",
    "The invoices [1]:\n\nMISSING: Invoice 4",
    "- PRESENT: Invoice 3 [1]\n- MISSING: Invoice 4",
    "MISSING: Invoice 4 [1]",
    "**MISSING:** The late fee is 10 euros [1]",
    "PRESENT: Invoice 3 [1]\nMISSING:\n- Invoice 4",
])
def test_r12_answer_text_is_not_taken_for_a_note(reply):
    a = ask(reply)
    assert a.text == reply and a.status == "answered" and not a.missing


def test_r12_figures_in_a_cited_missing_line_are_checked():
    assert [i.code for i in ask("MISSING: The late fee is 12 euros [1]").issues] == ["figure_missing"]


@pytest.mark.parametrize("closing", ["Let me know if you need more.", "I hope this helps!", "Would you like more detail?",
                                     "If you need more, just ask.", "¿Quiere más detalles?"])
@pytest.mark.parametrize("gap", ["\n", "\n\n"])
def test_r12_one_closing_line_may_follow_the_notes(closing, gap):
    a = ask(f"The fee is 5 [1].\nMISSING: who pays\nCONFLICT: [1] [2]{gap}{closing}")
    assert a.text == f"The fee is 5 [1].\n\n{closing}" and a.missing == ["who pays"] and a.status == "partial"
    assert a.conflicts and not a.issues


@pytest.mark.parametrize("last", ["Invoice 3 was found.", "The late fee is 10 euros [1].", "I hope this helps.\nJust ask."])
def test_r12_other_text_after_a_note_keeps_it_in_the_answer(last):
    a = ask(f"The fee is 5 [1].\nMISSING: Invoice 4\n{last}")
    assert "MISSING: Invoice 4" in a.text and last in a.text and not a.missing


def test_r12_a_short_explanation_of_a_conflict_is_not_lost():
    assert ask("It depends.\nCONFLICT: 5 [1], 7 [2]").text == "It depends.\n\n5 [1], 7 [2]"
    for bare in ("[1] vs. [2]", "[1] and [2]", "1 and 2", "sources 1, 2"):
        a = ask(f"The fee is 5 [1].\nCONFLICT: {bare}")
        assert a.text == "The fee is 5 [1]." and a.conflicts[0]["source_numbers"] == [1, 2]


def test_r12_a_refusal_with_a_closing_line_is_not_found():
    a = ask("The documents do not state the price.\nMISSING: the price\n\nLet me know if you need more.")
    assert a.status == "not_found" and a.text == NO_ANSWER


# ---------- R14 ----------
@pytest.mark.parametrize("text,filename", [
    ("Addendum to the Services Agreement dated 1 March 2019\n\nText", "a"),
    ("Addendum to the Services Agreement, dated 1 March 2019\n\nText", "a"),
    ("Addendum to the Services Agreement\ndated 1 March 2019\n\nText", "a"),
    ("ADDENDUM TO THE SERVICES AGREEMENT\nDATED 1 MARCH 2019\n\nText", "a"),
    ("Addendum to Agreement No. 5 dated 1 March 2019", "a"),
    ("Comments on the policy effective 1 March 2019", "a"),
    ("Meera named manager effective 1 March 2019", "a"),
    ("Response to report published 2018-05-05", "a"),
    ("Effective 1 July 2017, GST replaced VAT.", "a"),
    ("Tax\n\nEffective 1 July 2017, GST replaced VAT.", "a"),
    ("Tax\n\nEffective 1 July 2017, GST\nreplaced VAT.", "a"),
    ("Tax\n\nEffective 1 July 2017 GST replaced VAT.", "a"),
    ("Tax\n\nEffective 1 July 2017, prices rise.", "a"),
    ("Tax\n\nEffective 1 July 2017 for all shops the rate rises.", "a"),
    ("Invoice 7, due date: 2025-03-01", "a"),
    ("Invoice 7\nDue date: 2025-03-01", "a"),
    ("Policy, due date: 2025-03-01", "a"),
    ("Rules\nThis supplements the agreement dated 1 March 2019.", "a"),
    ("Rules\nThe agreement dated 1 March 2019 stays in force.", "a"),
    ("Rules\nVersion of 1 May 2024 is withdrawn.", "a"),
    ("Invoice 7", "invoice-due-2025-03-01.pdf"),
    ("Text", "response-to-report-2018-05-05.md"),
])
def test_r14_the_date_of_something_else_is_not_used(text, filename):
    assert document_date(text, filename) == ""


@pytest.mark.parametrize("text", [
    "Travel policy, version 3, effective 1 May 2026", "Travel policy. Effective 1 May 2026", "Travel policy (effective 1 May 2026)",
    "Rules for contractors, effective 1 May 2026", "Minutes\nMeeting of 1 May 2026, New Delhi\n\nPresent",
    "Rules\n\nIn force from 1 May 2026 until\n31 May 2027.", "Rules\n\nApproved 1 May 2026 by the\nsecurity board.",
    "Rules\n\nThis travel policy is effective from 1 May 2026 and replaces version 2.", "Rules\n\nDate: 2026-05-01T10:00",
    "Rules\n\nVersion 3, 1 May 2026", "Rules\n\nDated 1 May 2026", "Travel policy\nDated 1 May 2026",
])
def test_r14_its_own_date_is_still_found(text):
    assert document_date(text, "a") == "2026-05-01"


# ---------- R15 ----------
def test_r15_an_unknown_ending_is_reported():
    a = ask("The fee is 5 [1].", finish="other")
    assert [(i.code, i.claim_ids) for i in a.issues] == [("unknown_ending", ["c1"])] and a.warnings and a.finish == "other"
    assert not ask("The fee is 5 [1].").issues


# ---------- R22 ----------
@pytest.mark.parametrize("reply,ids", [
    ("Fee is 5 [1]. Fee is 7 [2]. The office opens early [1].", []),
    ("Fee is 5 [1]. Fee is 7 [2].", ["c1", "c2"]),
    ("One file says 5 [1], the other 7 [2].", ["c1"]),
    ("Fee is 5 [1].", []),
    ("# Fee\n\n| File | Fee |\n|---|---|\n| Old | 5 [1] |\n| New | 7 [2] |", ["c3", "c4"]),
])
def test_r22_a_conflict_names_only_the_sentences_of_each_side(reply, ids):
    assert ask(f"{reply}\nCONFLICT: [1] [2]").conflicts == [{"source_numbers": [1, 2], "claim_ids": ids}]


# ---------- R23 ----------
@pytest.mark.parametrize("sentence", [
    "No information may be shared with third parties.", "Staff must not mention prices to customers.",
    "No details are given to callers.", "Do not remove pages from the documents.", "No files may leave the office.",
    "Documents are not returned to the customer.", "Prices are not mentioned to customers.",
])
def test_r23_a_rule_with_not_or_no_needs_a_source(sentence):
    a = ask(f"The fee is 5 [1]. {sentence}")
    assert a.claims[1].check == "no_source" and [i.code for i in a.issues] == ["no_source"]


@pytest.mark.parametrize("sentence", [
    "The documents do not say when it is due.", "The sources don't mention a discount for students.",
    "There is no information about discounts for students.", "The due date is not specified.",
    "I could not find the due date in the documents.", "Nothing in the files explains the discount.",
    "The sources only cover part of the year.", "The two sources disagree about the fee.",
    "The documents contain no information on discounts.", "No due date is given in your documents.",
])
def test_r23_statements_about_the_documents_need_none(sentence):
    a = ask(f"The fee is 5 [1]. {sentence}")
    assert a.claims[1].check == "not_needed" and not a.issues
