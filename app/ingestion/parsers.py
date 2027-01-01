"""Turn files into ordered text blocks with page and section. Anything known to be lost is a warning."""
from __future__ import annotations

import csv
import io
import json
import posixpath
import re
import subprocess
import tempfile
import time
import zipfile
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from app.ingestion.numbering import Numbering
from app.ingestion.pictures import SECONDS, OcrError, Pictures, recognise
from app.interfaces import Block, Parsed

VERSION = "5"
CODE = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".h", ".cpp", ".cs", ".rb", ".php",
        ".sh", ".sql", ".yaml", ".yml", ".toml", ".kt", ".swift", ".css"}
IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
OFFICE = {".docx", ".xlsx", ".pptx"}
SUPPORTED = {".pdf", ".doc", ".txt", ".md", ".html", ".htm", ".csv", ".json", ".xml"} | OFFICE | CODE | IMAGES
MAX_UNZIPPED = 300 * 1024 * 1024
MAX_ROWS = 50_000
SUPERSCRIPT = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")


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
            out = _docx(data, ocr_languages)
        elif ext == ".doc":
            out = _docx(_doc_to_docx(data), ocr_languages)
        elif ext == ".pptx":
            out = _pptx(data, ocr_languages)
        elif ext == ".xlsx":
            out = _xlsx(data, ocr_languages)
        elif ext in IMAGES:
            out = _image(data, max_pages, ocr_languages)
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
    out.blocks = [b for b in (_clean(b) for b in _mend(out)) if b.text]
    if not out.blocks:
        raise ParseError("No text was found in the file")
    return out


def _clean(b: Block) -> Block:
    text = b.text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "")
    if b.kind == "text":
        text = re.sub(r"[ \t\u00a0]+", " ", text)
        text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n" if b.kind == "code" else None)
    return Block(text, b.page, " ".join(b.section.split())[:200], b.kind, b.header[:500])


def _mend(out: Parsed) -> list[Block]:
    """Replace halves of Unicode pairs, which cannot be stored, and say where they were."""
    def fix(text: str) -> str:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    broken, blocks, places = re.compile("[\ud800-\udfff]"), [], []
    for b in out.blocks:
        if m := broken.search(b.text):
            near = " ".join(fix(b.text[max(0, m.start() - 30):m.start()]).split())
            places.append((f"page {b.page}, " if b.page else "") + f'after "{near}"')
        if any(map(broken.search, (b.text, b.section, b.header))):
            b = Block(fix(b.text), b.page, fix(b.section), b.kind, fix(b.header))
        blocks.append(b)
    out.warnings = [fix(w) if broken.search(w) else w for w in out.warnings]
    if places:
        out.warnings.append(f"Broken characters were replaced with \ufffd: {_some(places)}")
    return blocks


def _some(items: list[str], limit: int = 5) -> str:
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _quote(text: str) -> str:
    text = " ".join(text.split())
    return f'"{text[:100]}{"…" if len(text) > 100 else ""}"'


def _decode(data: bytes) -> tuple[str, list[str]]:
    wide = data[:2] in (b"\xff\xfe", b"\xfe\xff")
    for errors in ("strict", "surrogatepass"):  # _mend deals with what the second one lets through
        try:
            return data.decode("utf-16" if wide else "utf-8-sig", errors), []
        except UnicodeDecodeError:
            pass
    if wide:
        return data.decode("utf-16", "replace"), ["The text has broken characters, which were replaced with \ufffd"]
    return data.decode("cp1252", "replace"), ["Text encoding was guessed; some characters may be wrong"]


def _table(rows: list[list], page=None, section="", caption="") -> Block | None:
    clean = [[" ".join(str("" if c is None else c).split()) for c in r] for r in rows]
    clean = [r for r in clean if any(r)]
    if not clean:
        return Block(caption, page, section) if caption.strip() else None
    lines = [" | ".join(r) for r in clean]
    top = [" ".join(caption.split())] if caption.strip() else []
    return Block("\n".join(top + lines), page, section, "table",
                 "\n".join(top + lines[:1]) if len(lines) > 1 else "")


@lru_cache(1024)
def _format(code: str) -> tuple[str, str, int, bool]:
    """What a format adds to a number: text before, text after, zeros to pad to, and whether it is a percent."""
    plain = ("", "", 0, False)
    if code in ("General", "@") or re.match(r"\[[<>=]", code):
        return plain
    before, after, digits, percent = "", "", "", False
    for m in re.finditer(r'"([^"]*)"|\\(.)|[_*].|\[\$([^\]-]*)[^\]]*\]|\[[^\]]*\]|([#0?.,]+)|(.)', code):
        if m[5] == ";":  # the rest is for negative numbers, zero and text
            break
        if m[4]:
            if digits:  # a fraction, telephone number or other pattern
                return plain
            digits = m[4]
            continue
        text = m[1] or m[2] or m[3] or m[5] or ""
        if m[5] and m[5] not in "%$€£¥₹ +-":
            return plain
        percent |= m[5] == "%"
        before, after = (before, after + text) if digits else (before + text, after)
    if not digits or digits.endswith(","):  # a closing comma shows thousands or millions
        return plain
    return before, after, len(digits) if set(digits) == {"0"} else 0, percent


