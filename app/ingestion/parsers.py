"""Turn files into ordered text blocks with page and section. Anything lost is a warning."""
from __future__ import annotations

import csv
import io
import json
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from app.interfaces import Block, Parsed

VERSION = "2"
CODE = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".h", ".cpp", ".cs", ".rb", ".php",
        ".sh", ".sql", ".yaml", ".yml", ".toml", ".kt", ".swift", ".css"}
IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
OFFICE = {".docx", ".xlsx", ".pptx"}
SUPPORTED = {".pdf", ".doc", ".txt", ".md", ".html", ".htm", ".csv", ".json", ".xml"} | OFFICE | CODE | IMAGES
MAX_UNZIPPED = 300 * 1024 * 1024
MAX_ROWS = 50_000


class ParseError(Exception):
    """The file cannot be read. The message is shown to the user."""


def check_type(name: str, data: bytes) -> str:
    """Return the extension if the content plausibly matches it, otherwise raise."""
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED:
        raise ParseError(f"'{ext or 'no extension'}' files are not supported")
    if not data.strip():
        raise ParseError("The file is empty")
    magic = {".pdf": b"%PDF", ".doc": b"\xd0\xcf\x11\xe0", ".png": b"\x89PNG", ".jpg": b"\xff\xd8",
             ".jpeg": b"\xff\xd8", ".webp": b"RIFF"} | dict.fromkeys(OFFICE, b"PK")
    if ext == ".pdf":
        ok = b"%PDF" in data[:1024]
    elif ext in (".tif", ".tiff"):
        ok = data[:2] in (b"II", b"MM")
    elif ext in magic:
        ok = data.startswith(magic[ext])
    else:
        ok = data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" not in data[:4096]
    if not ok:
        raise ParseError(f"The content does not look like a {ext} file")
    if ext in OFFICE:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                    raise ParseError("The file expands to an unsafe size")
        except zipfile.BadZipFile:
            raise ParseError("The file is damaged") from None
    return ext


def parse(name: str, data: bytes, max_pages: int = 1000, ocr_languages: str = "eng") -> Parsed:
    ext = check_type(name, data)
    try:
        if ext == ".pdf":
            out = _pdf(data, max_pages, ocr_languages)
        elif ext == ".docx":
            out = _docx(data)
        elif ext == ".doc":
            out = _docx(_doc_to_docx(data))
        elif ext == ".pptx":
            out = _pptx(data)
        elif ext == ".xlsx":
            out = _xlsx(data)
        elif ext in IMAGES:
            out = _image(data, ocr_languages)
        else:
            text, warnings = _decode(data)
            out = (_csv(text) if ext == ".csv" else _html(text) if ext in (".html", ".htm")
                   else _json(text) if ext == ".json" else _xml(data) if ext == ".xml"
                   else _markdown(text) if ext == ".md"
                   else Parsed([Block(text, kind="code")]) if ext in CODE else Parsed([Block(text)]))
            out.warnings[:0] = warnings
    except ParseError:
        raise
    except Exception as e:  # parsers raise many library-specific types on damaged input
        raise ParseError(f"The file could not be read ({type(e).__name__})") from e
    out.blocks = [b for b in (_clean(b) for b in out.blocks) if b.text]
    if not out.blocks:
        raise ParseError("No text was found in the file")
    return out


def _clean(b: Block) -> Block:
    text = b.text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "")
    if b.kind == "text":
        text = re.sub(r"(?<=\w)-\n(?=[a-z])", "", text)  # words split across lines
        text = re.sub(r"[ \t\u00a0]+", " ", text)
        text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n" if b.kind == "code" else None)
    return Block(text, b.page, " ".join(b.section.split())[:200], b.kind, b.header[:500])


def _decode(data: bytes) -> tuple[str, list[str]]:
    for enc in (["utf-16"] if data[:2] in (b"\xff\xfe", b"\xfe\xff") else []) + ["utf-8-sig"]:
        try:
            return data.decode(enc), []
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", "replace"), ["Text encoding was guessed; some characters may be wrong"]


def _table(rows: list[list], page=None, section="") -> Block | None:
    clean = [[" ".join(str("" if c is None else c).split()) for c in r] for r in rows]
    clean = [r for r in clean if any(r)]
    if not clean:
        return None
    lines = [" | ".join(r) for r in clean]
    return Block("\n".join(lines), page, section, "table", lines[0] if len(lines) > 1 else "")


def _ocr(image, languages: str) -> str:
    import pytesseract
    try:
        return pytesseract.image_to_string(image, lang=languages, timeout=60)
    except pytesseract.TesseractNotFoundError:
        raise ParseError("This needs text recognition, which is not installed on the server") from None
    except pytesseract.TesseractError:
        raise ParseError(f"Text recognition failed; check that the languages '{languages}' are installed") from None
    except RuntimeError:
        raise ParseError("Text recognition took too long") from None


