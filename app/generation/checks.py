"""Partial checks on an answer: which sources each sentence cites, and which figures those sources contain.

Meaning is not checked. Number words are understood in English sources only.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal

from app.scripts import UNSPACED

CITATION = re.compile(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]")

# ---------- sentences ----------
END = re.compile(r"(?:[.!?\u0964]+[\"'”’)*_]*(?P<after>(?:\s*\[\d{1,3}\])*)(?=\s|$)|[。！？](?:\s*\[\d{1,3}\])*)")
ABBREVIATION = re.compile(r"(?:\b(?i:e\.g|i\.e|cf|vs|dr|mrs?|ms|prof|st|inc|ltd|approx|ca|fig|sec|art|pp?|max|min)|\b[A-Z])$")
NUMBER_SIGN = re.compile(r"\bn[or]$", re.I)  # "No. 5"
ITEM = re.compile(r"\s*(?:[-*•]|[*_]*\d{1,3}[.)][*_]*)\s+")
BULLET = re.compile(r"[-*•]\s+")
LIST_NUMBER = re.compile(r"[\s*_>-]*(\d{1,3})[.)][*_]*[ \t]+(?=[^\s\[])")
HEADING = re.compile(r"#+\s|(?:\*\*|__)[^*_]+(?:\*\*|__)$")
# The model is told to say what is missing and where sources disagree; that has no source to cite. A rule such as
# "No information may be shared" does need one, so only these forms count.
SOURCES = r"(?:sources?|documents?|passages?|excerpts?|files?)"
NOT = r"(?: not|n['’]t)"
TELLS = (r"(?:say|state|mention|specify|give|contain|provide|include|cover|describe|explain|list|show|name|"
         r"indicate|answer|address|define)")
TOLD = (r"(?:stated|specified|mentioned|given|contained|provided|included|covered|described|explained|listed|shown|named|"
        r"defined|found|find|say|information|details?|mention|answer)")
ABOUT_SOURCES = re.compile(
    rf"\b{SOURCES} (?:\w+ )?(?:(?:do|does|did){NOT} (?:\w+ )?(?:{TELLS}|agree)|{TELLS}s? (?:no|nothing|only)|only {TELLS}s?|"
    rf"(?:is|are){NOT} (?:clear|specific|consistent)|disagree|conflict|differ)\b"
    rf"|\bnothing (?:in|from) (?:\w+ ){{0,2}}{SOURCES}\b"
    rf"|\b(?:not?|nothing|neither|cannot|can['’]t)\b(?:(?!\b(?:must|may|shall|should)\b).){{0,60}}"
    rf"\b{TOLD}\b.{{0,60}}\b(?:in|by) (?:\w+ ){{0,2}}{SOURCES}\b"
    rf"|\b(?:is|are|was|were){NOT} (?:\w+ )?in (?:\w+ ){{0,2}}{SOURCES}\b"
    r"|\bthere (?:is|are|was|were) no (?:information|details?|mention)(?= (?:about|on|of|for|regarding)\b|\W*$)"
    rf"|(?:\b(?:is|are|was|were){NOT}|(?:^|\|) *not) (?:stated|specified|mentioned)(?=\W*$|[.,;]| *\|)", re.I)
# A polite last line, which states nothing.
CLOSING = re.compile(
    r"(?:if you [^.,]{0,60}, )?(?:please )?(?:let me know|feel free to ask|just ask|tell me if|(?:i )?hope (?:this|that|it) helps|"
    r"(?:i(?:['’]m| am) )?happy to help|av[ií]same|d[ií]game si|espero que)\b[^.!?]{0,100}[.!]?|[^.!?]{1,150}[?？]", re.I)


@dataclass
class Sentence:
    text: str  # without its citations
    cited: set[int]
    block: int
    start: int = 0  # text[start:end] is the sentence with its citations, without a list marker
    end: int = 0
    items: int = 0  # length of the list this sentence introduces
    header: bool = False  # the first row of a table

    @property
    def frames(self) -> bool:
        """It announces or names what follows."""
        return self.header or self.text.startswith("#") or self.text.strip(" *_").endswith(":")

    @property
    def only_about_sources(self) -> bool:
        """It says that the sources lack something, and nothing else that can be used."""
        named = re.search(rf"\b{SOURCES}\b", self.text, re.I)
        return bool(named and ABOUT_SOURCES.search(self.text)) and not figures(self.text)

    @property
    def closes(self) -> bool:
        return bool(CLOSING.fullmatch(self.text)) and not figures(self.text)

    @property
    def needs_source(self) -> bool:
        plain = self.text.strip(" *_")
        if (self.cited or self.header or self.closes or plain.endswith((":", "?")) or HEADING.match(self.text)
                or ABOUT_SOURCES.search(plain)):
            return False
        return len(re.findall(r"\w+", plain)) > 3 or len(plain) > 30 or bool(figures(plain))


def sentences(text: str) -> list[Sentence]:
    """A citation after the full stop also covers the uncited sentences before it in the paragraph, one on a line
    ending in a colon covers the list below it, and one in a table covers the rows without their own."""
    out: list[Sentence] = []
    block, numbering, lead, rows, at = 0, {0}, None, [], 0  # lead: the sentence above a list; at: where the line starts
    for raw in text.split("\n"):
        line, here = raw.strip(), at + len(raw) - len(raw.lstrip())
        at += len(raw) + 1
        if line.startswith("|"):  # every row counts as one sentence
            lead = None
            if re.search(r"\w", line):
                rows.append(Sentence(CITATION.sub("", line), cited_numbers(line), block, here, here + len(line)))
                out.append(rows[-1])
            elif len(rows) == 1 and "-" in line:
                rows[0].header = True
            continue
        _share(rows)
        rows = []
        if not line:
            block += 1
            continue
        item = bool(ITEM.match(line))
        if (m := LIST_NUMBER.match(line)) and int(m[1]) - 1 in numbering:
            numbering.add(int(m[1]))
            line, here = line[m.end():], here + m.end()
        if not item:
            lead = None
        elif lead:
            lead.items += 1
        first = len(out)
        for a, b, after in _split(line):
            piece = line[a:b]
            cited, body = cited_numbers(piece), CITATION.sub("", piece).strip()
            alone = not re.search(r"\w", body)
            if not alone:
                a += len(piece) - len(piece.lstrip())
                if a == 0 and (m := BULLET.match(line)):
                    a = m.end()
                out.append(Sentence(body, cited or (set(lead.cited) if item and lead else set()), block,
                                    here + a, here + a + len(line[a:b].rstrip())))
            elif cited and len(out) > first:
                out[-1].end = here + a + len(piece.rstrip())
            if cited and (after or alone) and out:
                paragraph = out[-1].block
                for s in reversed(out if alone else out[:-1]):
                    if s.cited or s.block != paragraph:
                        break
                    s.cited |= cited
        if out and out[-1].text.strip(" *_").endswith(":"):
            lead = out[-1]
    _share(rows)
    return out


def _share(rows: list[Sentence]):
    cited = set().union(*(r.cited for r in rows))
    for r in rows:
        r.cited = r.cited or set(cited)


def cited_numbers(text: str) -> set[int]:
    return {int(n) for m in CITATION.finditer(text) for n in re.findall(r"\d+", m[1])}


def _split(line: str):
    """Yield the start and end of each sentence, and whether its citations follow its full stop."""
    start = 0
    for m in END.finditer(line):
        before, rest = line[start:m.start()], line[m.end():].lstrip()
        if m[0].startswith(".") and not m["after"] and rest and (
                rest[0].islower() or ABBREVIATION.search(before) or NUMBER_SIGN.search(before) and rest[0].isdigit()):
            continue
        yield start, m.end(), "[" in m[0]
        start = m.end()
    if line[start:].strip():
        yield start, len(line), False


# ---------- figures ----------
NUMBER = re.compile(r"(?<!\w)(?:\d{1,3}(?: \d{3})+(?!\d)(?:[.,]\d+)?|\.\d+|\d+(?:[.,'’]\d+)*)")
CODE = re.compile(r"(?<!\w)([^\W\d_]+)([-/]?)(\d\w*(?:[.-]\w*\d\w*)*)")
AREA = re.compile(r"[cdkm]?m[23]", re.I)
SCALE = {"hundred": 2, "thousand": 3, "k": 3, "lakh": 5, "million": 6, "mn": 6, "m": 6, "crore": 7, "billion": 9, "bn": 9}
SCALED = re.compile(rf"\s?({'|'.join(SCALE)})\b", re.I)
ONES = "one two three four five six seven eight nine".split()
TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
ORDINALS = "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split()
WORDS = ({w: n for n, w in enumerate(["zero", *ONES, *TEENS])} | {w: 10 * n for n, w in enumerate(TENS, 2)}
         | {w: n for n, w in enumerate(ORDINALS, 1)})
WORD = re.compile(rf"\b(?:({'|'.join(TENS)})[- ]({'|'.join(ONES + ORDINALS[:9])})|({'|'.join(WORDS)}))\b", re.I)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
MONTH = re.compile(rf"\d(?:st|nd|rd|th)?\.? (?:of )?({'|'.join(MONTHS)})|\b({'|'.join(MONTHS)})[a-z]*\.? \d", re.I)


@dataclass
class Figure:
    shown: str
    readings: set[str] = field(default_factory=set)  # any one is enough
    parts: list[str] = field(default_factory=list)   # or all of these, as in a date
    code: str = ""                                   # or this pattern in the text


class Evidence:
    def __init__(self, text: str):
        self.text, self.numbers = _plain(text), set()
        spelled = WORD.sub(lambda m: str(WORDS[m[1].lower()] + WORDS[m[2].lower()] if m[1] else WORDS[m[3].lower()]), self.text)
        for f in _numbers(re.sub(r"\b[vV](?=\d)", "v ", spelled), strict=True):
            self.numbers |= f.readings | set(f.parts)
        self.numbers |= {str(int(a) * 100 + int(b)) for a, b in re.findall(r"\b(\d) hundred(?: and)? (\d\d?)\b", spelled, re.I)}
        self.numbers |= {str(MONTHS.index((a or b).lower()) + 1) for a, b in MONTH.findall(spelled)}

    def has(self, f: Figure) -> bool:
        return bool(f.readings & self.numbers or f.parts and set(f.parts) <= self.numbers
                    or f.code and re.search(f.code, self.text, re.I))


def figures(text: str) -> list[Figure]:
    """Numbers, and codes such as KP300."""
    found, text = [], _plain(text)

    def code(m):
        letters, dash, _ = m.groups()
        if AREA.fullmatch(m[0]):
            return " "
        if letters.lower() == "v" or dash and not letters.isupper():  # v2.1, mid-2024
            return f"{letters} {m[3]}"
        found.append(Figure(m[0], code=_pattern(m[0])))
        return " "
    return _numbers(CODE.sub(code, text)) + found


def _plain(text: str) -> str:
    text = re.sub(r"(?<=\d)[\u2070-\u2079\u00b9\u00b2\u00b3]+|(?=[\u00bc-\u00be])", " ", text)  # 10², 2½
    text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in unicodedata.normalize("NFKC", text))
    text = re.sub(rf"(?<={UNSPACED})(?=\d)|(?<=\d)(?={UNSPACED})", " ", text)
    return re.sub(r"(?<=\d):00\b", "", text)


def _pattern(code: str) -> str:
    runs = re.findall(r"[^\W\d_]+|\d+", code)
    if runs[-1] == "s":
        runs.pop()
    return r"(?<![^\W_])" + r"[\W_]{0,2}".join(map(re.escape, runs)) + r"s?(?![^\W_])"


def _numbers(text: str, strict: bool = False) -> list[Figure]:
    """Strict: 1.5 million is not also 1.5. An answer may add the unit of a table column, so there it can be both."""
    out = []
    for m in NUMBER.finditer(text):
        f = _read(m[0])
        if scale := SCALED.match(text, m.end()):
            scaled = {_canon(format(Decimal(r).scaleb(SCALE[scale[1].lower()]), "f"))
                      for r in f.readings if r.count(".") < 2}
            f.readings = scaled if strict and scale[1].lower() != "m" else f.readings | scaled
        if name := re.search(r"\b[A-Z]{1,6} $", text[:m.start()][-8:]):  # "KP 300" for KP300
            f.code = _pattern(name[0] + m[0])
        out.append(f)
    return out


def _read(token: str) -> Figure:
    """12,5 is a decimal, 1,250 is not, and 1.250 may be either."""
    if " " in token:
        return Figure(token, _read(token.replace(" ", "")).readings, [_canon(p) for p in re.findall(r"\d+", token)])
    parts, marks = re.split(r"[.,'’]", token), re.findall(r"[.,'’]", token)
    joined, last = _canon("".join(parts)), marks[-1] if marks else ""
    decimal = _canon("".join(parts[:-1]) + "." + parts[-1])
    grouped = len(parts[-1]) == 3 and 0 < len(parts[0]) < 4 and parts[0] != "0" and all(len(p) in (2, 3) for p in parts[1:])
    if not marks:
        return Figure(token, {joined})
    if len(set(marks)) > 1:
        return Figure(token, {decimal})
    if len(marks) == 1:
        return Figure(token, ({joined} if grouped else set()) | ({decimal} if last == "." or not grouped else set()))
    if grouped:
        return Figure(token, {joined})
    pieces = [_canon(p) for p in parts]
    date = last == "." and len(parts) == 3 and len(parts[2]) in (2, 4) and int(parts[0]) < 32 and int(parts[1]) < 13
    return Figure(token, {".".join(pieces)}, pieces if date or last == "," else [])


def _canon(number: str) -> str:
    whole, _, fraction = number.partition(".")
    fraction = fraction.rstrip("0")
    return (whole.lstrip("0") or "0") + ("." + fraction if fraction else "")