def _shown(value, code: str):
    """A number with the percent sign, unit, currency or leading zeros its format shows. Never rounded."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    before, after, zeros, percent = _format(code or "General")
    if not (before or after or zeros):
        pattern = _pattern(value, code or "General")
        return value if pattern is None else pattern
    number = Decimal(format(value, ".15g") if isinstance(value, float) else value)  # the digits Excel keeps
    text = format((abs(number) * 100).normalize(), "f") if percent else str(abs(value))
    return f"{'-' if value < 0 else ''}{before}{text.zfill(zeros) if text.isdigit() else text}{after}"


def _pattern(value, code: str) -> str | None:
    """Telephone-like patterns as shown. Fractions and scaled numbers keep the stored value, with what is shown."""
    chosen, conditions = None, False
    for part in re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', code)[:3]:
        if m := re.search(r"\[([<>]=?|=|<>)(-?[\d.]+)\]", part):
            conditions, limit = True, float(m[2])
            fits = {"<": value < limit, ">": value > limit, "<=": value <= limit, ">=": value >= limit,
                    "=": value == limit, "<>": value != limit}[m[1]]
            if not fits:
                continue
        chosen = part
        break
    if chosen is None or value < 0 and not conditions:
        return None
    plain = re.sub(r"[_*].|\[[^\]]*\]", "", chosen)
    plain = re.sub(r'"([^"]*)"|\\(.)', lambda m: "".join(chr(0xE000 + ord(c)) if ord(c) < 0x1000 else c for c in m[1] or m[2] or ""), plain)

    def literal(text: str) -> str:
        return "".join(chr(ord(c) - 0xE000) if 0xE000 <= ord(c) < 0xF000 else c for c in text)
    if m := re.fullmatch(r"([#0? ]*[#0?] +)?([#0?]+) */ *([#0?]+|\d+) *", plain):
        exact = Fraction(str(value))
        whole = int(exact) if m[1] else 0
        rest = exact - whole
        rest = (Fraction(round(rest * int(m[3])), int(m[3])) if m[3].isdigit() and int(m[3]) else
                rest.limit_denominator(10 ** min(len(m[3]), 6) - 1))
        if rest == 1 and m[1]:
            whole, rest = whole + 1, Fraction(0)
        if not rest:
            return None if whole == value else f"{value} (shown as {whole})"
        part = f"{rest.numerator * (int(m[3]) // rest.denominator)}/{m[3]}" if m[3].isdigit() and int(m[3]) else str(rest)
        return f"{value} (shown as {f'{whole} ' if whole else ''}{part})"
    if m := re.fullmatch(r"([^#0?.,]*)([#0?,]*[#0?])(?:\.([#0?]*))?(,+)([^#0?.,]*)", plain):
        scaled = Decimal(str(value)).scaleb(-3 * len(m[4]))
        text = f"{scaled:{',' if ',' in m[2] else ''}.{len(m[3] or '')}f}"
        return f"{value} (shown as {literal(m[1])}{text}{literal(m[5])})"
    slots = len(re.findall(r"[#0?]", plain))
    if isinstance(value, int) and slots > 3 and re.fullmatch(r"[#0?\s()/+\-\uE000-\uEFFF]+", plain) and re.search(
            r"[#0?][^#0?]+[#0?]", plain):
        digits, out = str(value).zfill(plain.count("0")), []
        for c in reversed(plain):
            if c not in "#0?":
                out.append(c)
            elif digits:
                slots -= 1
                out.append(digits if not slots else digits[-1])  # the first place takes any digits left over
                digits = digits[:-1] if slots else ""
        return literal("".join(reversed(out))).strip()
    return None


def _ocr(image, languages: str) -> str:
    try:
        return recognise(image, languages)[0]
    except OcrError as e:
        raise ParseError(str(e)) from None


def _pdf(data: bytes, max_pages: int, languages: str) -> Parsed:
    import pdfplumber
    import pypdfium2 as pdfium
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        raise ParseError("The PDF is password-protected" if "assword" in str(e) else "The PDF is damaged") from None
    warnings, pages, ocr, scanned, unread, silent = [], [], [], set(), [], []
    small, pictures = {}, Pictures(languages)
    try:
        if len(doc) > max_pages:
            raise ParseError(f"The PDF has {len(doc)} pages; the limit is {max_pages}")
        spent = 0.0
        for n in range(len(doc)):
            page = doc[n]
            textpage = page.get_textpage()
            text = textpage.get_text_range().replace("\r\n", "\n")
            short = len(text.strip()) < 20
            if short or _has_unread_picture(page, textpage):
                if not short and spent > SECONDS:
                    unread.append(str(n + 1))
                else:
                    start = time.monotonic()
                    try:
                        found, _ = recognise(page.render(scale=200 / 72).to_pil(), languages)
                        if new := _new_lines(found, text):
                            text = f"{text.strip()}\n\n{new}".strip()
                            ocr.append(n + 1)
                            if short:
                                scanned.add(n)
                        elif not short:
                            silent.append(str(n + 1))
                    except OcrError as e:
                        warnings.append(f"Page {n + 1}: {e}")
                    if not short:
                        spent += time.monotonic() - start
                if not text.strip():
                    warnings.append(f"Page {n + 1}: no text found")
            else:
                small[n] = _small_pictures(page, textpage, pictures, n + 1)
            pages.append(text)
    finally:
        doc.close()
    if ocr:
        warnings.append(f"Text recognition was used on page(s) {', '.join(map(str, ocr))}; check important numbers")
    if silent:
        warnings.append(f"Large pictures on page(s) {', '.join(silent)} gave no readable text; check them if they contain any")
    warnings += pictures.warnings()
    if unread:
        warnings.append(f"Large pictures were not read on page(s) {', '.join(unread)}, because it would take too long")
    pages = _join_hyphens(pages)
    pages, left_out = _drop_running_lines(pages)
    blocks = []
    with pdfplumber.open(io.BytesIO(data)) as plumber:
        for n, text in enumerate(pages):
            blocks.append(Block(text, n + 1))
            blocks += [Block(t, n + 1) for p in small.get(n, []) if (t := _new_lines(p, text))]
            try:
                if n not in scanned:
                    for rows in plumber.pages[n].extract_tables():
                        if len(rows) > 1 and len(rows[0]) > 1 and (t := _table(rows, n + 1)):
                            blocks.append(t)
            except Exception as e:  # noqa: BLE001 - the page text is already kept
                warnings.append(f"Page {n + 1}: tables could not be read ({type(e).__name__})")
            try:
                if lines := _form_values(plumber.pages[n]):
                    blocks.append(Block("\n".join(lines), n + 1))
            except Exception as e:  # noqa: BLE001
                warnings.append(f"Page {n + 1}: form fields and notes could not be read ({type(e).__name__})")
            finally:
                plumber.pages[n].close()
    if left_out:
        warnings.append(f"Repeated page headers or footers were left out: {_some(left_out)}")
    return Parsed(blocks, warnings)


def _small_pictures(page, textpage, pictures: Pictures, number: int) -> list[str]:
    """Text in pictures that share the page with typed text, unless typed text already lies over them."""
    left, bottom, right, top = page.get_bbox()
    boxes, turn, rendered, out = [], page.get_rotation(), None, []
    for x0, y0, x1, y1 in _picture_boxes(page):
        x0, y0, x1, y1 = max(x0, left), max(y0, bottom), min(x1, right), min(y1, top)
        if x1 - x0 > 30 and y1 - y0 > 9 and (x1 - x0) * (y1 - y0) > 600:  # points: smaller ones are icons and lines
            boxes.append((x0, y0, x1, y1))
    if not boxes or len(boxes) > 200:
        return []
    typed = [textpage.get_rect(i) for i in range(textpage.count_rects())]
    scale = min(300 / 72, 6000 / max(right - left, top - bottom))
    for x0, y0, x1, y1 in boxes:
        over = sum(max(0, min(x1, c) - max(x0, a)) * max(0, min(y1, d) - max(y0, b)) for a, b, c, d in typed)
        if over > 0.1 * (x1 - x0) * (y1 - y0):
            continue
        rendered = rendered or page.render(scale=scale).to_pil().convert("RGB")
        box = {0: (x0 - left, top - y1, x1 - left, top - y0), 90: (y0 - bottom, x0 - left, y1 - bottom, x1 - left),
               180: (right - x1, y0 - bottom, right - x0, y1 - bottom),
               270: (top - y1, right - x1, top - y0, right - x0)}[turn]
        crop = rendered.crop([round(v * scale) for v in box])
        key = f"{crop.size}{hash(crop.resize((32, 32)).convert('L').tobytes())}"  # a logo is drawn the same on each page
        if key not in pictures.seen:
            pictures.seen.add(key)
            text = pictures.image(crop, f"page {number}")
            if not text and turn:  # the page is shown turned, but the picture was not turned with it
                text = pictures.image(crop.rotate(turn, expand=True), f"page {number}")
            if text:
                out.append(text)
    return out


def _picture_boxes(page):
    import pypdfium2.raw as pdfium_c
    for image in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
        box, form = image.get_bounds(), image.container
        while form is not None:  # bounds inside a form are in the form's own coordinates
            box, form = form.get_matrix().on_rect(*box), form.container
        yield box


def _has_unread_picture(page, textpage) -> bool:
    """True if pictures cover half the page and typed text covers little of their height. Searchable scans are not."""
    left, bottom, right, top = page.get_bbox()
    sideways = page.get_rotation() in (90, 270)
    area, pictures, typed = 0.0, set(), set()

    def bands(x0, y0, x1, y1):
        low, high = ((x0 - left) / (right - left), (x1 - left) / (right - left)) if sideways else (
            (y0 - bottom) / (top - bottom), (y1 - bottom) / (top - bottom))
        return range(max(0, int(low * 20)), min(19, int(high * 20)) + 1)
    for box in _picture_boxes(page):
        x0, y0, x1, y1 = max(box[0], left), max(box[1], bottom), min(box[2], right), min(box[3], top)
        if x1 > x0 and y1 > y0:
            area += (x1 - x0) * (y1 - y0)
            pictures.update(bands(x0, y0, x1, y1))
    if area < 0.5 * (right - left) * (top - bottom):
        return False
    for i in range(textpage.count_rects()):
        typed.update(bands(*textpage.get_rect(i)))
    return len(pictures - typed) > len(pictures) / 2


def _new_lines(found: str, typed: str) -> str:
    """Recognised lines with a word that the typed text lacks."""
    if not typed.strip():
        return found.strip()
    known = set(re.findall(r"\w+", typed.lower()))
    return "\n".join(line for line in found.splitlines() if any(
        (len(w) > 2 or w.isdigit() or not w.isascii()) and w not in known for w in re.findall(r"\w+", line.lower())))


def _join_hyphens(pages: list[str]) -> list[str]:
    """Join words split at a line end, which PDFium marks with U+FFFE. Keep the hyphen in compounds and codes."""
    words = {w for p in pages for w in re.findall(r"[\w-]+", p.lower())}

    def join(m: re.Match) -> str:
        text, marked = m.string, m[0][0] == "\ufffe"
        left = re.search(r"[\w-]*$", text[max(0, m.start() - 40):m.start()])[0].lower()
        right = re.match(r"\w*", text[m.end():m.end() + 40])[0]
        if not right[0].islower():
            return "-" if marked else m[0]
        if not left[-1].isalpha():
            return "-"
        whole = left + right.lower()
        compound = f"{left}-{right.lower()}" in words or left in ("self", "well", "half")
        return "-" if compound and whole not in words else ""
    return [re.sub(r"(?<=\w)(?:\ufffe\s*|-[ \t]*\n[ \t]*)(?=\w)", join, p).replace("\ufffe", "-") for p in pages]


def _shapes(line: str, page: int) -> list[str]:
    """The line itself, and the line with each number that could be its page number replaced."""
    line = " ".join(line.split())
    if len(line) >= 120:
        return []
    shapes = [line] if line else []
    for m in re.finditer(r"(?<![\d.,])\d{1,5}(?![.,]?\d)", line):
        shapes.append(f"{line[:m.start()]}\0{int(m[0]) - page}\0{line[m.end():]}")
    if re.fullmatch(r"\W*(page|seite|página|pagina) \d+( ?(of|/|von|de|di|sur) ?\d+)?\W*", line, re.I):
        shapes.append("\0page\0")
    return shapes


def _drop_running_lines(pages: list[str]) -> tuple[list[str], list[str]]:
    """Leave out first and last lines that repeat on most pages. Only a page number may differ between them."""
    split = [p.strip().split("\n") for p in pages]
    seen: dict[tuple[int, str], int] = {}
    for n, lines in enumerate(split):
        for edge in (0, -1):
            for shape in set(_shapes(lines[edge], n)):
                seen[edge, shape] = seen.get((edge, shape), 0) + 1
    repeated = {k for k, count in seen.items() if len(pages) >= 4 and count >= 0.7 * len(pages)}
    out, left_out = [], {}
    for n, lines in enumerate(split):
        for edge in (0, -1):
            match = lines and next((s for s in _shapes(lines[edge], n) if (edge, s) in repeated), None)
            if match:
                numbered = " (and other page numbers)" if "\0" in match else ""
                left_out.setdefault((edge, match), _quote(lines[edge]) + numbered)
                del lines[edge]
        out.append("\n".join(lines))
    return (out, list(left_out.values())) if any(map(str.strip, out)) else (pages, [])


def _form_values(page) -> list[str]:
    """Filled fields and typed notes, which PDF text extraction leaves out."""
    from pdfminer.pdftypes import resolve1
    from pdfminer.psparser import PSLiteral
    from pdfminer.utils import decode_text

    def text(value) -> str:
        value = resolve1(value)
        if isinstance(value, list):
            return ", ".join(filter(None, map(text, value)))
        if isinstance(value, PSLiteral):
            value = value.name
        return decode_text(value) if isinstance(value, bytes) else value if isinstance(value, str) else ""

    lines = []
    for ref in resolve1(page.page_obj.annots) or []:
        annot = resolve1(ref)
        if not isinstance(annot, dict):
            continue
        kind = text(annot.get("Subtype"))
        if kind in ("FreeText", "Text", "Stamp") and (note := text(annot.get("Contents")).strip()):
            lines.append(f"Note: {note}")
        if kind != "Widget":
            continue
        field, names, node = {}, [], annot
        for _ in range(20):  # a field takes what it lacks from its parents
            field = {**node, **field}
            names.insert(0, text(node.get("T")))
            node = resolve1(node.get("Parent"))
            if not isinstance(node, dict):
                break
        name, value = text(field.get("TU")) or ".".join(filter(None, names)) or "Field", text(field.get("V")).strip()
        if text(field.get("FT")) == "Btn":  # tick boxes: only those that are on
            value = text(annot.get("AS")) or value
            value = "" if value == "Off" else value
        if value:
            lines.append(f"{name}: {value}")
    return list(dict.fromkeys(lines))


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _attr(el, name: str) -> str:
    return next((v for k, v in el.attrib.items() if k.rsplit("}", 1)[-1] == name), "") if el is not None else ""


def _child(el, *path: str):
    for name in path:
        el = next((c for c in el if _tag(c) == name), None) if el is not None else None
    return el


WRAPPERS = {"sdt", "sdtContent", "ins", "moveTo", "customXml", "smartTag", "AlternateContent", "Choice", "Fallback"}
SYMBOLS = {0x57: "Ω", 0x61: "α", 0x62: "β", 0x6D: "µ", 0xA3: "≤", 0xB0: "°", 0xB1: "±",
           0xB3: "≥", 0xB4: "×", 0xB9: "≠"}


def _unwrap(el):
    """Children in order, looking through content controls, tracked insertions and alternative versions."""
    for child in el:
        tag = _tag(child)
        if tag == "AlternateContent":
            child = next(iter(child), child)
        if tag in WRAPPERS:
            yield from _unwrap(child)
        else:
            yield child


class _Word:
    """Reads the XML itself, because python-docx leaves out insertions, content controls, text boxes and notes."""

    def __init__(self, data: bytes, languages: str):
        from docx import Document
        doc = Document(io.BytesIO(data))
        self.part, self.body = doc.part, doc.element.body
        self.styles = {s.style_id: s.name or "" for s in doc.styles}
        self.blocks, self.warnings, self.trail, self.deleted = [], [], [], []
        self.pictures, self.notes = Pictures(languages), {}
        self.numbering = Numbering(next((root for _, root in self.parts("/numbering")), None),
                                   next((root for _, root in self.parts("/styles")), None))
        for kind, label in (("footnote", "Footnote"), ("endnote", "Endnote"), ("comment", "Comment")):
            for _, root in self.parts(f"/{kind}s"):
                self.notes |= {(f"{kind}Reference", _attr(n, "id")): (label, n) for n in root if not _attr(n, "type")}

    def parts(self, ending: str):
        from docx.oxml import parse_xml
        for rel in self.part.rels.values():
            if rel.reltype.endswith(ending) and not rel.is_external:
                yield rel.target_part, parse_xml(rel.target_part.blob)

    def read(self) -> Parsed:
        self.walk(self.body)
        seen = set()
        for ending in ("/header", "/footer"):
            for part, root in self.parts(ending):
                start, main = len(self.blocks), self.part
                self.part, self.trail = part, [(1, "Page headers and footers")]
                self.walk(root)
                self.part = main
                new = [b for b in self.blocks[start:] if re.search(r"[^\W\d_]", b.text)]
                self.blocks[start:] = [b for b in new if not (b.text in seen or seen.add(b.text))]
        if self.deleted:
            self.warnings.append(f"Text marked as deleted was left out: {_some([_quote(t) for t in self.deleted])}")
        if self.numbering.unusual:
            self.warnings.append("Some automatic numbers use a style that is shown here as 1, 2, 3")
        if self.numbering.doubtful:
            self.warnings.append("A lower clause comes before the first main clause, so some automatic numbers may differ "
                                 "from those in Word")
        return Parsed(self.blocks, self.warnings + self.pictures.warnings())

    @property
    def section(self) -> str:
        return " > ".join(t for _, t in self.trail)

    def walk(self, root):
        for el in _unwrap(root):
            tag = _tag(el)
            if tag == "p":
                self.paragraph(el)
            elif tag == "tbl":
                self.table(el)
            elif tag == "del":
                self.skip(el)
            elif tag == "altChunk":
                self.warnings.append("A document embedded in this file was not read")

    def skip(self, el):
        if text := "".join(t.text or "" for t in el.iter() if _tag(t) in ("t", "delText")).strip():
            self.deleted.append(text)

    def paragraph(self, p):
        later = []
        text = self.numbered(p, later)
        style = self.styles.get(_attr(_child(p, "pPr", "pStyle"), "val"), "")
        if (m := re.match(r"Heading (\d)", style)) and text.strip():
            self.trail = [x for x in self.trail if x[0] < int(m[1])] + [(int(m[1]), text.strip())]
        self.blocks.append(Block(text, section=self.section))
        self.add(later)

    def numbered(self, p, later: list) -> str:
        """The paragraph's text after its automatic number."""
        text, properties = self.inline(p, later), _child(p, "pPr")
        gone = any(_child(properties, "rPr", mark) is not None for mark in ("del", "moveFrom"))
        label = "" if gone and not text.strip() else self.numbering.label(properties)
        return f"{label} {text}" if label and text.strip() else text

    def add(self, later: list):
        """Text boxes, charts and notes follow the paragraph or table that holds them."""
        for el in later:
            if isinstance(el, tuple):
                label, note = el
                if text := "\n".join(self.inline(p, []) for p in note.iter() if _tag(p) == "p").strip():
                    self.blocks.append(Block(f"{label}: {text}", section=self.section))
                continue
            for box in el.iter():
                if _tag(box) == "txbxContent" and not any(_tag(a) == "txbxContent" for a in _between(box, el)):
                    trail = self.trail
                    self.walk(box)
                    self.trail = trail
            self.blocks += _graphics(el, self.part, self.warnings, self.pictures, None, self.section)

    def inline(self, root, later: list) -> str:
        out = []
        for el in _unwrap(root):
            tag = _tag(el)
            if tag == "t":
                out.append(el.text or "")
            elif tag == "r":
                text = self.inline(el, later)
                raised = _attr(_child(el, "rPr", "vertAlign"), "val") == "superscript"
                out.append(text.translate(SUPERSCRIPT) if raised and re.fullmatch(r"[\d+-]+", text) else text)
            elif tag in ("tab", "ptab"):
                out.append("\t")
            elif tag in ("br", "cr"):
                out.append("" if _attr(el, "type") in ("page", "column") else "\n")
            elif tag == "noBreakHyphen":
                out.append("-")
            elif tag == "sym":
                code = int(_attr(el, "char") or "0", 16) & 0xFF
                out.append(SYMBOLS.get(code, "[symbol]") if _attr(el, "font") == "Symbol" else "[symbol]")
            elif tag == "del":
                self.skip(el)
            elif tag in ("drawing", "pict", "object"):
                later.append(el)
            elif tag in ("footnoteReference", "endnoteReference", "commentReference"):
                if note := self.notes.pop((tag, _attr(el, "id")), None):
                    later.append(note)
            elif tag in ("num", "den", "sup", "sub"):  # parts of an equation
                text = self.inline(el, later)
                sign = {"num": "", "den": "/", "sup": "^", "sub": "_"}[tag]
                out.append(sign + (text if text.isalnum() or not text else f"({text})"))
            elif not (tag.endswith("Pr") or tag in ("moveFrom", "instrText", "delText", "delInstrText", "fldData")):
                out.append(self.inline(el, later))
        return "".join(out)

    def table(self, tbl):
        rows, nested, later = [], [], []
        for tr in _unwrap(tbl):
            if _tag(tr) != "tr":
                continue
            if _child(tr, "trPr", "del") is not None:
                self.skip(tr)
                continue
            row = [""] * min(int(_attr(_child(tr, "trPr", "gridBefore"), "val") or 0), 63)
            for tc in _unwrap(tr):
                if _tag(tc) != "tc":
                    continue
                parts = []
                for el in _unwrap(tc):
                    if _tag(el) == "tbl":
                        nested.append(el)
                    elif _tag(el) == "p":
                        parts.append(self.numbered(el, later))
                    elif _tag(el) == "del":
                        self.skip(el)
                text, merged = "\n".join(parts), _child(tc, "tcPr", "vMerge")
                if merged is not None and _attr(merged, "val") != "restart" and not text.strip():
                    text = rows[-1][len(row)] if rows and len(rows[-1]) > len(row) else ""
                row += [text] * max(1, min(int(_attr(_child(tc, "tcPr", "gridSpan"), "val") or 1), 63))
            rows.append(row)
        if t := _table(rows, section=self.section):
            self.blocks.append(t)
        for inner in nested:
            self.table(inner)
        self.add(later)


