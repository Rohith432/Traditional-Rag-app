"""Read text in pictures, with a shared time limit and one set of warnings for the document."""
from __future__ import annotations

import hashlib
import io
import re
import time
from statistics import median

from app.scripts import UNSPACED

SECONDS = 40  # for all pictures that come with typed text around them
MAX_PIXELS = 50_000_000
SURE = 60  # Tesseract's own confidence, out of 100


class OcrError(Exception):
    """Text recognition is not possible. The message is shown to the user."""


def recognise(image, languages: str, turned: bool = True) -> tuple[str, float]:
    """Text and its typical confidence. An unsure result is tried again with a check for sideways pages."""
    import pytesseract
    try:
        text, sure = _read(image, languages, "")
        if turned and (sure < SURE or not text.strip()):
            try:
                other = _read(image, languages, "--psm 1")
            except pytesseract.TesseractError:  # the data for finding the direction is not installed
                other = "", 0.0
            if other[1] > sure + 10:
                return other
        return text, sure
    except pytesseract.TesseractNotFoundError:
        raise OcrError("This needs text recognition, which is not installed on the server") from None
    except pytesseract.TesseractError:
        raise OcrError(f"Text recognition failed; check that the languages '{languages}' are installed") from None
    except RuntimeError:
        raise OcrError("Text recognition took too long") from None


def _read(image, languages: str, config: str) -> tuple[str, float]:
    import pytesseract
    data = pytesseract.image_to_data(image, lang=languages, config=config, timeout=60, output_type=pytesseract.Output.DICT)
    lines: list[tuple[tuple, list[str]]] = []
    sure: list[float] = []
    for i, word in enumerate(data["text"]):
        if not word.strip():
            continue
        place = data["block_num"][i], data["par_num"][i], data["line_num"][i]
        if not lines or lines[-1][0] != place:
            lines.append((place, []))
        lines[-1][1].append(word)
        sure.append(float(data["conf"][i]))
    text, before = "", None
    for place, words in lines:
        text += "" if before is None else "\n" if before[:2] == place[:2] else "\n\n"
        text += re.sub(rf"(?<={UNSPACED}) (?={UNSPACED})", "", " ".join(words))
        before = place
    return text, median(sure) if sure else 0.0


class Pictures:
    def __init__(self, languages: str):
        self.languages, self.spent = languages, 0.0
        self.seen: set[str] = set()
        self.read = 0
        self.problems: dict[str, list[str]] = {}

    def text(self, data: bytes, where: str) -> str:
        """Text in a picture file. A picture that appears again, such as a logo, is read once."""
        from PIL import Image
        key = hashlib.sha256(data).hexdigest()
        if key in self.seen:
            return ""
        self.seen.add(key)
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > MAX_PIXELS:
                    return self._problem("are too large", where)
                if image.width < 40 or image.height < 12 or image.width * image.height < 2500:  # an icon or a line
                    return ""
                if image.mode in ("RGBA", "LA", "P"):  # clear areas would turn black
                    image = image.convert("RGBA")
                    page = Image.new("RGB", image.size, "white")
                    page.paste(image, mask=image.getchannel("A"))
                else:
                    page = image.convert("RGB")
        except Exception:  # noqa: BLE001 - Office files hold many formats Pillow cannot read, such as EMF and SVG
            return self._problem("have a format that cannot be read", where)
        return self.image(page, where)

    def missing(self, where: str):
        self._problem("are links to other files, so they were not read", where)

    def image(self, image, where: str) -> str:
        if self.spent > SECONDS:
            return self._problem("were skipped, because reading them all would take too long", where)
        start = time.monotonic()
        try:
            if max(image.size) < 1200:  # small text is read better enlarged
                image = image.resize((image.width * 2, image.height * 2))
            text, sure = recognise(image, self.languages)
        except OcrError as e:
            return self._problem(str(e), where)
        finally:
            self.spent += time.monotonic() - start
        if sure < SURE or not re.search(rf"[^\W_]{{2}}|{UNSPACED}", text):  # shapes in a photo, mistaken for letters
            return ""
        self.read += 1
        return text.strip()

    def _problem(self, what: str, where: str) -> str:
        places = self.problems.setdefault(what, [])
        if where not in places:
            places.append(where)
        return ""

    def warnings(self) -> list[str]:
        out = [f"Text recognition was used on {self.read} picture{'s' if self.read > 1 else ''}; check important numbers"
               ] if self.read else []
        for what, places in self.problems.items():
            more = f" and {len(places) - 5} more" if len(places) > 5 else ""
            listed = ", ".join(places[:5]) + more
            out.append(f"Some pictures {what}: {listed}" if what[0].islower() else f"Pictures were not read ({listed}): {what}")
        return out