def _pdf(data: bytes, max_pages: int, languages: str) -> Parsed:
    import pdfplumber
    import pypdfium2 as pdfium
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        raise ParseError("The PDF is password-protected" if "assword" in str(e) else "The PDF is damaged") from None
    warnings, pages, ocr = [], [], []
    try:
        if len(doc) > max_pages:
            raise ParseError(f"The PDF has {len(doc)} pages; the limit is {max_pages}")
        for n in range(len(doc)):
            page = doc[n]
            text = page.get_textpage().get_text_range()
            if len(text.strip()) < 20:
                try:
                    found = _ocr(page.render(scale=200 / 72).to_pil(), languages)
                    if len(found.strip()) > len(text.strip()):
                        text = found
                        ocr.append(n + 1)
                except ParseError as e:
                    warnings.append(f"Page {n + 1}: {e}")
                if not text.strip():
                    warnings.append(f"Page {n + 1}: no text found")
            pages.append(text)
    finally:
        doc.close()
    if ocr:
        warnings.append(f"Text recognition was used on page(s) {', '.join(map(str, ocr))}; check important numbers")
    blocks, repeated = [], _running_lines(pages)
    with pdfplumber.open(io.BytesIO(data)) as plumber:
        for n, text in enumerate(pages):
            lines = text.replace("\r\n", "\n").strip().split("\n")
            for edge in (0, -1):  # only the outermost lines: body text can share a header's shape
                if lines and _shape(lines[edge]) in repeated:
                    del lines[edge]
            blocks.append(Block("\n".join(lines), n + 1))
            if n + 1 in ocr:
                continue
            try:
                for rows in plumber.pages[n].extract_tables():
                    if len(rows) > 1 and len(rows[0]) > 1 and (t := _table(rows, n + 1)):
                        blocks.append(t)
            except Exception as e:  # noqa: BLE001 - the page text is already kept
                warnings.append(f"Page {n + 1}: tables could not be read ({type(e).__name__})")
            finally:
                plumber.pages[n].close()
    if repeated:
        warnings.append("Repeated page headers or footers were left out")
    return Parsed(blocks, warnings)


def _shape(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()))


def _running_lines(pages: list[str]) -> set[str]:
    """First and last lines that repeat on most pages: headers, footers, page numbers."""
    if len(pages) < 4:
        return set()
    seen: dict[str, int] = {}
    for text in pages:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        for shape in {_shape(ln) for ln in lines[:1] + lines[-1:]}:
            seen[shape] = seen.get(shape, 0) + 1
    return {s for s, n in seen.items() if n >= 0.7 * len(pages) and len(s) < 120}


def _docx(data: bytes) -> Parsed:
    from docx import Document
    from docx.table import Table
    blocks, trail = [], []
    for item in Document(io.BytesIO(data)).iter_inner_content():
        section = " > ".join(t for _, t in trail)
        if isinstance(item, Table):
            if t := _table([[c.text for c in r.cells] for r in item.rows], section=section):
                blocks.append(t)
            continue
        style = (item.style.name or "") if item.style else ""
        if (m := re.match(r"Heading (\d)", style)) and item.text.strip():
            trail = [x for x in trail if x[0] < int(m[1])] + [(int(m[1]), item.text.strip())]
            section = " > ".join(t for _, t in trail)
        blocks.append(Block(item.text, section=section))
    return Parsed(blocks)


