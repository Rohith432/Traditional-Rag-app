"""Take the MISSING and CONFLICT lines off the end of an answer."""
from __future__ import annotations

import re

from app.generation.checks import CITATION, cited_numbers
from app.interfaces import Hit

# Capitals only: "Missing: the invoice" is an ordinary sentence.
NOTE = re.compile(r"([-*•]\s+)?[*_`]*(MISSING|CONFLICT)[*_`]*\s*[:：](.*)")
BULLET = re.compile(r"(?:[-*•]|\d{1,2}[.)])\s+(.*)")
NOTHING = re.compile(r"(?:none|nothing|no|n/?a)?\W*", re.I)


def split_notes(text: str, sources: list[Hit]) -> tuple[str, list[str], list[list[int]]]:
    """The visible answer, what is missing, and the source numbers of each conflict. Reading stops at the first line from
    the end that is not a note, and a line quoted from a source is never one."""
    lines, missing, conflicts = text.rstrip().split("\n"), [], []
    end, kept, bullets = len(lines), [], []
    quotes = None
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i].strip()
        if not line:
            continue
        m = NOTE.fullmatch(line)
        if not m:
            item = BULLET.fullmatch(line)
            if not item or CITATION.search(line):
                break
            bullets.append(_plain(item[1]))  # notes only if a bare "MISSING:" stands above them
            continue
        kind, rest, body = m[2], m[3].strip(" *_`"), _plain(m[3])
        if bullets and (kind == "CONFLICT" or body):
            break
        if body:
            if quotes is None:
                quotes = "\n".join(" ".join(f"{h.text}\n{h.parent_text}".split()) for h in sources)
            if f"{kind}: {body}" in quotes or kind == "MISSING" and m[1] and CITATION.search(rest):
                break
        if kind == "MISSING":
            missing += [b for b in bullets or [body] if not NOTHING.fullmatch(b)]
        else:
            numbers = cited_numbers(rest) or {int(n) for n in re.findall(r"\d+", rest) if re.fullmatch(r"[\d\s,]+", rest)}
            if len(numbers := {n for n in numbers if 1 <= n <= len(sources)}) > 1:
                conflicts.append(sorted(numbers))
            if len(re.findall(r"\w+", body)) > 3:  # the model explained the conflict here, so show that
                kept.append(rest)
        end, bullets = i, []
    visible = "\n".join(lines[:end]).strip()
    return ("\n\n".join([visible, *reversed(kept)]).strip(), list(dict.fromkeys(reversed(missing))),
            [list(c) for c in dict.fromkeys(tuple(c) for c in reversed(conflicts))])


def _plain(text: str) -> str:
    return " ".join(CITATION.sub("", text).split()).strip(" *_`")
