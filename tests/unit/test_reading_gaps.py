"""Clause numbers, pictures inside files, displayed number formats, and scripts without spaces."""
import io

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from PIL import Image, ImageDraw, ImageFont

from app.chunking.chunkers import chunk_blocks
from app.ingestion import pictures
from app.ingestion.parsers import _pattern, parse
from app.interfaces import Block

NS = nsdecls("w")


def texts(p):
    return "\n".join(b.text for b in p.blocks)


def saved(doc):
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def level(n, style, text, start=1, extra=""):
    return (f'<w:lvl w:ilvl="{n}"><w:start w:val="{start}"/><w:numFmt w:val="{style}"/>{extra}'
            f'<w:lvlText w:val="{text}"/></w:lvl>')


LEGAL = [level(0, "decimal", "%1."), level(1, "decimal", "%1.%2"), level(2, "lowerLetter", "(%3)"), level(3, "lowerRoman", "(%4)")]


def numbered(levels, items, nums=("",), change=None):
    """items: (text, list number or None, level)."""
    d = Document()
    root = d.part.numbering_part.element
    for c in list(root):
        root.remove(c)
    root.append(parse_xml(f'<w:abstractNum {NS} w:abstractNumId="0">{"".join(levels)}</w:abstractNum>'))
    for n, override in enumerate(nums, 1):
        root.append(parse_xml(f'<w:num {NS} w:numId="{n}"><w:abstractNumId w:val="0"/>{override}</w:num>'))
    for text, num, lvl in items:
        p = d.add_paragraph(text)
        if num is not None:
            p._p.get_or_add_pPr().append(parse_xml(f'<w:numPr {NS}><w:ilvl w:val="{lvl}"/><w:numId w:val="{num}"/></w:numPr>'))
    if change:
        change(d)
    return parse("a.docx", saved(d))


def picture(text, size=(900, 160), font=44, kind="PNG", name=None):
    im = Image.new("RGB", size, "white")
    face = ImageFont.truetype(name, font) if name else ImageFont.load_default(font)
    ImageDraw.Draw(im).text((30, 40), text, fill="black", font=face)
    out = io.BytesIO()
    im.save(out, kind)
    return out.getvalue()


# ---------- clause numbers ----------
def test_clause_numbers_follow_the_list_rules():
    p = numbered(LEGAL, [("Fees", 1, 0), ("Payment", 1, 1), ("Late payment", 1, 1), ("Interest", 1, 2), ("Costs", 1, 2),
                         ("Rate", 1, 3), ("Term", 1, 0), ("Notice", 1, 1), ("plain", None, 0), ("Exit", 1, 1)])
    assert [b.text for b in p.blocks] == ["1. Fees", "1.1 Payment", "1.2 Late payment", "(a) Interest", "(b) Costs", "(i) Rate",
                                          "2. Term", "2.1 Notice", "plain", "2.2 Exit"]
    assert not p.warnings


@pytest.mark.parametrize("levels,nums,items,expected", [
    ([level(0, "upperRoman", "Article %1"), level(1, "decimalZero", "Section %1.%2", extra="<w:isLgl/>")], ("",),
     [("a", 1, 0), ("b", 1, 1)], ["Article I a", "Section 1.01 b"]),
    ([level(0, "lowerLetter", "%1)", 26)], ("",), [("a", 1, 0), ("b", 1, 0)], ["z) a", "aa) b"]),
    ([level(0, "ordinal", "%1", 11)], ("",), [("a", 1, 0)], ["11th a"]),
    (LEGAL, ("", ""), [("a", 1, 0), ("b", 2, 0), ("c", 1, 0)], ["1. a", "2. b", "3. c"]),  # two names for one list
    (LEGAL, ("", '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>'),
     [("a", 1, 0), ("b", 1, 0), ("c", 2, 0), ("d", 2, 0)], ["1. a", "2. b", "1. c", "2. d"]),
    ([level(0, "bullet", "\uf0b7")], ("",), [("a", 1, 0)], ["a"]),
])
def test_list_styles(levels, nums, items, expected):
    assert [b.text for b in numbered(levels, items, nums).blocks] == expected


def test_numbers_from_heading_styles_reach_the_section():
    d = Document()
    root = d.part.numbering_part.element
    for c in list(root):
        root.remove(c)
    root.append(parse_xml(f'<w:abstractNum {NS} w:abstractNumId="0">' + level(0, "decimal", "%1", extra='<w:pStyle w:val="Heading1"/>')
                          + level(1, "decimal", "%1.%2", extra='<w:pStyle w:val="Heading2"/>') + "</w:abstractNum>"))
    root.append(parse_xml(f'<w:num {NS} w:numId="1"><w:abstractNumId w:val="0"/></w:num>'))
    for name in ("Heading 1", "Heading 2"):  # the level is known only from the list itself
        d.styles[name].element.get_or_add_pPr().append(parse_xml(f'<w:numPr {NS}><w:numId w:val="1"/></w:numPr>'))
    d.add_heading("Intro", 1)
    d.add_heading("Fees", 1)
    d.add_heading("Late payment", 2)
    d.add_paragraph("Interest is due.")
    assert parse("a.docx", saved(d)).blocks[-1].section == "2 Fees > 2.1 Late payment"


