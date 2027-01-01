"""One test or more for each parser finding in docs/REVIEW.md, named after the finding."""
import io
import json
import re
import time
import zipfile

import pytest

from app.ingestion.parsers import parse
from tests.unit.test_text import make_pdf, office, texts


def rezip(data, change):
    """Rewrite parts of an Office file: {path: function or new bytes}."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for n in old.namelist():
            new.writestr(n, change[n](old.read(n)) if n in change else old.read(n))
    return out.getvalue()


def saved(obj):
    out = io.BytesIO()
    obj.save(out)
    return out.getvalue()


def word(body, doc=None):
    """A Word file whose body holds this XML."""
    from docx import Document
    return rezip(saved(doc or Document()), {"word/document.xml": lambda x: re.sub(
        rb"<w:body>", b"<w:body>" + body.encode(), x, count=1)})


def scan(text, footer="", size=(1000, 1400), also=""):
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    im = Image.new("RGB", size, "white")
    ImageDraw.Draw(im).text((60, 300), text, fill="black", font=ImageFont.load_default(56))
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=(595, 842))
    c.drawImage(ImageReader(im), 0, 0, 595, 842)
    c.drawString(60, 20, footer)
    for n, line in enumerate(filter(None, also.split("\n"))):
        c.drawString(60, 800 - 20 * n, line)
    c.save()
    return out.getvalue()


def run(text):
    return f"<w:r><w:t xml:space='preserve'>{text}</w:t></w:r>"


def para(inner):
    return f"<w:p>{inner}</w:p>"


def test_h3_tracked_insertions_controls_and_nested_tables_are_read():
    inner = f"<w:tbl><w:tr><w:tc>{para(run('Grade B'))}</w:tc><w:tc>{para(run('41 days'))}</w:tc></w:tr></w:tbl>"
    p = parse("a.docx", word(
        para(run("The penalty is ") + "<w:del>" + "<w:r><w:delText>4,000</w:delText></w:r></w:del>"
             + f"<w:ins>{run('5,000 euros per day')}</w:ins>")
        + f"<w:sdt><w:sdtContent>{para(run('Approved by Asha'))}</w:sdtContent></w:sdt>"
        + para(run("Signed: ") + f"<w:sdt><w:sdtContent>{run('12 May')}</w:sdtContent></w:sdt>")
        + f"<w:tbl><w:tr><w:tc>{para(run('Outer'))}{inner}{para('')}</w:tc></w:tr></w:tbl>"))
    for expected in ("The penalty is 5,000 euros per day", "Approved by Asha", "Signed: 12 May", "Outer",
                     "Grade B | 41 days"):
        assert expected in texts(p)
    assert "4,000" not in texts(p) and len(p.warnings) == 1 and '"4,000"' in p.warnings[0]


def test_h3_text_boxes_headers_and_raised_digits_are_read():
    from docx import Document
    d = Document()
    d.sections[0].header.paragraphs[0].text = "Draft for review"
    r = d.add_paragraph("Flow is 10").add_run("3")
    r.font.superscript = True
    p = parse("a.docx", word(para(
        "<w:r><w:pict><v:textbox xmlns:v='urn:schemas-microsoft-com:vml'><w:txbxContent>" + para(run("Keep below 40 C"))
        + "</w:txbxContent></v:textbox></w:pict></w:r>"), d))
    assert "Keep below 40 C" in texts(p) and "Flow is 10³" in texts(p) and "Draft for review" in texts(p)
    assert not p.warnings


def test_h3_notes_and_comments_are_read():
    from docx import Document
    d = Document()
    d.add_comment(d.add_paragraph("Pay is 4200").runs, "Check this with Ravi", author="A")
    assert "Comment: Check this with Ravi" in texts(parse("a.docx", saved(d)))


def test_h4_wrong_sheet_size_does_not_hide_rows():
    from openpyxl import Workbook
    w = Workbook()
    for row in (["Item", "Cost"], ["Tea", 12], ["Ink", 30], ["Pen", 7]):
        w.active.append(row)
    data = rezip(saved(w), {"xl/worksheets/sheet1.xml": lambda x: re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="A1"', x)})
    p = parse("a.xlsx", data)
    assert p.blocks[0].text == "Item | Cost\nTea | 12\nInk | 30\nPen | 7" and not p.warnings


def test_h4_formulas_without_a_result_are_named():
    from openpyxl import Workbook
    w = Workbook()
    w.active.title = "Costs"
    for row in (["Total", "=SUM(B2:B3)"], ["Tea", 12], ["Blank", "=IF(1,\"\")"], ["Done", "=2+2"]):
        w.active.append(row)
    data = rezip(saved(w), {"xl/worksheets/sheet1.xml": lambda x: re.sub(rb"(2\+2</f>)<v></v>", rb"\1<v>4</v>", x).replace(
        b'<c r="B3">', b'<c r="B3" t="str">')})  # Excel marks an empty text result this way
    p = parse("a.xlsx", data)
    assert "Total | =SUM(B2:B3)" in p.blocks[0].text and "Done | 4" in p.blocks[0].text
    assert len(p.warnings) == 1 and "Costs" in p.warnings[0] and "B1" in p.warnings[0] and "B3" not in p.warnings[0]


def test_h5_scanned_page_with_a_typed_footer_is_read():
    p = parse("a.pdf", scan("Invoice total 4827 dollars", "Scanned with ScanApp on 2026-01-02"))
    assert "4827" in texts(p) and "ScanApp" in texts(p) and any("recognition" in w for w in p.warnings)


def test_h5_searchable_scans_are_not_read_twice(monkeypatch):
    from app.ingestion import parsers
    monkeypatch.setattr(parsers, "recognise", lambda *a: pytest.fail("this page already has its text"))
    p = parse("a.pdf", scan("Invoice", also="\n".join(f"Line {n} of the recognised text" for n in range(38))))
    assert "Line 37" in texts(p) and not p.warnings


def test_h5_pictures_left_unread_are_named(monkeypatch):
    from app.ingestion import parsers
    monkeypatch.setattr(parsers, "SECONDS", -1)
    p = parse("a.pdf", scan("Invoice total 4827 dollars", "Scanned with ScanApp on 2026-01-02"))
    assert any("not read on page(s) 1" in w for w in p.warnings)


def test_h5_every_tiff_page_is_read():
    from PIL import Image, ImageDraw, ImageFont
    pages = []
    for text in ("Invoice total 4827 dollars", "Second page says 6193", ""):
        pages.append(Image.new("RGB", (1200, 300), "white"))
        ImageDraw.Draw(pages[-1]).text((40, 100), text, fill="black", font=ImageFont.load_default(60))
    out = io.BytesIO()
    pages[0].save(out, "TIFF", save_all=True, append_images=pages[1:])
    p = parse("a.tiff", out.getvalue())
    assert [b.page for b in p.blocks] == [1, 2] and "6193" in p.blocks[1].text
    assert any("Page 3" in w for w in p.warnings)


def test_h6_words_split_in_a_pdf_are_joined():
    p = parse("a.pdf", make_pdf([["Keep the emer-", "gency exit clear. Use pump KP-", "110 in a well-", "known place."]]))
    for expected in ("emergency exit", "KP-110", "well-known"):
        assert expected in texts(p)
    assert "\ufffe" not in texts(p)
    p = parse("a.pdf", make_pdf([["Ask the sub-", "contractor."], ["The sub-contractor is paid."]]))
    assert p.blocks[0].text == "Ask the sub-contractor."


@pytest.mark.parametrize("html,expected", [
    ("<div>Price 5<p>6 units left</p></div>", "Price 5\n6 units left"),
    ("<dl><dt>Pressure</dt><dd>12 bar</dd></dl>", "Pressure\n12 bar"),
    ("<select><option>10</option><option>20</option></select>", "10\n20"),
    ("<header>1</header><footer>2</footer><figure>3<figcaption>4</figcaption></figure>", "1\n2\n3\n4"),
    ("<p>KP<b>110</b> costs 1,<i>500</i></p>", "KP110 costs 1,500"), ("<p>10<sup>3</sup></p>", "10³")])
def test_h8_blocks_are_separated_and_inline_text_is_not(html, expected):
    assert texts(parse("a.html", html.encode())) == expected


def test_m7_different_last_lines_are_kept():
    pages = [["ACME Bank", f"Statement for customer {n * 7} with some text", f"Balance due: 1,{n}34.56 euros"]
             for n in range(1, 6)]
    p = parse("a.pdf", make_pdf(pages))
    assert all(page[2] in texts(p) for page in pages)
    assert "ACME" not in texts(p) and len(p.warnings) == 1 and '"ACME Bank"' in p.warnings[0]


def test_m7_page_numbers_are_still_left_out():
    words = ["pumps", "leave", "travel", "safety", "stock"]
    p = parse("a.pdf", make_pdf([[f"This page is about {w} and more", f"Page {n} of 9"] for n, w in enumerate(words, 3)]))
    assert "of 9" not in texts(p) and '"Page 3 of 9" (and other page numbers)' in p.warnings[0]


def test_m8_powerpoint_charts_are_read():
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    s, data = Presentation(), CategoryChartData(number_format="0.0%")
    data.categories = ["North", "South"]
    data.add_series("Share", (0.415, 0.585))
    slide = s.slides.add_slide(s.slide_layouts[5])
    slide.shapes.title.text = "Sales"
    slide.shapes.add_chart(XL_CHART_TYPE.PIE, 0, 0, 3000000, 3000000, data)
    p = parse("a.pptx", saved(s))
    assert "North | 41.5%" in texts(p) and "South | 58.5%" in texts(p) and not p.warnings
    assert next(b.page for b in p.blocks if "North" in b.text) == 1


def test_m8_filled_form_fields_are_read():
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out)
    c.drawString(60, 700, "Application form for a parking permit")
    c.acroForm.textfield(name="plate", tooltip="Number plate", value="KA 05 1234", x=60, y=600)
    c.acroForm.textfield(name="empty", x=60, y=500)
    c.acroForm.checkbox(name="electric", checked=True, x=60, y=450)
    c.acroForm.checkbox(name="diesel", checked=False, x=60, y=400)
    c.save()
    p = parse("a.pdf", out.getvalue())
    assert "Number plate: KA 05 1234" in texts(p) and "electric: Yes" in texts(p)
    assert "empty" not in texts(p) and "diesel" not in texts(p)


def test_m8_table_captions_and_navigation_are_read():
    p = parse("a.html", b"<nav><a>Home</a><a>Prices</a></nav><h1>Limits</h1><table><caption>Limits in PSI, not bar</caption>"
                        b"<tr><th>Pump</th><th>Max</th></tr><tr><td>A</td><td>90</td></tr></table>")
    table = next(b for b in p.blocks if b.kind == "table")
    assert table.text == "Limits in PSI, not bar\nPump | Max\nA | 90" and table.header == "Limits in PSI, not bar\nPump | Max"
    assert next(b.text for b in p.blocks if b.section == "Navigation").startswith("Home")


def test_m8_json_keeps_repeated_keys_and_numbers_as_written():
    p = parse("a.json", b'{"a": {"rate": 1.10, "rate": 2}, "big": 1e400, "id": 12345678901234567890.0, "ok": true, "e": {}}')
    assert p.blocks[0].text.splitlines() == ["a.rate: 1.10", "a.rate: 2", "big: 1e400", "id: 12345678901234567890.0",
                                             "ok: true", "e: {}"]
    assert len(p.warnings) == 1 and '"a.rate"' in p.warnings[0]


def test_m9_later_quotes_do_not_shift_csv_columns():
    head = "".join(f'"row {n}",{n}\n' for n in range(500))
    p = parse("a.csv", (head + '"he said ""stop, now"" ok",77\n').encode())
    assert p.blocks[0].text.endswith('he said "stop, now" ok | 77')


def test_m10_hyphens_outside_pdfs_and_inline_tags_are_unchanged():
    assert texts(parse("a.txt", b"a well-\nknown man will re-\nsign")) == "a well-\nknown man will re-\nsign"
    p = parse("a.html", b"<h2>KP<b>110</b></h2><table><tr><td>KP<b>110</b></td><td>1,<i>500</i></td></tr>"
                        b"<tr><td>a<br>b</td><td><p>1</p><p>2</p></td></tr></table>")
    assert p.blocks[0].text == "KP110" and p.blocks[1].text == "KP110 | 1,500\na b | 1 2"


@pytest.mark.parametrize("line,section", [
    ("## Using C#", "Using C#"), ("## Closed ##", "Closed"), ("## Closed ##   ", "Closed"), ("## C# and F# #", "C# and F#")])
def test_l5_heading_marks(line, section):
    assert parse("a.md", f"{line}\ntext".encode()).blocks[0].section == section


@pytest.mark.parametrize("name,data", [
    ("a.json", b'{"name": "x\\ud800y", "\\udfff": 1}'), ("a.txt", "before \ud800 after".encode("utf-16", "surrogatepass")),
    ("a.txt", "before \ud800 after".encode("utf-8", "surrogatepass")), ("a.xml", b"<a>before &#xD800; after</a>")])
def test_l2_half_a_unicode_pair_does_not_fail_the_file(name, data):
    p = parse(name, data)
    json.dumps([texts(p), p.warnings], ensure_ascii=False).encode()
    assert p.warnings and ("before" in texts(p) or "name: x\ufffdy" in texts(p))


def test_l7_number_formats_are_shown():
    from openpyxl import Workbook
    w = Workbook()
    for n, (value, code) in enumerate([
            (0.05, "0%"), (0.0725, "0.0%"), (-0.5, "0%"), (12.5, '0.0 "bar"'), (1250, '[$€-407]#,##0.00;[Red]-[$€-407]#,##0.00'),
            (-3, '"$"#,##0'), (42, "00000"), (1500000, '0.0,,"M"'), (1250, "#,##0"), (0.5, "# ?/?"), (7, "General")], 1):
        w.active.cell(n, 1, value).number_format = code
    p = parse("a.xlsx", saved(w))
    assert p.blocks[0].text.splitlines() == ["5%", "7.25%", "-50%", "12.5 bar", "€1250", "-$3", "00042", "1500000 (shown as 1.5M)", "1250",
                                             "0.5 (shown as 1/2)", "7"]


def test_ordinary_files_have_no_warnings():
    for name, data in office().items():
        assert parse(f"a.{name}", data).warnings == []


@pytest.mark.parametrize("name,make", [
    ("a.md", lambda n: "# a" + " " * n * 40 + "b"), ("a.md", lambda n: "# a\n\nb\n" * n),
    ("a.html", lambda n: "<h2>x</h2><p>y</p>" * n), ("a.html", lambda n: "<div>" * n + "x"),
    ("a.html", lambda n: "<table><tr><td>" * (n // 20) + "x"), ("a.html", lambda n: "<table><tr>" + "<td>1" * n),
    ("a.csv", lambda n: 'a,"b ""c"" d",3\n' * n), ("a.json", lambda n: json.dumps({str(i): i for i in range(n)})),
    ("a.txt", lambda n: "a-\n" * n * 5), ("a.json", lambda n: '["' + "\\ud800" * n + '"]')])
def test_time_grows_with_size_and_no_faster(name, make):
    def seconds(n):
        data = make(n).encode()
        start = time.process_time()
        parse(name, data)
        return time.process_time() - start
    seconds(10)
    small, large = min(seconds(4000) for _ in range(3)), seconds(32_000)
    assert large < 24 * max(small, 0.05)  # 8 times the input; quadratic would be 64
