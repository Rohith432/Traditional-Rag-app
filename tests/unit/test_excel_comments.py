"""Notes and comment threads on Excel cells."""
import io
import zipfile

import pytest
from openpyxl import Workbook
from openpyxl.comments import Comment

from app.ingestion import parsers
from app.ingestion.parsers import parse
from tests.unit.test_parsers_review import saved

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
THREADED = "http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
LEGACY = ("[Threaded comment]\n\nYour version of Excel allows you to read this threaded comment; however, any edits "
          "to it will get removed.\n\nComment:\n    ")
PEOPLE = "".join(f'<person displayName="{name}" id="{{{n}}}"/>' for n, name in enumerate(("Asha Rao", "Ravi"), 1))


def book(notes=(), rows=(("Item", "Cost"), ("Tea", 12), ("Ink", 1200))):
    w = Workbook()
    w.active.title = "Costs"
    for row in rows:
        w.active.append(row)
    for cell, text, author in notes:
        w.active[cell].comment = Comment(text, author)
    return w


def add(data, parts):
    """Add parts to a workbook, or replace them."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for n, part in ({n: old.read(n) for n in old.namelist()} | parts).items():
            new.writestr(n, part)
    return out.getvalue()


def thread(cell, id, text, person=1, parent=""):
    parent = parent and f' parentId="{{{parent}}}"'
    return f'<threadedComment ref="{cell}" personId="{{{person}}}" id="{{{id}}}"{parent}><text>{text}</text></threadedComment>'


def threaded(*comments, old=(), people=PEOPLE, xml=None):
    """A workbook with threads. The parts have unusual numbers, as the sheet's links decide."""
    notes = "".join(f'<comment ref="{cell}" authorId="{n}"><text><r><t>{text}</t></r></text></comment>'
                    for n, (cell, text, _) in enumerate(old))
    return add(saved(book()), {
        "xl/worksheets/_rels/sheet1.xml.rels": f'<Relationships xmlns="{RELS}">'
            f'<Relationship Id="r1" Type="{OFFICE}/comments" Target="../comments7.xml"/><Relationship Id="r2" Type='
            '"http://schemas.microsoft.com/office/2017/10/relationships/threadedComment" '
            'Target="../threadedComments/threadedComment9.xml"/></Relationships>',
        "xl/comments7.xml": f'<comments xmlns="{MAIN}"><authors>{"".join(f"<author>{a}</author>" for _, _, a in old)}'
                            f'</authors><commentList>{notes}</commentList></comments>',
        "xl/threadedComments/threadedComment9.xml":
            xml or f'<ThreadedComments xmlns="{THREADED}">{"".join(comments)}</ThreadedComments>',
        "xl/persons/person.xml": f'<personList xmlns="{THREADED}">{people}</personList>'})


def found(p):
    return [b.text for b in p.blocks if b.text.startswith("Comment on")]


def test_notes_are_read_in_cell_order_with_their_cell_and_author():
    p = parse("a.xlsx", saved(book([("B10", "Nothing here yet", "Ravi"), ("B3", "Asha Rao:\nApproved for 2026 only", "Asha Rao"),
                                    ("A2", "Green tea", "Ravi")])))
    assert found(p) == ["Comment on cell A2 (Tea) by Ravi: Green tea",
                        "Comment on cell B3 (1200) by Asha Rao: Approved for 2026 only",
                        "Comment on cell B10 by Ravi: Nothing here yet"]
    assert {b.section for b in p.blocks} == {"Sheet: Costs"} and not p.warnings
    assert p.blocks[0].text == "Item | Cost\nTea | 12\nInk | 1200"


def test_rich_text_runs_are_joined_without_reading_aids():
    data = add(saved(book([("B3", "x", "Asha Rao")])), {"xl/comments/comment1.xml": (
        f'<comments xmlns="{MAIN}"><authors><author>Asha Rao</author></authors><commentList><comment ref="B3" authorId="0">'
        '<text><r><rPr><b/></rPr><t>Asha Rao:</t></r><r><t xml:space="preserve">\nAppro</t></r><r><t>ved</t></r>'
        '<rPh sb="0" eb="1"><t>reading</t></rPh></text></comment></commentList></comments>').encode()})
    assert found(parse("a.xlsx", data)) == ["Comment on cell B3 (1200) by Asha Rao: Approved"]