def test_numbers_in_tables_and_unclear_numbers():
    def table(d):
        cell = d.add_table(1, 2).rows[0].cells[0]
        cell.paragraphs[0].text = "in a cell"
        cell.paragraphs[0]._p.get_or_add_pPr().append(
            parse_xml(f'<w:numPr {NS}><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'))
    assert "2. in a cell" in texts(numbered(LEGAL, [("a", 1, 0)], change=table))
    p = numbered(LEGAL, [("a", 1, 1), ("b", 1, 0)])
    assert p.blocks[0].text == "1.1 a" and "may differ" in p.warnings[0]


def test_a_clause_number_stays_with_its_clause():
    text = " ".join(f"{n}. " + "The supplier must repair the pump without delay. " * 3 for n in range(1, 40))
    _, chunks = chunk_blocks([Block(text)], 64, 0)
    assert not any(c.text.rstrip()[-3:].strip(" .").isdigit() for c in chunks)


# ---------- pictures ----------
def test_pictures_in_word_powerpoint_and_excel():
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as SheetImage
    from pptx import Presentation
    d = Document()
    d.add_heading("Limits", 1)
    for _ in range(2):  # the same picture twice is read once
        d.add_picture(io.BytesIO(picture("Maximum load 4827 kg")))
    s = Presentation()
    slide = s.slides.add_slide(s.slide_layouts[6])
    slide.shapes.add_picture(io.BytesIO(picture("Maximum load 4827 kg", kind="JPEG")), 0, 0)
    w = Workbook()
    w.active["A1"] = "x"
    w.active.add_image(SheetImage(io.BytesIO(picture("Maximum load 4827 kg"))), "C3")
    for name, doc in (("a.docx", d), ("a.pptx", s), ("a.xlsx", w)):
        p = parse(name, saved(doc))
        assert texts(p).count("4827") == 1, name
        assert p.warnings == ["Text recognition was used on 1 picture; check important numbers"]
    assert parse("a.docx", saved(d)).blocks[-1].section == "Limits"


def test_excel_text_boxes():
    import zipfile

    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as SheetImage
    w = Workbook()
    w.active["A1"] = "x"
    w.active.add_image(SheetImage(io.BytesIO(picture("Any"))), "C3")
    box = ('<xdr:sp xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><xdr:txBody><a:p><a:r><a:t>Prices exclude tax'
           "</a:t></a:r></a:p></xdr:txBody></xdr:sp>")
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(saved(w))) as old, zipfile.ZipFile(out, "w") as new:
        for n in old.namelist():
            data = old.read(n)
            if n.startswith("xl/drawings/drawing"):
                tag = data.decode().split("<", 2)[-1].split(":", 1)[0] if b"xdr:" not in data else "xdr"
                sheet = 'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"'
                at = data.rindex(b"</")
                data = data[:at] + box.replace("<xdr:sp ", f"<xdr:sp {sheet} ", 1).encode() + data[at:]
                assert tag
            new.writestr(n, data)
    p = parse("a.xlsx", out.getvalue())
    assert any(b.text == "Prices exclude tax" and b.section == "Sheet: Sheet" for b in p.blocks)


def pdf(draw, pages=1, rotate=0):
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=(595, 842))
    for n in range(pages):
        c.setPageRotation(rotate)
        for i in range(12):
            c.drawString(50, 790 - 16 * i, f"Typed line {i} of page {n + 1} with ordinary words in it.")
        draw(c, ImageReader)
        c.showPage()
    c.save()
    return out.getvalue()


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_small_pictures_in_a_pdf(rotate):
    data = pdf(lambda c, R: c.drawImage(R(io.BytesIO(picture("Torque limit 4827"))), 60, 200, 300, 53), 2, rotate)
    p = parse("a.pdf", data)
    if rotate in (0,):
        assert p.warnings == ["Text recognition was used on 1 picture; check important numbers"]
    assert texts(p).count("4827") == 1 and next(b.page for b in p.blocks if "4827" in b.text) == 1


def test_ordinary_photos_give_no_text_and_no_warning():
    import random
    rng = random.Random(1)
    im = Image.new("RGB", (400, 300), (90, 120, 160))
    d = ImageDraw.Draw(im)
    for _ in range(300):
        x, y = rng.randint(0, 400), rng.randint(0, 300)
        d.ellipse((x, y, x + rng.randint(5, 60), y + rng.randint(5, 60)), fill=tuple(rng.randint(0, 255) for _ in range(3)))
    raw = io.BytesIO()
    im.save(raw, "PNG")
    doc = Document()
    doc.add_paragraph("Our office")
    doc.add_picture(io.BytesIO(raw.getvalue()))
    p = parse("a.docx", saved(doc))
    assert texts(p).strip() == "Our office" and p.warnings == []