def _doc_to_docx(data: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        src = Path(d, "in.doc")
        src.write_bytes(data)
        try:
            subprocess.run(["soffice", f"-env:UserInstallation=file://{d}/profile", "--headless", "--convert-to",
                            "docx", "--outdir", d, str(src)], capture_output=True, timeout=90, check=True)
            return Path(d, "in.docx").read_bytes()
        except FileNotFoundError:
            raise ParseError("Old .doc files cannot be converted on this server; save it as .docx") from None
        except (subprocess.SubprocessError, OSError):
            raise ParseError("The .doc file could not be converted") from None


def _pptx(data: bytes) -> Parsed:
    from pptx import Presentation
    blocks = []
    for n, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
        title = slide.shapes.title.text if slide.shapes.title is not None else f"Slide {n}"
        stack = list(slide.shapes)
        while stack:
            shape = stack.pop(0)
            if shape.shape_type == 6:  # group
                stack[:0] = list(shape.shapes)
            elif getattr(shape, "has_table", False) and shape.has_table:
                if t := _table([[c.text for c in r.cells] for r in shape.table.rows], n, title):
                    blocks.append(t)
            elif shape.has_text_frame:
                blocks.append(Block(shape.text_frame.text, n, title))
        if slide.has_notes_slide and (tf := slide.notes_slide.notes_text_frame) is not None:
            blocks.append(Block(tf.text, n, f"{title} (notes)"))
    return Parsed(blocks)


def _xlsx(data: bytes) -> Parsed:
    from openpyxl import load_workbook
    blocks, warnings = [], []
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            rows = []
            for n, row in enumerate(sheet.iter_rows(values_only=True)):
                if n >= MAX_ROWS:
                    warnings.append(f"Sheet '{sheet.title}': only the first {MAX_ROWS} rows were read")
                    break
                rows.append(list(row))
            if t := _table(rows, section=f"Sheet: {sheet.title}"):
                blocks.append(t)
    finally:
        book.close()
    return Parsed(blocks, warnings)


def _csv(text: str) -> Parsed:
    try:
        dialect = csv.Sniffer().sniff(text[:4096], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows, warnings = [], []
    for n, row in enumerate(csv.reader(io.StringIO(text), dialect)):
        if n >= MAX_ROWS:
            warnings.append(f"Only the first {MAX_ROWS} rows were read")
            break
        rows.append(row)
    t = _table(rows)
    return Parsed([t] if t else [], warnings)


def _html(text: str) -> Parsed:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(re.sub("[\uE000\uE001]", "", text), "html.parser")  # reserved as markers below
    for tag in soup(["script", "style", "noscript", "template", "nav"]):
        tag.decompose()
    blocks, trail = [], []
    for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "table", "pre"]):
        if el.name in ("table", "pre") and el.find_parent(["table", "pre"]):
            continue
        marker = soup.new_string(f"\n\uE000{len(blocks)}\uE001\n")
        if el.name == "table":
            rows = [[c.get_text(" ") for c in r.find_all(["td", "th"])] for r in el.find_all("tr")]
            blocks.append(_table(rows) or Block(""))
        elif el.name == "pre":
            blocks.append(Block(el.get_text(), kind="code"))
        else:
            blocks.append(Block(el.get_text(" ", strip=True), header=el.name[1]))  # heading marker
        el.replace_with(marker)
    for el in soup.find_all(["p", "div", "li", "br", "section", "article", "blockquote"]):
        el.append("\n")
    out, section = [], ""
    for part in re.split(r"(\uE000\d+\uE001)", soup.get_text()):
        if not (m := re.fullmatch(r"\uE000(\d+)\uE001", part)):
            out.append(Block(part, section=section))
            continue
        b = blocks[int(m[1])]
        if b.kind == "text" and b.header:
            level = int(b.header)
            trail = [x for x in trail if x[0] < level] + [(level, b.text)]
            section = " > ".join(t for _, t in trail)
            out.append(Block(b.text, section=section))
        else:
            out.append(Block(b.text, None, section, b.kind, b.header))
    return Parsed(out)


def _markdown(text: str) -> Parsed:
    blocks, trail, lines, kind, fence = [], [], [], "text", ""

    def flush():
        if lines:
            header = lines[0] if kind == "table" else ""
            blocks.append(Block("\n".join(lines), section=" > ".join(t for _, t in trail), kind=kind, header=header))
            lines.clear()
    for line in text.splitlines():
        mark = re.match(r"\s*(```+|~~~+)", line)
        if fence:
            lines.append(line)
            if mark and mark[1].startswith(fence):
                flush()
                fence, kind = "", "text"
            continue
        if mark:
            flush()
            fence, kind = mark[1], "code"
            lines.append(line)
            continue
        if m := re.match(r"(#{1,6})\s+(.+?)\s*#*$", line):
            flush()
            trail = [x for x in trail if x[0] < len(m[1])] + [(len(m[1]), m[2])]
            kind = "text"
        elif (new := "table" if line.lstrip().startswith("|") else "text") != kind:
            flush()
            kind = new
        lines.append(line)
    flush()
    return Parsed(blocks)


def _json(text: str) -> Parsed:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        return Parsed([Block(text, kind="code")], ["The JSON is not valid; it was indexed as plain text"])
    lines: list[str] = []

    def walk(value, path):
        if isinstance(value, (dict, list)) and value:
            for k, v in (value.items() if isinstance(value, dict) else enumerate(value)):
                walk(v, f"{path}.{k}" if path else str(k))
        else:
            lines.append(f"{path}: {value}" if path else str(value))
    walk(data, "")
    return Parsed([Block("\n".join(lines), kind="code")])


def _xml(data: bytes) -> Parsed:
    from defusedxml import ElementTree
    lines = []

    def walk(el, path):
        path = f"{path}/{el.tag.split('}')[-1]}"
        attrs = " ".join(f"{k.split('}')[-1]}={v}" for k, v in el.attrib.items())
        if (body := " ".join((el.text or "").split())) or attrs:
            lines.append(f"{path}: {' '.join(filter(None, (attrs, body)))}")
        for child in el:
            walk(child, path)
            if tail := " ".join((child.tail or "").split()):
                lines.append(f"{path}: {tail}")
    walk(ElementTree.fromstring(data), "")
    return Parsed([Block("\n".join(lines), kind="code")])


def _image(data: bytes, languages: str) -> Parsed:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 50_000_000
    with Image.open(io.BytesIO(data)) as im:
        if im.width * im.height > Image.MAX_IMAGE_PIXELS:
            raise ParseError("The image is too large")
        text = _ocr(im.convert("RGB"), languages)
    return Parsed([Block(text, 1)], ["Text recognition was used; check important numbers"])
