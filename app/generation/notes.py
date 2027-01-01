"""Take the MISSING and CONFLICT lines off the end of an answer.

When a line could be either, it stays in the answer: a stray note does less harm than lost text.
"""
from __future__ import annotations

import re

from app.generation.checks import CITATION, CLOSING, cited_numbers
from app.interfaces import Hit

# Capitals only: "Missing: the invoice" is an ordinary sentence.
NOTE = re.compile(r"(?:[-*•]\s+)?[*_`]*(MISSING|CONFLICT)[*_`]*\s*[:：](.*)")
LABEL = re.compile(r"(?:[-*•]\s+)?[*_`]*[A-Z][A-Z /&-]+[*_`]*\s*[:：]")
NOTHING = re.compile(r"(?:none|nothing|no|n/?a)?\W*", re.I)
JOINING = re.compile(r"\b(?:and|vs|versus|or|with|sources?|none|nothing|no|n/?a)\b|\W", re.I)


def split_notes(text: str, sources: list[Hit]) -> tuple[str, list[str], list[list[int]]]:
    """The visible answer, what is missing, and the source numbers of each conflict. Reading goes up from the end, past
    one closing line, and stops at the first line that is not a note."""
    lines = text.rstrip().split("\n")
    own = _answer_lines(lines, len(sources))
    missing, conflicts, kept, end, closing, quotes = [], [], [], len(lines), "", None
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i].strip()
        if not line:
            continue
        m = NOTE.fullmatch(line)
        if not m:
            if end == len(lines) and not closing and CLOSING.fullmatch(line):
                closing = line
                continue
            break
        kind, rest, body = m[1], m[2].strip(" *_`"), _plain(m[2])
        if quotes is None:
            quotes = "\n".join(" ".join(f"{h.text}\n{h.parent_text}".split()) for h in sources)
        if kind == "MISSING" and (own[i] or not body) or body and f"{kind}: {body}" in quotes:
            break
        if kind == "MISSING":
            missing += [] if NOTHING.fullmatch(body) else [body]
        else:
            words = JOINING.sub("", body)
            bare = words.isdigit() and not CITATION.search(rest)  # "1 and 2", without brackets
            numbers = {int(n) for n in re.findall(r"\d+", rest)} if bare else cited_numbers(rest)
            if len(numbers := {n for n in numbers if 1 <= n <= len(sources)}) > 1:
                conflicts.append(sorted(numbers))
            if words and not bare:  # the model explained the conflict here, so show that
                kept.append(rest)
        end = i
    if end == len(lines):
        return text.strip(), [], []
    visible = "\n".join(lines[:end]).strip()
    return ("\n\n".join(filter(None, [visible, *reversed(kept), closing])), list(dict.fromkeys(reversed(missing))),
            [list(c) for c in dict.fromkeys(tuple(c) for c in reversed(conflicts))])


def _answer_lines(lines: list[str], sources: int) -> list[bool]:
    """Which lines are answer text although they may look like a MISSING note: those with a valid citation, and those in
    a list of labels (PRESENT: ..., MISSING: ...) or under a line that ends in a colon."""
    out, listed, above = [], False, ""
    for line in map(str.strip, lines):
        note = NOTE.fullmatch(line)
        cited = any(1 <= n <= sources for n in cited_numbers(line))
        if not line:
            listed = False
        elif not note:
            listed = bool(LABEL.match(line))
        else:
            listed = listed or note[1] == "MISSING" and cited or _plain(above).endswith((":", "："))
        out.append(listed)
        above = line if line and not note else "" if note else above
    return out


def _plain(text: str) -> str:
    return " ".join(CITATION.sub("", text).split()).strip(" *_`")