def test_sideways_scans_are_read():
    im = Image.new("RGB", (1240, 1754), "white")
    face = ImageFont.load_default(34)
    for i in range(24):
        ImageDraw.Draw(im).text((90, 90 + 60 * i), f"Line {i}: the annual inspection fee is 4827 dollars", fill="black", font=face)
    out = io.BytesIO()
    im.rotate(90, expand=True).save(out, "PDF", resolution=150)
    assert texts(parse("a.pdf", out.getvalue())).count("annual inspection fee") > 20


def test_large_picture_without_text_is_reported_once():
    blank = io.BytesIO()
    Image.new("RGB", (900, 900), (200, 210, 220)).save(blank, "PNG")
    p = parse("a.pdf", pdf(lambda c, R: c.drawImage(R(io.BytesIO(blank.getvalue())), 0, 0, 595, 590), 2))
    assert p.warnings == ["Large pictures on page(s) 1, 2 gave no readable text; check them if they contain any"]


def test_picture_problems_are_named(monkeypatch):
    d = Document()
    d.add_heading("Plan", 1)
    d.add_picture(io.BytesIO(picture("Some text")))
    part = next(r.target_part for r in d.part.rels.values() if r.reltype.endswith("/image"))
    good = part._blob
    part._blob = b"not a picture"
    assert "format that cannot be read: Plan" in parse("a.docx", saved(d)).warnings[0]
    part._blob = good
    monkeypatch.setattr(pictures, "SECONDS", -1)
    assert "skipped" in parse("a.docx", saved(d)).warnings[0]


# ---------- number formats ----------
@pytest.mark.parametrize("value,code,shown", [
    (0.5, "# ?/?", "0.5 (shown as 1/2)"), (1.25, "# ?/?", "1.25 (shown as 1 1/4)"), (2.375, "# ?/8", "2.375 (shown as 2 3/8)"),
    (0.5, "# ?/4", "0.5 (shown as 2/4)"), (3, "# ?/?", None), (1.999, "# ?/?", "1.999 (shown as 2)"),
    (1234567, '#,##0.0,,"M"', "1234567 (shown as 1.2M)"), (1234567, "$#,##0,", "1234567 (shown as $1,235)"),
    (5551234567, "(000) 000-0000", "(555) 123-4567"), (915551234567, "(000) 000-0000", "(91555) 123-4567"),
    (5551234, "[<=9999999]###-####;(###) ###-####", "555-1234"), (5551234567, "[<=9999999]###-####;(###) ###-####", "(555) 123-4567"),
    (12345678, "000-00-0000", "012-34-5678"), (1250, "#,##0.00", None), (12, "General", None), (-0.5, "# ?/?", None),
])
def test_number_patterns(value, code, shown):
    assert _pattern(value, code) == shown


# ---------- scripts without spaces ----------
CHINESE = "纳税人应当在次月十五日之前缴纳增值税。逾期未缴纳的，每日加收滞纳金。发票必须保存十年。"


@pytest.mark.parametrize("question,name", [
    ("增值税什么时候缴纳？", "a.txt"), ("滞纳金", "a.txt"), ("税", "a.txt"), ("保存", "a.txt"), ("仓库", "b.txt"), ("消火器", "c.txt"),
    ("อาคาร", "d.txt"), ("KP110的压力", "b.txt")])
def test_keyword_search_without_spaces(api, question, name):
    for n, text in {"a.txt": CHINESE, "b.txt": "仓库温度不得超过二十五度。KP110泵的最大压力是6巴。", "c.txt": "消火器は出口の横にあります。",
                    "d.txt": "ห้ามสูบบุหรี่ในอาคารทุกแห่ง"}.items():
        api.add(n, text)
    hits = api.call("POST", "/search", json={"question": question, "mode": "keyword"}).json()["results"]
    assert hits and hits[0]["filename"] == name


def test_words_cross_line_breaks_and_wide_digits_match(api):
    api.add("a.txt", "本合同自签订之日起生\n效，编号２０２６。")
    for q in ("生效", "2026"):
        assert api.call("POST", "/search", json={"question": q, "mode": "keyword"}).json()["results"], q


def test_chinese_is_cut_after_sentences():
    _, chunks = chunk_blocks([Block(CHINESE * 20)], 64, 0)
    assert len(chunks) > 5 and all(c.text.endswith("。") for c in chunks)


def test_figures_next_to_chinese_characters_count_as_evidence():
    from app.generation.checks import Evidence, figures
    assert all(Evidence("增值税税率为13%，自2024年起。").has(f) for f in figures("The rate is 13% from 2024."))


def test_recognised_chinese_has_no_added_spaces():
    fonts = ["/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"]
    import os
    import pytesseract
    font = next((f for f in fonts if os.path.exists(f)), None)
    if not font or "chi_sim" not in pytesseract.get_languages():
        pytest.skip("Chinese font or recognition data is not installed")
    p = parse("a.png", picture("增值税税率为百分之十三", name=font), ocr_languages="chi_sim")
    assert "增值税" in texts(p)
