import pytest

from app.api.schema import SCHEMAS, blocks, plain, published


def shape(text):
    return [(b.type, [(i.level, plain([b.__class__(type="paragraph", content=i.content)], True)) for i in b.items]) for b in blocks(text)]


@pytest.mark.parametrize("text,expected", [
    ("One\ntwo", [("paragraph", [])]),
    ("- a\n\n- b", [("bullets", [(0, "a"), (0, "b")])]),
    ("1. a\n   - x\n2. b", [("steps", [(0, "a"), (1, "x"), (0, "b")])]),
    ("1. a\n\ntext\n\n2. b", [("steps", [(0, "a")]), ("paragraph", []), ("steps", [(0, "b")])]),
    ("**Title**\ntext", [("heading", []), ("paragraph", [])]),
    ("2024 was good.", [("paragraph", [])]),
    ("| a | b |\n|---|---|\n| 1 |\n| 1 | 2 | 3 |", [("table", [])]),
    ("| not a table", [("paragraph", [])]),
    ("-5 degrees", [("paragraph", [])]),
    ("", []),
])
def test_blocks(text, expected):
    assert shape(text) == expected


def test_no_words_are_lost():
    text = "# H [1]\nA **b** `c` __d__ [2][3].\n\n| x | y |\n|:-:|--|\n| 1 [1] | 2 |\n\n* i\n  more\n3) j"
    flat = plain(blocks(text), True)
    for w in "H [1] A b c d [2][3] x 1 y 2 i more j".split():
        assert w in flat


def test_long_odd_input_is_quick():
    import time
    start = time.perf_counter()
    for t in ("*" * 50_000, "[" * 50_000, "|" * 50_000 + "\n" + "|-" * 25_000, "**a" * 20_000, "# " + " " * 50_000 + "x", "`" * 50_000):
        blocks(t)
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("name", list(SCHEMAS))
def test_published_schemas_are_valid(name):
    import jsonschema
    jsonschema.Draft202012Validator.check_schema(published(name))
