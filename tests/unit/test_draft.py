import random

import pytest

from app.generation.draft import Draft


def shown(text, sizes=None):
    out, draft = [], None
    draft = Draft(out.append)
    rng = random.Random(1)
    while text:
        n = sizes or rng.randint(1, 7)
        draft.add(text[:n])
        text = text[n:]
    return "".join(out)


@pytest.mark.parametrize("size", [1, 3, 50, 1000, None])
@pytest.mark.parametrize("text,seen", [
    ("It is 60 days [1].", "It is 60 days [1]."),
    ("A [1].\n\n- **One** [1]\n- Two [2]", "A [1].\n\n- **One** [1]\n- Two [2]"),
    ("A [1].\n\nMISSING: who signs\nCONFLICT: [1] [2]", "A [1]."),
    ("A [1].\n- **MISSING:** who signs\nMISSING: what else", "A [1]."),
    ("NOT_IN_DOCUMENTS", ""), ("**NOT_IN_DOCUMENTS**.", ""),
    ("A [1]. NOT_IN_DOCUMENTS", "A [1]."),
    ("Missing forms are refused [1].", "Missing forms are refused [1]."),
    ("MISS Ltd pays [1].", "MISS Ltd pays [1]."),
    ("No. 4 applies [1].\n\n| a | b |\n|---|---|\n| 1 | 2 |", "No. 4 applies [1].\n\n| a | b |\n|---|---|\n| 1 | 2 |"),
])
def test_only_the_answer_is_shown_however_it_is_cut(text, seen, size):
    assert shown(text, size).rstrip() == seen


def test_text_is_shown_before_the_line_ends():
    out = []
    draft = Draft(out.append)
    draft.add("The notice ")
    draft.add("period")
    assert "".join(out) == "The notice period"