def test_threads_keep_their_replies_and_hide_the_copy():
    p = parse("a.xlsx", threaded(
        thread("B3", 10, "Is this final?"), thread("A2", 20, "Which tea?", 2), thread("B3", 11, "Yes, signed", 2, 10),
        thread("B3", 12, "Thanks", 1, 10),
        old=[("B3", LEGACY + "Is this final?", "tc={10}"), ("A3", "Blue only", "Ravi")]))
    assert found(p) == ["Comment on cell A2 (Tea) by Ravi: Which tea?", "Comment on cell A3 (Ink) by Ravi: Blue only",
                        "Comment on cell B3 (1200) by Asha Rao: Is this final?\nReply by Ravi: Yes, signed\nReply by Asha Rao: Thanks"]
    assert not p.warnings


def test_people_who_are_not_listed_are_left_out():
    p = parse("a.xlsx", threaded(thread("B3", 10, "Final?", 5), thread("B3", 11, "Yes", 6, 10)))
    assert found(p) == ["Comment on cell B3 (1200): Final?\nReply: Yes"]


def test_damaged_threads_fall_back_to_the_copy():
    p = parse("a.xlsx", threaded(old=[("B3", LEGACY + "Is this final?", "tc={10}"), ("A2", "Green", "Ravi")],
                                 xml="<ThreadedComments><threaded"))
    assert found(p) == ["Comment on cell A2 (Tea) by Ravi: Green", "Comment on cell B3 (1200): Is this final?"]
    assert p.blocks[0].text.endswith("Ink | 1200") and len(p.warnings) == 1 and "Costs" in p.warnings[0]


LINKS = (f'<Relationships xmlns="{RELS}"><Relationship Id="r1" Type="{OFFICE}/comments" Target="../gone.xml"/>'
         '</Relationships>')


@pytest.mark.parametrize("part,content", [
    ("xl/comments/comment1.xml", "<broken"), ("xl/worksheets/_rels/sheet1.xml.rels", LINKS),
    ("xl/worksheets/_rels/sheet1.xml.rels", '<!DOCTYPE a [<!ENTITY b "c">]>' + LINKS)], ids=["damaged", "missing", "unsafe links"])
def test_damaged_notes_never_lose_the_cells(part, content):
    p = parse("a.xlsx", add(saved(book([("B3", "Approved", "Ravi")])), {part: content}))
    assert p.blocks[0].text.endswith("Ink | 1200") and not found(p)
    assert any("comments" in w for w in p.warnings)


def test_notes_on_hidden_sheets_merged_cells_and_sheets_without_cells():
    w = book([("B2", "On a merged cell", "Ravi")])
    w.active.merge_cells("B2:C2")
    for title, state in (("Old", "hidden"), ("Plain", "visible")):
        s = w.create_sheet(title)
        s.sheet_state = state
    w["Old"]["C4"].comment = Comment("Kept for audit", "Ravi")
    p = parse("a.xlsx", saved(w))
    assert [(b.section, b.text) for b in p.blocks[1:]] == [
        ("Sheet: Costs", "Comment on cell B2 (12) by Ravi: On a merged cell"),
        ("Sheet: Old", "Comment on cell C4 by Ravi: Kept for audit")]


def test_limits_on_rows_and_comments(monkeypatch):
    monkeypatch.setattr(parsers, "MAX_ROWS", 2)
    p = parse("a.xlsx", saved(book([("A3", "Past the last row", "Ravi")], [["a"], ["b"], ["c"], ["d"]])))
    assert p.blocks[0].text == "a\nb" and "Past the last row" in found(p)[0] and len(p.warnings) == 1
    p = parse("a.xlsx", saved(book([(f"A{n}", f"Note {n}", "Ravi") for n in (1, 2, 3)], [["a"]])))
    assert len(found(p)) == 2 and "first 2 comments" in p.warnings[0]


def test_a_comment_is_found_by_keyword_search(api):
    api.add("costs.xlsx", threaded(thread("B3", 10, "Approved by the steering committee"), thread("B3", 11, "Until zephyr ends", 2, 10)))
    api.add("other.txt", "Nothing to see")
    for question in ("steering committee", "zephyr"):
        hits = api.call("POST", "/search", json={"question": question, "mode": "keyword"}).json()["results"]
        assert hits and hits[0]["filename"] == "costs.xlsx" and "B3" in hits[0]["text"]
