"""Look at the question again after the search, by rules and without another search or model call.

The passages can show what the question alone could not: that the answer is a list or a procedure, or that there are several
versions of the same document. They also give better questions to ask next, in words the documents use."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePath

from app.interfaces import Hit, Understood
from app.query.intent import summary_topic
from app.query.names import mask, find_names
from app.query.words import content
from app.query.understand import INSTRUCTION

ITEM = re.compile(r"^\s*(?:[-*•▪‣]|\(?[a-z\d]{1,2}[.)])\s+\S", re.M)
STEP = re.compile(r"^\s*(?:step\s+)?\d{1,2}[.):]\s+(?:\*\*)?([A-Za-z]+)", re.M | re.I)
DOES = re.compile(r"^(?:add|agree|apply|ask|attach|book|call|change|check|choose|clean|click|close|complete|confirm|connect|contact|copy|create|"
                  r"cut|disconnect|download|drain|enter|fill|find|fit|follow|get|give|go|hold|insert|install|keep|let|log|lock|make|move|open|pay|"
                  r"place|press|print|pull|push|put|read|record|refit|remove|replace|report|request|reset|return|save|scan|select|send|set|sign|"
                  r"start|stop|submit|switch|take|tell|test|tighten|turn|unlock|unplug|update|upload|use|visit|wait|wash|write)$", re.I)
ONE_FACT = re.compile(r"^\W*(?:who|when|where|why|is|are|was|were|does|do|did|can|could|has|have|will|would|should|may|must|"
                      r"how (?:much|many|long|often|soon|far|old|big|high))\b", re.I)
HOW = re.compile(r"\b(?:how (?:is|are|does|do|can|should|must)|process|procedure|steps?)\b", re.I)
SEVERAL = re.compile(r"^\W*(?:(?:what|which)\b(?! (?:is|was|does|time|day|date)\b)|.*\b(?:all|every|any)\b)", re.I)
VERSION = re.compile(r"(?:[\W_]*(?:\b|_)(?:v(?:er(?:sion)?)?[\W_]*\d+(?:\.\d+)*|(?:19|20)\d\d(?:[-_.]\d\d){0,2}|final|draft|old|new|latest|current|copy|"
                     r"revised|updated|amended|\(\d+\)|\d)(?=$|[\W_]))+", re.I)
MOST = 3
# A heading or file name is text from a file, and a tap sends it as the user's own question. So only short, plain names pass.
ORDER = re.compile(r"\b(?:reply|respond|answer|say|tell|write|output|print|pretend|act|always|never|ignore|you|must|from now on|only)\b", re.I)


def _plain_name(text: str, words: int = 8) -> bool:
    return (0 < len(text.split()) <= words and len(text) <= 80 and not re.search(r"[^\w\s&/,'’()+.-]|\.\s", text)
            and not ORDER.search(text) and not INSTRUCTION.search(text))


def reconsider(u: Understood, hits: list[Hit]) -> str:
    """The intent after the search. Only "fact", which is also what is given when the rules are unsure, is ever changed."""
    if u.intent != "fact" or not hits:
        return u.intent
    question, best = u.standalone, hits[0]
    lines = [line for line in best.text.splitlines() if line.strip()]
    items = len(ITEM.findall(best.text))
    steps = sum(bool(DOES.match(w)) for w in STEP.findall(best.text))
    if steps >= 3 and HOW.search(question) and not ONE_FACT.match(question):
        return "how_to"
    if items >= 3 and 2 * items >= len(lines) and SEVERAL.search(question) and not ONE_FACT.match(question) and steps < 3:
        return "list"
    return "fact"


def versions(hits: list[Hit]) -> list[list[str]]:
    """File names of the same document in several versions, such as leave-2023.pdf and leave-2024.pdf."""
    groups: dict[tuple, dict[str, str]] = defaultdict(dict)
    for h in hits:
        name = PurePath(h.filename)
        stem = VERSION.sub("", name.stem).strip(" -_.()").lower()
        if len(stem) > 2:
            groups[re.sub(r"[\W_]+", " ", stem), name.suffix.lower()].setdefault(h.filename, h.dated)
    return [sorted(g, key=lambda f: (g[f], f)) for g in groups.values() if len(g) > 1]


def suggestions(u: Understood, status: str, hits: list[Hit], cited: list[int] = ()) -> list[str]:
    """Questions to ask next. Each one is about a document or heading that was really found."""
    out: list[str] = []

    def add(question: str, *names: str):
        if question not in out and len(out) < MOST and all(map(_plain_name, names)):
            out.append(question)
    used = {hits[n - 1].filename for n in cited}
    if u.intent != "comparison":
        for group in versions(hits):
            if used & set(group):
                add(f"What changed between {group[-2]} and {group[-1]}?", *group[-2:])
    words = {w.lower()[:5] for w in content(mask(u.standalone, find_names(u.standalone, [])))}
    vague = u.intent == "fact" and len(words) <= 1
    if status in ("not_found", "partial") or vague or u.intent == "summary" and not summary_topic(u.standalone):
        asked = u.standalone.lower()
        for h in hits:
            title = " ".join(re.split(r" > |\n", h.section)[-1].strip(" #*:.").split())
            near = {w.lower()[:5] for w in content(f"{h.section} {h.text}")}
            if not content(title) or not _plain_name(title):
                continue
            if title.lower() in asked and h.filename.lower() in asked:  # this is what was just asked
                continue
            if words & near or u.intent == "summary":
                add(f'What does {h.filename} say about "{title}"?', h.filename)
    return out


def to_summarise(filenames: list[str]) -> list[str]:
    return [f"Summarise {name}" for name in filenames if _plain_name(name)][:MOST]
