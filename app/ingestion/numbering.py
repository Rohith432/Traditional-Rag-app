"""Work out the automatic numbers Word shows before clauses and list items. The file stores only the rules."""
from __future__ import annotations

from dataclasses import dataclass, field


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _find(el, *path: str):
    for name in path:
        el = next((c for c in el if _tag(c) == name), None) if el is not None else None
    return el


def _val(el, *path: str) -> str | None:
    el = _find(el, *path)
    return None if el is None else next((v for k, v in el.attrib.items() if k.rsplit("}", 1)[-1] == "val"), None)


def _int(value: str | None, default: int | None = None) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class Level:
    start: int = 1
    style: str = "decimal"
    text: str = ""
    legal: bool = False
    restart: int | None = None  # restarts after this level (counted from 1); 0 is never, None is any level above


@dataclass
class NumberedList:
    abstract: str
    levels: dict[int, Level]
    starts: dict[int, int] = field(default_factory=dict)  # levels that begin again when this list is first used


class Numbering:
    """Call label() once for every paragraph, in order."""

    def __init__(self, numbering=None, styles=None):
        self.unusual = self.doubtful = False
        self.lists: dict[str, NumberedList] = {}
        self.counts: dict[str, dict[int, int]] = {}
        self.started: set[tuple[str, int]] = set()
        self.by_style: dict[str, tuple[str | None, int | None]] = {}
        self.parent: dict[str, str | None] = {}
        self.default_style = None
        for s in styles if styles is not None else ():
            if _tag(s) == "style" and (sid := self._id(s, "styleId")):
                self.by_style[sid] = (_val(s, "pPr", "numPr", "numId"), _int(_val(s, "pPr", "numPr", "ilvl")))
                self.parent[sid] = _val(s, "basedOn")
                if self._id(s, "type") == "paragraph" and self._id(s, "default") in ("1", "true", "on"):
                    self.default_style = sid
        if numbering is not None:
            self._read(numbering)

    @staticmethod
    def _id(el, name: str) -> str | None:
        return next((v for k, v in el.attrib.items() if k.rsplit("}", 1)[-1] == name), None)

    def _read(self, root):
        abstract = {self._id(a, "abstractNumId"): a for a in root if _tag(a) == "abstractNum"}
        nums = {self._id(n, "numId"): n for n in root if _tag(n) == "num"}
        self.style_level: dict[tuple[str, str], int] = {}
        for num_id, num in nums.items():
            key = _val(num, "abstractNumId")
            for _ in range(5):  # a list may only point at a list style, which points at the real list
                link = _val(abstract.get(key), "numStyleLink") if abstract.get(key) is not None else None
                target = self.by_style.get(link, (None, None))[0] if link else None
                if target not in nums:
                    break
                key = _val(nums[target], "abstractNumId")
            if (a := abstract.get(key)) is None:
                continue
            found = NumberedList(key, {})
            for lvl in a:
                self._level(lvl, found, num_id)
            for change in num:
                if _tag(change) != "lvlOverride":
                    continue
                n = _int(self._id(change, "ilvl"), 0)
                if (lvl := _find(change, "lvl")) is not None:
                    self._level(lvl, found, num_id)
                    found.starts[n] = found.levels[n].start if n in found.levels else 1
                if (start := _int(_val(change, "startOverride"))) is not None:
                    found.starts[n] = start
            self.lists[num_id] = found

    def _level(self, lvl, found: NumberedList, num_id: str):
        if _tag(lvl) != "lvl":
            return
        n = _int(self._id(lvl, "ilvl"), 0)
        legal = _find(lvl, "isLgl")
        style = _val(lvl, "numFmt")
        if (choice := _find(lvl, "AlternateContent")) is not None and style is None:
            style = _val(choice, "Fallback", "numFmt") or _val(choice, "Choice", "numFmt")
        found.levels[n] = Level(_int(_val(lvl, "start"), 0), style or "decimal", _val(lvl, "lvlText") or "",
                                legal is not None and _val(lvl, "isLgl") not in ("0", "false", "off"),
                                _int(_val(lvl, "lvlRestart")))
        if linked := _val(lvl, "pStyle"):
            self.style_level[num_id, linked] = n

    def label(self, properties) -> str:
        """The number shown for a paragraph with these properties (w:pPr), or nothing."""
        if not self.lists:
            return ""
        num_id, level = _val(properties, "numPr", "numId"), _int(_val(properties, "numPr", "ilvl"))
        style, seen = _val(properties, "pStyle") or self.default_style, set()
        while style and style not in seen and (num_id is None or level is None):
            seen.add(style)
            own_id, own_level = self.by_style.get(style, (None, None))
            if num_id is None and own_id is not None:
                num_id = own_id
                if level is None:
                    level = self.style_level.get((own_id, style), own_level)
            elif level is None and num_id is not None and own_id == num_id:
                level = self.style_level.get((own_id, style), own_level)
            style = self.parent.get(style)
        found, level = self.lists.get(num_id), level or 0
        if found is None or level not in found.levels:
            return ""
        counts = self.counts.setdefault(found.abstract, {})
        for n, start in found.starts.items():
            if n <= level and (num_id, n) not in self.started:
                self.started.add((num_id, n))
                if n == level:
                    counts[n] = start - 1
                    self._restart(found, counts, n)
        counts[level] = counts.get(level, found.levels[level].start - 1) + 1
        self._restart(found, counts, level)
        return self._show(found, counts, level)

    @staticmethod
    def _restart(found: NumberedList, counts: dict[int, int], level: int):
        for n in [n for n in counts if n > level]:
            after = found.levels[n].restart if n in found.levels else None
            if after is None or level + 1 <= after:
                del counts[n]

    def _show(self, found: NumberedList, counts: dict[int, int], level: int) -> str:
        own = found.levels[level]
        if own.style == "bullet":
            return ""
        out, i = "", 0
        while i < len(own.text):
            n = int(own.text[i + 1]) - 1 if own.text[i] == "%" and own.text[i + 1:i + 2] in tuple("123456789") else None
            if n is None:
                out += own.text[i]
                i += 1
                continue
            i += 2
            if n in found.levels:
                self.doubtful = self.doubtful or n < level and n not in counts
                style = "decimal" if own.legal and found.levels[n].style not in ("none", "bullet", "decimalZero") else found.levels[n].style
                out += self._number(counts.get(n, found.levels[n].start), style)
        return out.strip()

    def _number(self, n: int, style: str) -> str:
        if style in ("none", "bullet"):
            return ""
        if style in ("lowerLetter", "upperLetter") and n > 0:
            text = chr(97 + (n - 1) % 26) * min((n - 1) // 26 + 1, 30)
            return text.upper() if style == "upperLetter" else text
        if style in ("lowerRoman", "upperRoman") and 0 < n < 4000:
            text, left = "", n
            for value, sign in zip((1000, 900, 500, 400, 100, 90, 50, 40, 10, 9, 5, 4, 1),
                                   "m cm d cd c xc l xl x ix v iv i".split()):
                text += sign * (left // value)
                left %= value
            return text.upper() if style == "upperRoman" else text
        if style == "decimalZero":
            return f"{n:02}"
        if style == "ordinal":
            return f"{n}{'th' if n % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"
        self.unusual = self.unusual or style != "decimal"
        return str(n)
