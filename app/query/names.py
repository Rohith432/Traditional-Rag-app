"""Find the documents a question names, by file name."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePath

from app.query.words import clean, content
from app.scripts import UNSPACED

KIND = ("agreement|contract|doc|document|file|guide|handbook|manual|memo|notes|paper|pdf|plan|policy|presentation|"
        "proposal|report|sheet|spreadsheet|summary|specification|spec")
GAP = r"[\s_\-.,()\[\]+&]"
# Parts people leave out when they name a file: versions, dates and numbers.
EXTRA = re.compile(r"final|draft|copy|new|old|latest|signed|updated|revised|version|rev|v?\d+", re.I)
VERB = r"(?:summari[sz]e|sum up|compare|(?:summary|overview|gist|comparison|differences?) (?:of|between))"
LINK = r"(?:and|with|to|versus|vs\.?|against|or|,|&)"
NUMBERED = re.compile(r"(?:section|page|chapter|part|step|top|clause|article|appendix|table|figure|day|year)\b", re.I)
VERSION = re.compile(rf"(?:v|version |rev )?\d+", re.I)


@dataclass(frozen=True)
class Name:
    start: int
    end: int
    typed: str
    document_ids: tuple[str, ...]
    partial: bool  # only part of the file name was typed


def find_names(question: str, documents: list[dict]) -> list[Name]:
    """Documents named in clean(question), left to right. A longer name wins over one inside it, and a partial name that
    fits several documents names none."""
    question, spans = clean(question), {}
    letters = re.sub(GAP, "", question).lower()
    for d in documents:
        full, stem = clean(d["filename"]), PurePath(clean(d["filename"])).stem
        suffix = full[len(stem):]
        parts = [p for p in re.split(f"{GAP}+", stem) if p]
        if not parts:
            continue
        core = list(parts)
        while core and EXTRA.fullmatch(core[-1]):
            core.pop()
        while core and EXTRA.fullmatch(core[0]):
            core.pop(0)
        if "".join(core or parts).lower() not in letters:  # spares a search per file in a big library
            continue
        found = [(m, False) for m in _spans(question, parts, re.escape(suffix))] if suffix else []
        found += [(m, False) for m in _spans(question, parts, "") if _distinct(question, m, parts, stem)]
        if core and core != parts:
            found += [(m, True) for m in _spans(question, core, "")
                      if _distinct(question, m, core, "") and not _other_version(question, m, parts)]
        for m, partial in found:
            spans.setdefault((*m.span(), partial), []).append(d["id"])
    out = []
    for (start, end, partial), ids in sorted(spans.items()):
        inside = any((a, b) != (start, end) and a <= start and end <= b or (a, b) == (start, end) and partial and not p
                     for a, b, p in spans)
        if not inside and not (partial and len(set(ids)) > 1):
            out.append(Name(start, end, question[start:end], tuple(dict.fromkeys(ids)), partial))
    return out


def _spans(question: str, parts: list[str], suffix: str):
    """Whole-word matches. Without an extension, another extension or a longer file name must not follow."""
    for m in re.finditer(f"{GAP}*".join(map(re.escape, parts)) + suffix, question, re.I):
        before, after = question[:m.start()], question[m.end():]
        if _joined(before[-1:], m[0][0]) or _joined(after[:1], m[0][-1]):
            continue
        if re.search(r"\w[\-_./\\]$", before) or re.match(r"[\-_./\\]\w", after):
            continue
        yield m


def _joined(neighbour: str, letter: str) -> bool:
    """True inside a word. Scripts without spaces have no visible word ends."""
    if not neighbour or re.match(UNSPACED, neighbour) or re.match(UNSPACED, letter):
        return False
    return neighbour.isalnum() or neighbour == "_" or unicodedata.category(neighbour)[0] == "M"


def _distinct(question: str, m: re.Match, parts: list[str], stem: str) -> bool:
    """Whether typed words are surely a file name: 'policy' or 'annual leave' are ordinary words until something in the
    question says otherwise."""
    before, after = question[:m.start()], question[m.end():]
    letters = "".join(parts)
    if re.search(rf"\b(?:{KIND}) (?:named|called|titled) [\"'“]?$", before, re.I) and len(letters) > 1:
        return True
    if re.match(rf"[\"'”]? (?:file|document|doc|pdf|spreadsheet|presentation)\b", after, re.I) and len(letters) > 1:
        return not re.search(r"\b(?:a|an|any|each|every|which|what|no|new) $", before, re.I)
    if len(letters) < 4:
        return False
    if re.search(r"\d", letters) and re.search(r"[^\W\d]", letters) and not NUMBERED.match(parts[0]):
        return True
    if len(content(" ".join(parts))) > 2:
        return True
    if len(re.findall(UNSPACED, letters)) > 3:
        return True
    if len(parts) > 1 and (any(re.fullmatch(KIND, p, re.I) for p in parts)
                           or m[0] == stem and re.search(r"[_\-.]|[A-Z]", stem)):
        return True
    # "summarise the handbook" and "compare handbook and contract", but not "summarise the policy changes"
    return bool(re.match(rf"{VERB}\b", re.sub(r"^(?:please|can you|could you) ", "", question, flags=re.I), re.I)
                and re.search(rf"(?:{VERB}|{LINK}) (?:the |my |our |both )?$", before, re.I)
                and re.match(rf"\s*(?:$|[.?!,;]|{LINK}\s)", after, re.I))


def _other_version(question: str, m: re.Match, parts: list[str]) -> bool:
    """'hr policy 2022' does not name hr_policy_2024.pdf."""
    own = {re.sub(r"\D", "", p) for p in parts}
    near = [re.match(rf"{GAP}*({VERSION.pattern})\b", question[m.end():], re.I),
            re.search(rf"\b({VERSION.pattern}){GAP}*$", question[:m.start()], re.I)]
    return any(n and re.sub(r"\D", "", n[1]) not in own for n in near)


def mask(question: str, names: list[Name]) -> str:
    """The question with § for each file name, so that words inside names are not read as requests."""
    question = clean(question)
    for n in sorted(names, key=lambda n: -n.start):
        question = f"{question[:n.start]}§{question[n.end:]}"
    return question