def _between(el, top):
    while (el := el.getparent()) is not None and el is not top:
        yield el


def _docx(data: bytes, languages: str) -> Parsed:
    return _Word(data, languages).read()


def _graphics(el, part, warnings: list[str], pictures: Pictures, page: int | None, section: str) -> list[Block]:
    """Values of charts, and text of diagrams and pictures, which are stored in separate parts of an Office file."""
    from defusedxml import ElementTree
    blocks, where = [], f"Slide {page}" if page else section or "The document"
    for ref in el.iter():
        tag = _tag(ref)
        if tag in ("blip", "imagedata"):
            rel = part.rels.get(_attr(ref, "embed") or _attr(ref, "link") or _attr(ref, "id"))
            if rel is not None and rel.is_external:
                pictures.missing(where)
            elif rel is not None and (t := pictures.text(rel.target_part.blob, where)):
                blocks.append(Block(t, page, section))
            continue
        if tag not in ("chart", "relIds") or not (rid := _attr(ref, "id" if tag == "chart" else "dm")):
            continue
        try:
            root = ElementTree.fromstring(part.rels[rid].target_part.blob)
            if tag == "chart":
                found = _chart(root, page, section)
            else:
                found = [Block(t, page, section)] if (t := "\n".join(_paragraphs(root))) else []
        except Exception:  # noqa: BLE001 - the rest of the document is still useful
            found = []
        if not found:
            warnings.append(f"{where}: a {'chart' if tag == 'chart' else 'diagram'} could not be read")
        blocks += found
    return blocks


