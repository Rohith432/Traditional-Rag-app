"""Find the documents a question names, by file name. Time grows with the question plus the library, not their product."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from itertools import islice
from os.path import splitext

from app.query.words import clean, content
from app.scripts import UNSPACED

KIND = ("agreement|contract|doc|document|file|guide|handbook|manual|memo|notes|paper|pdf|plan|policy|presentation|"
        "proposal|report|sheet|spreadsheet|summary|specification|spec")
BETWEEN = re.compile(r"[\s_\-.,()\[\]+&'#%!@~=$]*")  # what may stand between the words of a name
# Parts people leave out when they name a file: versions, dates and numbers.
EXTRA = re.compile(r"final|draft|copy|new|old|latest|signed|updated|revised|version|rev|v?\d+", re.I)
VERB = r"(?:summari[sz]e|sum up|compare|(?:summary|overview|gist|comparison|differences?) (?:of|between))"
LINK = r"(?:and|with|to|versus|vs\.?|against|or|,|&)"
NUMBERED = re.compile(r"section|page|chapter|part|step|top|clause|article|appendix|table|figure|day|year", re.I)
VERSION = r"(?:v|version |rev )?\d+"
NEAR = 40  # letters around a name that say whether it is one
MOST = 20  # names read from one question


@dataclass(frozen=True)
class Name:
    start: int
    end: int
    typed: str
    document_ids: tuple[str, ...]  # empty if the words fit several documents
    partial: bool = False  # only part of the file name was typed
    exact: bool = False  # typed with its extension


@dataclass
class _Key:
    """Files whose names have the same letters in a row."""
    parts: list[str]
    cuts: set[int]
    stem: str
    full: dict[str, list[str]] = field(default_factory=dict)  # extension -> document ids
    partial: list[tuple[str, list[str]]] = field(default_factory=list)  # document id, all parts of its name


def find_names(question: str, documents: list[dict]) -> list[Name]:
    """Documents named in clean(question), left to right. A longer name wins over one inside it."""
    question = clean(question)
    keys, longest = _index(documents, question.lower())
    found: list[Name] = []
    commands = bool(re.match(rf"(?:(?:please|can you|could you) )*{VERB}\b", question, re.I))
    for start, end, key in _places(question, keys, longest):
        if name := _read(question, start, end, key, commands):
            found.append(name)
    out: list[Name] = []
    for n in sorted(found, key=lambda n: (n.start, -n.end, not n.exact, n.partial)):
        if not out or n.start >= out[-1].end:
            out.append(n)
    return out[:MOST]


def _pieces(text: str) -> list[tuple[int, int]]:
    """Runs of letters and digits. A run in a script without spaces is one piece."""
    out, start, last = [], 0, ""
    for i, c in enumerate(text):
        kind = ("unspaced" if re.match(UNSPACED, c) else "word" if c.isalnum() else
                last if unicodedata.category(c)[0] == "M" else "")
        if kind != last:
            if last:
                out.append((start, i))
            start, last = i, kind
    return out + [(start, len(text))] if last else out


def _index(documents: list[dict], question: str) -> tuple[dict[str, _Key], int]:
    keys: dict[str, _Key] = {}

    def key(parts: list[str], stem: str) -> _Key:
        letters = "".join(parts).lower()
        if letters not in keys:
            cuts, at = {0}, 0
            for p in parts:
                cuts.add(at := at + len(p))
            keys[letters] = _Key(parts, cuts, stem)
        return keys[letters]
    longest = 0
    for d in documents:
        stem, suffix = splitext(clean(d["filename"]))
        parts = [stem[a:b] for a, b in _pieces(stem)]
        if not parts or parts[0].lower() not in question and not EXTRA.fullmatch(parts[0]):
            continue
        longest = max(longest, len(parts))
        key(parts, stem).full.setdefault(suffix.lower(), []).append(d["id"])
        core = list(parts)
        while core and EXTRA.fullmatch(core[-1]):
            core.pop()
        while core and EXTRA.fullmatch(core[0]):
            core.pop(0)
        if core and core != parts:
            key(core, "").partial.append((d["id"], parts))
    return keys, longest


def _places(question: str, keys: dict[str, _Key], longest: int):
    """Every run of whole words in the question whose letters are those of a name."""
    if not keys:
        return
    pieces = _pieces(question)
    sizes = max(map(len, keys))
    for i, (start, _) in enumerate(pieces):
        letters, cuts = "", {0}
        for j in range(i, min(len(pieces), i + longest)):
            a, b = pieces[j]
            if j > i and not BETWEEN.fullmatch(question, pieces[j - 1][1], a):
                break
            letters += question[a:b].lower()
            cuts.add(len(letters))
            if len(letters) > sizes:
                break
            if (key := keys.get(letters)) and cuts <= key.cuts:
                yield start, b, key
    lower = question.lower()
    for letters, key in keys.items():  # these scripts show no word ends, so look anywhere
        if re.match(UNSPACED, letters[0]) and letters in lower:
            for m in islice(re.finditer(re.escape(letters), lower), 3):
                yield m.start(), m.end(), key


def _read(question: str, start: int, end: int, key: _Key, commands: bool) -> Name | None:
    before, after = question[max(0, start - NEAR):start], question[end:end + NEAR]
    if re.search(r"\w[\-_./\\]$", before):  # the end of a longer file name
        return None
    for suffix, ids in key.full.items():
        rest = question[end + len(suffix):end + len(suffix) + 2]
        if suffix and question[end:end + len(suffix)].lower() == suffix and not re.match(r"\w|[\-_./\\]\w", rest):
            stop = end + len(suffix)
            return Name(start, stop, question[start:stop], tuple(dict.fromkeys(ids)), exact=True)
    if re.match(r"[\-_./\\]\w", after):  # another extension, or a longer name
        return None
    typed = question[start:end]
    if key.full and _distinct(typed, before, after, key.parts, key.stem, commands):
        ids = next(iter(key.full.values())) if len(key.full) == 1 else []
        return Name(start, end, typed, tuple(dict.fromkeys(ids)))
    if len(key.partial) == 1:
        document_id, parts = key.partial[0]
        if _distinct(typed, before, after, key.parts, "", commands) and not _other_version(before, after, parts):
            return Name(start, end, typed, (document_id,), partial=True)
    return None


def _distinct(typed: str, before: str, after: str, parts: list[str], stem: str, commands: bool) -> bool:
    """Whether typed words look like a file name: 'policy' or 'annual leave' are ordinary words until something in the
    question says otherwise. Even then only some questions are limited to the file; see understand()."""
    letters = "".join(parts)
    if re.search(rf"\b(?:{KIND}) (?:named|called|titled) [\"'“]?$", before, re.I) and len(letters) > 1:
        return True
    if re.match(r"[\"'”]? (?:file|document|doc|pdf|spreadsheet|presentation)\b", after, re.I) and len(letters) > 1:
        return not re.search(r"\b(?:a|an|any|each|every|which|what|no|new) $", before, re.I)
    if len(letters) < 4:
        return False
    if re.search(r"\d", letters) and re.search(r"[^\W\d]", letters) and not NUMBERED.fullmatch(parts[0]):
        return True
    if len(content(" ".join(parts))) > 2 or len(re.findall(UNSPACED, letters)) > 3:
        return True
    if len(parts) > 1 and (any(re.fullmatch(KIND, p, re.I) for p in parts)
                           or typed == stem and re.search(r"[_\-.]|[A-Z]", stem)):
        return True
    # "summarise the handbook" and "compare handbook and contract", but not "summarise the policy changes"
    return bool(commands and re.search(rf"(?:{VERB}|{LINK}) (?:the |my |our |both )?$", before, re.I)
                and re.match(rf"\s*(?:$|[.?!,;]|{LINK}\s)", after, re.I))


def _other_version(before: str, after: str, parts: list[str]) -> bool:
    """'hr policy 2022' does not name hr_policy_2024.pdf."""
    own = {re.sub(r"\D", "", p) for p in parts}
    near = [re.match(rf"[\s_\-.,()]*({VERSION})\b", after, re.I), re.search(rf"\b({VERSION})[\s_\-.,()]*$", before, re.I)]
    return any(n and re.sub(r"\D", "", n[1]) not in own for n in near)


def mask(question: str, names: list[Name]) -> str:
    """The question with § for each file name, so that words inside names are not read as requests."""
    question = clean(question)
    for n in sorted(names, key=lambda n: -n.start):
        question = f"{question[:n.start]}§{question[n.end:]}"
    return question