def _paragraphs(root) -> list[str]:
    lines = ("".join(t.text or "" for t in p.iter() if _tag(t) == "t") for p in root.iter() if _tag(p) == "p")
    return [line for line in lines if line.strip()]


def _chart(root, page: int | None, section: str) -> list[Block]:
    from openpyxl.styles.numbers import is_date_format
    from openpyxl.utils.datetime import from_excel

    def points(holder) -> dict[int, str]:
        out: dict[int, str] = {}
        if holder is None:
            return out
        code = next((c.text for c in holder.iter() if _tag(c) == "formatCode"), None) or "General"
        for pt in holder.iter():
            if _tag(pt) != "pt" or (v := _child(pt, "v")) is None:
                continue
            raw = own = v.text or ""
            fmt = pt.attrib.get("formatCode", code)
            if re.fullmatch(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", raw) and fmt != "General":
                value = float(raw) if re.search(r"[.eE]", raw) else int(raw)
                own = str(from_excel(value) if is_date_format(fmt) else raw if _shown(value, fmt) == value
                          else _shown(value, fmt))
            i = int(pt.attrib.get("idx", 0))
            out[i] = f"{own} {out[i]}" if i in out else own  # outer levels of a grouped axis come later
        return out

    series = []
    for ser in (e for e in root.iter() if _tag(e) == "ser"):
        name = _child(ser, "tx")
        name = " ".join(v.text or "" for v in name.iter() if _tag(v) == "v") if name is not None else ""
        labels = points(next((c for c in ser if _tag(c) in ("cat", "xVal")), None))
        for kind in ("val", "yVal", "bubbleSize"):
            if values := points(_child(ser, kind)):
                series.append((name + (" (size)" if kind == "bubbleSize" else ""), labels, values))
    caption = " / ".join(" ".join(_paragraphs(t)) for t in root.iter() if _tag(t) == "title" and _paragraphs(t))
    groups: list[list] = []
    for s in series:  # series with the same labels share a table
        if groups and groups[-1][0][1] == s[1]:
            groups[-1].append(s)
        else:
            groups.append([s])
    blocks = []
    for group in groups:
        labels = group[0][1]
        keys = sorted(set(labels).union(*(v for _, _, v in group)))
        rows = [[""] + [name for name, _, _ in group]] + [[labels.get(k, "")] + [v.get(k, "") for _, _, v in group]
                                                          for k in keys]
        if t := _table(rows, page, section, caption):
            blocks.append(t)
    return blocks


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


def _pptx(data: bytes, languages: str) -> Parsed:
    from pptx import Presentation
    blocks, warnings, pictures = [], [], Pictures(languages)
    for n, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
        title = slide.shapes.title.text if slide.shapes.title is not None else f"Slide {n}"
        stack = list(slide.shapes)[::-1]
        while stack:
            shape = stack.pop()
            if shape.shape_type == 6:  # group
                stack += list(shape.shapes)[::-1]
            elif getattr(shape, "has_table", False) and shape.has_table:
                if t := _table([[c.text for c in r.cells] for r in shape.table.rows], n, title):
                    blocks.append(t)
            elif shape.has_text_frame:
                blocks.append(Block(shape.text_frame.text, n, title))
            elif _tag(shape._element) in ("graphicFrame", "pic"):
                blocks += _graphics(shape._element, slide.part, warnings, pictures, n, title)
        for el in slide._element.iter():  # python-pptx skips shapes and equations that have alternative versions
            if _tag(el) == "AlternateContent" and len(el):
                blocks.append(Block("\n".join(_paragraphs(el[0])) or "".join(
                    t.text or "" for t in el[0].iter() if _tag(t) == "t"), n, title))
                blocks += _graphics(el[0], slide.part, warnings, pictures, n, title)
        if slide.has_notes_slide and (tf := slide.notes_slide.notes_text_frame) is not None:
            blocks.append(Block(tf.text, n, f"{title} (notes)"))
    return Parsed(blocks, warnings + pictures.warnings())


def _xlsx(data: bytes, languages: str) -> Parsed:
    from openpyxl import load_workbook
    blocks, warnings, pictures, room = [], [], Pictures(languages), [ALL_COMMENTS]
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            sheet.reset_dimensions()  # the size written in the file can be wrong, and cells outside it would be lost
            unsaved, used, rows = _unsaved_formulas(data, sheet._worksheet_path), [], []
            comments = _comments(data, sheet._worksheet_path, f"Sheet: {sheet.title}", warnings, room)
            beside = dict.fromkeys((cell for cell, _, _ in comments), "")  # what each commented cell shows
            for cells in sheet.iter_rows():
                row = []
                for c in cells:
                    value = c.value
                    if value is None and unsaved and hasattr(c, "row") and (c.row, c.column) in unsaved:
                        value = unsaved[c.row, c.column]
                        used.append(c.coordinate)
                    row.append(value if value is None or isinstance(value, str) else _shown(value, c.number_format))
                    if beside and row[-1] is not None and c.coordinate in beside:
                        beside[c.coordinate] = " ".join(str(row[-1]).split())
                while row and row[-1] is None:
                    row.pop()
                if not row:
                    continue
                if len(rows) >= MAX_ROWS:
                    warnings.append(f"Sheet '{sheet.title}': only the first {MAX_ROWS} rows were read")
                    break
                rows.append(row)
            if used:
                warnings.append(f"Sheet '{sheet.title}': no saved result for the formula in {_some(used)}, so the "
                                "formula itself was kept. Open and save the file in Excel, then upload it again")
            if t := _table(rows, section=f"Sheet: {sheet.title}"):
                blocks.append(t)
            for cell, author, text in comments:
                value = beside[cell][:100]
                blocks.append(Block(f"Comment on cell {cell[:12]}{f' ({value})' if value else ''}"
                                    f"{f' by {author}' if author else ''}: {text}", section=f"Sheet: {sheet.title}"))
            blocks += _sheet_drawing(data, sheet._worksheet_path, f"Sheet: {sheet.title}", pictures, warnings)
    finally:
        book.close()
    return Parsed(blocks, warnings + pictures.warnings())


def _links(z, source: str) -> dict[str, tuple[str, str, bool]]:
    """What a part of an Office file refers to: {id: (type, path, outside the file)}."""
    from defusedxml import ElementTree
    folder, _, name = source.rpartition("/")
    rels = f"{folder}/_rels/{name}.rels"
    if rels not in z.namelist():
        return {}
    return {r.get("Id"): (r.get("Type", ""), posixpath.normpath(posixpath.join("/" + folder, r.get("Target", "")))[1:],
                          r.get("TargetMode") == "External") for r in ElementTree.fromstring(z.read(rels))}


COMMENT_CHARS, ALL_COMMENTS = 32_767, 2_000_000  # in one comment, which is what a cell can hold, and in a workbook


def _comments(data: bytes, path: str, section: str, warnings: list[str], room: list[int]) -> list[tuple[str, str, str]]:
    """Notes and comment threads of a sheet as (cell, author, text), row by row. room is what the workbook has left."""
    from defusedxml.ElementTree import iterparse
    notes, threads, people = [], {}, {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        try:
            parts = [(kind, part) for kind, part, outside in _links(z, path.lstrip("/")).values()
                     if kind.endswith(("/comments", "/threadedComment")) and not outside]
        except Exception:  # noqa: BLE001 - the cells can still be read
            warnings.append(f"{section}: comments could not be read")
            return []
        if any(kind.endswith("/threadedComment") for kind, _ in parts):
            parts += [("", n) for n in z.namelist() if n.startswith("xl/persons/") and n.endswith(".xml")]
        for _, part in parts if room[0] > 0 else ():
            authors, count = {}, 0
            try:
                with z.open(part) as f:
                    for _, el in iterparse(f):
                        tag = _tag(el)
                        if tag == "author":
                            authors[str(len(authors))] = " ".join((el.text or "").split())
                        elif tag == "person":
                            people[el.get("id")] = " ".join(el.get("displayName", "").split())
                        elif tag in ("comment", "threadedComment"):
                            count += 1
                            if count > MAX_ROWS:
                                warnings.append(f"{section}: only the first {MAX_ROWS} comments were read")
                                break
                            body, cell = _child(el, "text"), el.get("ref", "")
                            text = "" if body is None else body.text or "" if tag == "threadedComment" else "".join(
                                t.text or "" for r in body if _tag(r) != "rPh" for t in (r, *r) if _tag(t) == "t")
                            if len(text) > COMMENT_CHARS:
                                text = text[:COMMENT_CHARS]
                                warnings.append(f"{section}: a comment was too long, and only its start was read")
                            room[0] -= len(text) + 50  # even an empty one costs time
                            if room[0] < 0:
                                warnings.append(f"{section}: there are too many comments, so some were not read")
                                break
                            if body is not None and tag == "comment":
                                notes.append((cell, authors.get(el.get("authorId"), ""), text))
                            elif body is not None:
                                thread = threads.setdefault(el.get("parentId") or el.get("id") or cell, [])
                                thread.insert(len(thread) if el.get("parentId") else 0,
                                              (cell, el.get("personId"), text.strip()))
                            el.clear()
            except Exception:  # noqa: BLE001 - keep what was read before the damage
                warnings.append(f"{section}: some comments or their authors could not be read")
    out, threaded = [], {thread[0][0] for thread in threads.values()}
    for (cell, person, text), *replies in threads.values():
        lines = [text] + [f"Reply{f' by {people[p]}' if people.get(p) else ''}: {t}" for _, p, t in replies if t]
        out.append((cell, people.get(person, ""), "\n".join(lines)))
    for cell, author, text in notes:
        if author.startswith("tc="):  # a copy of a thread, for older versions of Excel
            if cell in threaded:
                continue
            author, text = "", re.sub(r"^[^\n]*:\n", "", text.split("\n\n", 2)[-1])
        out.append((cell, author, text.strip().removeprefix(f"{author}:").strip()))

    def place(comment):
        m = re.match(r"([A-Z]{1,3})(\d{1,7})$", comment[0])
        return (int(m[2]), len(m[1]), m[1]) if m else (0, 0, "")
    return sorted((c for c in out if c[2]), key=place)


def _sheet_drawing(data: bytes, path: str, section: str, pictures: Pictures, warnings: list[str]) -> list[Block]:
    """Text boxes and pictures that lie on top of a sheet."""
    from defusedxml import ElementTree

    def shown(el):  # not the older copy of a shape that has two versions
        yield el
        for child in el:
            if _tag(child) != "Fallback":
                yield from shown(child)
    blocks = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for kind, drawing, _ in _links(z, path.lstrip("/")).values():
                if not kind.endswith("/drawing"):
                    continue
                targets = _links(z, drawing)
                for el in shown(ElementTree.fromstring(z.read(drawing))):
                    if _tag(el) == "sp" and (lines := _paragraphs(el)):
                        blocks.append(Block("\n".join(lines), section=section))
                    elif _tag(el) == "blip" and (link := targets.get(_attr(el, "embed") or _attr(el, "link"))):
                        if link[2]:
                            pictures.missing(section)
                        elif t := pictures.text(z.read(link[1]), section):
                            blocks.append(Block(t, section=section))
    except Exception:  # noqa: BLE001 - the cells are already read
        warnings.append(f"{section}: text boxes and pictures could not be read")
    return blocks


def _unsaved_formulas(data: bytes, path: str) -> dict[tuple[int, int], str]:
    """Formulas stored without a result, by row and column. An empty text result counts as saved."""
    from defusedxml.ElementTree import iterparse
    from openpyxl.utils.cell import coordinate_to_tuple
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        with z.open(path) as f:
            tail, found = b"", False
            while not found and (part := f.read(1 << 20)):
                found = re.search(rb"<(\w+:)?f[\s/>]", tail + part) is not None
                tail = part[-50:]
        if not found:
            return {}
        out, row, column = {}, 0, 0
        with z.open(path) as f:
            for event, el in iterparse(f, ("start", "end")):
                tag = _tag(el)
                if event == "start" and tag == "row":
                    row, column = int(el.get("r") or row + 1), 0
                elif event == "end" and tag == "c":
                    row, column = coordinate_to_tuple(el.get("r")) if el.get("r") else (row, column + 1)
                    formula = _child(el, "f")
                    result = _child(el, "v")
                    if formula is not None and (result is None or not result.text) and el.get("t") != "str":
                        out[row, column] = f"={formula.text}" if formula.text else "[formula]"
                elif event == "end" and tag == "row":
                    el.clear()
        return out


def _csv(text: str) -> Parsed:
    try:
        delimiter = csv.Sniffer().sniff(text[:4096], ",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    csv.field_size_limit(1 << 30)
    rows, warnings = [], []
    # Only the delimiter is detected: guessing the quoting rules from the first lines can shift later columns.
    for n, row in enumerate(csv.reader(io.StringIO(text, newline=None), delimiter=delimiter, skipinitialspace=True)):
        if n >= MAX_ROWS:
            warnings.append(f"Only the first {MAX_ROWS} rows were read")
            break
        rows.append(row)
    t = _table(rows)
    return Parsed([t] if t else [], warnings)


BREAKS = set("""address article aside blockquote body br button center dd details dialog dir div dl dt fieldset
    figcaption figure footer form h1 h2 h3 h4 h5 h6 head header hr legend li main menu nav noscript ol optgroup option p
    pre section select summary table tbody td textarea tfoot th thead title tr ul""".split())


def _html(text: str) -> Parsed:
    from bs4 import BeautifulSoup
    blocks, trail, buffer, section = [], [], [], ""

    def flush():
        if buffer:
            blocks.append(Block("".join(buffer), section=section))
            buffer.clear()
    for event, el in _html_events(BeautifulSoup(text, "html.parser"),
                                  {"h1", "h2", "h3", "h4", "h5", "h6", "table", "pre", "nav"}):
        if event == "text":
            buffer.append(el)
        elif event != "leaf":
            if el.name in BREAKS and buffer and not buffer[-1].endswith("\n"):
                buffer.append("\n")
        else:
            flush()
            if el.name == "table":
                blocks += _html_table(el, section)
            elif el.name == "pre":
                blocks.append(Block(_html_text(el, "\n"), section=section, kind="code"))
            elif el.name == "nav":
                blocks.append(Block(_html_text(el, "\n"), section="Navigation"))
            elif heading := " ".join(_html_text(el).split()):
                level = int(el.name[1])
                trail = [x for x in trail if x[0] < level] + [(level, heading)]
                section = " > ".join(t for _, t in trail)
                blocks.append(Block(heading, section=section))
    flush()
    return Parsed(blocks)


def _html_events(root, leaves: set[str] = frozenset()):
    """Walk in page order: ("text", str), ("start" or "end", tag), or ("leaf", tag) for a tag handled by the caller."""
    from bs4 import CData, NavigableString
    stack = [(c, False) for c in reversed(root.contents)]
    while stack:
        node, done = stack.pop()
        if isinstance(node, NavigableString):
            if type(node) in (NavigableString, CData):
                yield "text", str(node)
        elif done:
            yield "end", node
        elif node.name in leaves:
            yield "leaf", node
        elif node.name == "sup" and re.fullmatch(r"[\d+-]+", raised := node.get_text().strip()):
            yield "text", raised.translate(SUPERSCRIPT)  # 10<sup>3</sup> is not 103
        elif node.name not in ("script", "style", "template"):
            yield "start", node
            stack.append((node, True))
            stack += [(c, False) for c in reversed(node.contents)]


def _html_text(el, gap: str = " ") -> str:
    """Text with a gap only where the page shows one, so KP<b>110</b> stays one word."""
    out = []
    for event, x in _html_events(el):
        if event == "text":
            out.append(x)
        elif x.name in BREAKS and out and not out[-1].endswith(gap):
            out.append(gap)
    return "".join(out)


def _html_table(table, section: str) -> list[Block]:
    """The table, then any tables inside its cells."""
    out, queue = [], [table]
    while queue:
        rows, nested, caption, inside = [], [], "", False
        for event, el in _html_events(queue.pop(), {"table", "caption"}):
            name = "" if event == "text" else el.name
            if name == "table":
                nested.append(el)
            elif name == "caption":
                caption = f"{caption} {_html_text(el)}"
            elif name == "tr" and event == "start":
                rows.append([])
                inside = False
            elif name in ("td", "th") and event == "end":
                inside = False
            elif name in ("td", "th") or (not name and not inside and el.strip()):  # text outside cells gets its own
                rows = rows or [[]]
                rows[-1].append([])
                inside = True
            if inside and (not name or name in BREAKS):
                rows[-1][-1].append(el if not name else " ")
        queue += nested[::-1]
        if t := _table([["".join(c) for c in r] for r in rows], section=section, caption=caption):
            out.append(t)
    return out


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
        if (m := re.match(r"(#{1,6})\s+(.*)", line.rstrip())) and (title := _without_closing_hashes(m[2])):
            flush()
            trail = [x for x in trail if x[0] < len(m[1])] + [(len(m[1]), title)]
            kind = "text"
        elif (new := "table" if line.lstrip().startswith("|") else "text") != kind:
            flush()
            kind = new
        lines.append(line)
    flush()
    return Parsed(blocks)


def _without_closing_hashes(title: str) -> str:
    bare = title.rstrip("#")
    return bare.rstrip() if not bare or bare[-1].isspace() else title


class _Object(list):
    """A JSON object as key and value pairs, so that repeated keys are kept."""


def _json(text: str) -> Parsed:
    lines: list[str] = []
    repeated: list[str] = []

    def walk(value, path):
        if isinstance(value, _Object):
            seen = set()
            for k, v in value:
                here = f"{path}.{k}" if path else k
                if k in seen:
                    repeated.append(_quote(here))
                seen.add(k)
                walk(v, here)
        elif isinstance(value, list) and value:
            for k, v in enumerate(value):
                walk(v, f"{path}.{k}" if path else str(k))
        else:
            text = value if isinstance(value, str) else json.dumps(value)  # true, false, null or []
            lines.append(f"{path}: {text}" if path else text)
    try:  # numbers stay text, exactly as written
        walk(json.loads(text, object_pairs_hook=lambda pairs: _Object(pairs) if pairs else "{}", parse_float=str,
                        parse_int=str, parse_constant=str), "")
    except (json.JSONDecodeError, RecursionError):
        return Parsed([Block(text, kind="code")], ["The JSON is not valid; it was indexed as plain text"])
    warnings = []
    if repeated:
        warnings.append(f"Keys that appear more than once were all kept: {_some(list(dict.fromkeys(repeated)))}")
    return Parsed([Block("\n".join(lines), kind="code")], warnings)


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
    try:
        walk(ElementTree.fromstring(data), "")
    except ElementTree.ParseError:
        text, warnings = _decode(data)
        return Parsed([Block(text, kind="code")], warnings + ["The XML is not valid; it was indexed as plain text"])
    return Parsed([Block("\n".join(lines), kind="code")])


def _image(data: bytes, max_pages: int, languages: str) -> Parsed:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 50_000_000
    pages, warnings, found = [], [], False
    with Image.open(io.BytesIO(data)) as im:
        frames = getattr(im, "n_frames", 1)
        if im.format == "TIFF" and frames > max_pages:
            raise ParseError(f"The image has {frames} pages; the limit is {max_pages}")
        if im.format != "TIFF" and getattr(im, "is_animated", False) and im.format != "MPO":
            warnings.append(f"Only the first of {frames} pictures in this animation was read")
        for n in range(frames if im.format == "TIFF" else 1):
            im.seek(n)
            if im.width * im.height > Image.MAX_IMAGE_PIXELS:
                raise ParseError("The image is too large")
            pages.append("")
            if n and im.format == "TIFF" and im.tag_v2.get(254, 0) & 1:  # a small preview of another page
                continue
            pages[n] = _ocr(im.convert("RGB"), languages)
            found = found or bool(pages[n].strip())
            if frames > 1 and not pages[n].strip():
                warnings.append(f"Page {n + 1}: no text found")
    if found:
        warnings.insert(0, "Text recognition was used; check important numbers")
    return Parsed([Block(t, n) for n, t in enumerate(_join_hyphens(pages), 1)], warnings)
