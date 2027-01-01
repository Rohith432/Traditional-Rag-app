"""The two forms of an answer. Programs get facts and positions; people get an order to read in.

Both are built by code from the same model answer, so they cannot disagree. Published at /api/schemas.
"""
from __future__ import annotations

import re
from pathlib import PurePath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

VERSION = "1.2"  # the minor number rises when fields are added, the major one when any is removed or changes meaning
DIALECT = "https://json-schema.org/draft/2020-12/schema"

Status = Literal["answered", "partial", "uncited", "not_found", "needs_clarification", "small_talk"]
Check = Literal["passed", "figures_missing", "figures_nearby", "no_source", "not_needed"]


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore")  # 1.x may add fields, so neither old programs nor old saved answers break


# ---------- for programs ----------
class ClaimOut(Model):
    """One sentence of the answer."""
    id: str
    start: int = Field(description="Position in `answer`, in Unicode code points")
    end: int = Field(description="Position after the last character")
    text: str
    source_numbers: list[int] = Field(description="Sources this sentence cites")
    check: Check = Field(description="passed: every figure is in a cited passage. The meaning is not checked. "
                                     "not_needed: headings, and statements about what the documents lack")


class IssueOut(Model):
    """A problem found by code. Use `code` in programs; `message` is for people and may change."""
    code: str
    message: str
    claim_ids: list[str] = []


class Conflict(Model):
    source_numbers: list[int]
    claim_ids: list[str] = []


class SourceOut(Model):
    number: int = Field(description="The [n] used in the answer")
    used: bool = Field(description="Cited in the answer. False: the model read it but did not cite it")
    chunk_id: int
    document_id: str
    filename: str
    location: str
    section: str
    page_start: int | None
    page_end: int | None
    start: int = Field(description="Position in the document's text, in Unicode code points")
    end: int
    text: str
    dated: str = Field(description="Date the document gives for itself, YYYY-MM-DD, or empty. Never the upload date")
    parent_text: str = Field(description="Wider text the model read, or empty")
    parent_page_start: int | None
    parent_page_end: int | None
    scores: dict[str, float]


class Usage(Model):
    input_tokens: int | None = None
    output_tokens: int | None = None


class Answer(Model):
    """An answer for programs. `not_found` and `needs_clarification` are normal results, not errors."""
    schema_version: str = VERSION
    request_id: str = ""
    status: Status
    finish_reason: Literal["stop", "length", "refusal", "other"] | None = Field(None, description="Null: no model was called")
    question: str = Field(description="As typed")
    standalone_question: str = Field(description="As searched, complete without the conversation")
    intent: str = Field("fact", description="fact, how_to, comparison, list, summary, small_talk or unclear")
    intent_before_search: str = Field("", description="The intent read from the question alone, when the passages found changed it")
    assumption: str = Field("", description="How an unclear question was read, or empty")
    answer: str = Field(description="Text with [n] markers")
    claims: list[ClaimOut] = []
    citations: list[int] = []
    missing: list[str] = Field([], description="What the model reports the sources do not say. Empty: none reported")
    conflicts: list[Conflict] = Field([], description="Disagreements the model reports. Empty: none reported")
    suggestions: list[str] = Field([], description="Questions to ask next, about documents that were found")
    issues: list[IssueOut] = []
    warnings: list[str] = Field([], description="The messages of `issues`")
    sources: list[SourceOut] = []
    model: str | None = None
    usage: Usage = Usage()
    timings_ms: dict[str, float] = {}
    cached: bool = False
    conversation_id: str | None = None
    turn_id: str | None = None
    debug: dict[str, Any] | None = None


# ---------- for people ----------
class Inline(Model):
    """A piece of text, or a citation button when `cite` is set."""
    text: str = ""
    bold: bool = False
    cite: int | None = None


class Item(Model):
    level: int = 0
    number: int | None = Field(None, description="The written number of a step; null for a bullet")
    content: list[Inline]


class Block(Model):
    type: Literal["paragraph", "heading", "bullets", "steps", "table"]
    content: list[Inline] = []
    items: list[Item] = []
    header: list[list[Inline]] = []
    rows: list[list[list[Inline]]] = []


class Place(Model):
    """Where to check something. `quote` is the passage itself."""
    number: int
    document_id: str
    filename: str
    where: str = Field(description="Page and section in words")
    page: int | None
    dated: str
    quote: str


class Statement(Model):
    text: str
    source_numbers: list[int]


class Disagreement(Model):
    statements: list[Statement] = Field(description="What the answer says about each side. Empty when that is not clear")
    places: list[Place]


class HumanAnswer(Model):
    """An answer for people, in reading order. Leave out any part that is empty."""
    schema_version: str = VERSION
    status: Status
    notice: str = Field("", description="Read before the answer: why it should not be relied on, or what was asked back")
    understood_as: str = Field("", description="The full question, when a follow-up was completed")
    assumption: str = ""
    answer: list[Block] = []
    cautions: list[str] = Field([], description="Checks that failed, in words. No percentages: none could be justified")
    disagreements: list[Disagreement] = []
    missing: list[str] = []
    next_steps: list[str] = []
    try_asking: list[str] = Field([], description="Questions to offer as buttons")
    sources: list[Place] = Field([], description="Cited passages")
    also_read: list[Place] = Field([], description="Passages the model read but did not cite")
    about: str = Field("", description="How the answer was made, in one line")
    plain_text: str = Field("", description="The same content as text, for chat apps and screen readers")


class Problem(Model):
    """An error, following RFC 9457 (application/problem+json)."""
    type: str
    title: str
    status: int
    detail: str
    instance: str
    errors: list[dict[str, Any]] = []


SCHEMAS = {"answer": Answer, "human-answer": HumanAnswer, "problem": Problem}


def published(name: str) -> dict:
    return {"$schema": DIALECT, "$id": f"/api/schemas/{name}"} | SCHEMAS[name].model_json_schema()


# ---------- building the human form ----------
MARK = re.compile(r"\[(\d{1,3})\]|(?<![\w*])\*\*(?=[^\s*])([^*]+?)(?<=\S)\*\*(?![\w*])|(?<![\w_])__(?=[^\s_])([^_]+?)(?<=\S)__(?![\w_.])|`([^`]+)`")
BULLET = re.compile(r"(\s*)[-*•] +(.*)")
STEP = re.compile(r"(\s*)(\d{1,3})[.)] +(.*)")
RULE = re.compile(r"\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?")


def inline(text: str, bold: bool = False) -> list[Inline]:
    out, at = [], 0
    for m in MARK.finditer(text):
        if m.start() > at:
            out.append(Inline(text=text[at:m.start()], bold=bold))
        if m[1]:
            out.append(Inline(cite=int(m[1])))
        elif m[4]:
            out.append(Inline(text=m[4], bold=bold))
        else:
            out += inline(m[2] or m[3], True)
        at = m.end()
    if at < len(text):
        out.append(Inline(text=text[at:], bold=bold))
    return out


def _cells(line: str) -> list[list[Inline]]:
    return [inline(c.replace("\\|", "|").strip()) for c in re.split(r"(?<!\\)\|", re.sub(r"^\||(?<!\\)\|$", "", line.strip()))]


def blocks(text: str) -> list[Block]:
    """The small part of Markdown that models use. Anything else stays as plain text."""
    out: list[Block] = []
    lines, i = text.split("\n"), 0
    gap = True  # a blank line ends a paragraph, but not a list
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            gap = True
            continue
        last = out[-1] if out else None
        if line.strip().startswith("|") and i < len(lines) and RULE.fullmatch(lines[i].strip()) and "-" in lines[i]:
            table = Block(type="table", header=_cells(line))
            i += 1
            while i < len(lines) and lines[i].strip().startswith("|"):
                row = _cells(lines[i])
                table.rows.append((row + [[]] * len(table.header))[:max(len(table.header), len(row))])
                i += 1
            out.append(table)
        elif m := re.match(r"#{1,6}\s+(.*?)\s*#*$", line.strip()):
            out.append(Block(type="heading", content=inline(m[1])))
        elif (m := re.fullmatch(r"(?:\*\*|__)([^*_]+)(?:\*\*|__):?", line.strip())) and gap:
            out.append(Block(type="heading", content=inline(m[1].rstrip(":"))))
        elif m := STEP.fullmatch(line):
            level = min(len(m[1].expandtabs(4)) // 2, 3)
            item = Item(level=level, number=int(m[2]), content=inline(m[3]))
            same = last and last.type == "steps" and last.items[-1].number is not None and not gap
            if same and not level and item.number == 1 and last.items[-1].level == 0:  # "1. 1. 1." is counted for the writer
                item.number = last.items[-1].number + 1
            if last and (last.type == "steps" and (level or item.number != 1) or last.type == "bullets" and level):
                last.items.append(item)
            else:
                item.level = 0
                out.append(Block(type="steps", items=[item]))
        elif m := BULLET.fullmatch(line):
            level = min(len(m[1].expandtabs(4)) // 2, 3)
            if last and (last.type == "bullets" or last.type == "steps" and level):
                last.items.append(Item(level=level, content=inline(m[2])))
            else:
                out.append(Block(type="bullets", items=[Item(content=inline(m[2]))]))
        elif last and last.type in ("bullets", "steps") and (line[:1].isspace() or not gap):
            last.items[-1].content += [Inline(text=" ")] + inline(line.strip())
        elif last and last.type == "paragraph" and not gap:
            last.content += [Inline(text="\n")] + inline(line.strip())
        else:
            out.append(Block(type="paragraph", content=inline(line.strip())))
        gap = False
    return out


def _place(s: dict) -> Place:
    first, last = (s["parent_page_start"], s["parent_page_end"]) if s["parent_text"] else (s["page_start"], s["page_end"])
    pages = "" if first is None else f"page {first}" if first == last else f"pages {first} to {last}"
    return Place(number=s["number"], document_id=s["document_id"], filename=s["filename"], page=s["page_start"],
                 where=", ".join(filter(None, (pages, s["section"]))), dated=s["dated"], quote=s["text"])


NOTICES = {"uncited": "This answer does not say where it comes from, so do not rely on it.",
           "needs_clarification": "More detail is needed before searching."}


def human(a: dict) -> HumanAnswer:
    """The reading form of a machine answer."""
    places = {s["number"]: _place(s) for s in a["sources"]}
    claims = {c["id"]: Statement(text=_sentence(c["text"]), source_numbers=c["source_numbers"]) for c in a["claims"]}
    notice = NOTICES.get(a["status"], "")
    if a["finish_reason"] == "refusal":
        notice = "The model declined to answer all or part of this question."
    steps = []
    if a["status"] == "not_found":
        steps = ["Try the words the document itself would use.", "Check that the right document has been added and is ready."]
        if places:
            steps.append("Look at the closest passages below.")
    out = HumanAnswer(
        status=a["status"], notice=notice, assumption=a["assumption"],
        understood_as=a["standalone_question"] if a["standalone_question"] != a["question"] else "",
        answer=blocks(a["answer"]), cautions=[i["message"] for i in a["issues"] if i["code"] != "uncited"],
        disagreements=[Disagreement(statements=[claims[c] for c in x["claim_ids"] if c in claims],
                                    places=[places[n] for n in x["source_numbers"] if n in places]) for x in a["conflicts"]],
        missing=a["missing"], next_steps=steps, try_asking=a["suggestions"], sources=[places[n] for n in sorted(a["citations"]) if n in places],
        also_read=[p for n, p in places.items() if n not in a["citations"]], about=_about(a))
    out.plain_text = as_text(out)
    return out


def _sentence(text: str) -> str:
    """A claim as plain words. A claim can be a table row."""
    if text.strip().startswith("|"):
        cells = (plain([Block(type="paragraph", content=c)]) for c in _cells(text))
        return "; ".join(filter(None, cells))
    return plain(blocks(text))


def _about(a: dict) -> str:
    if not a["model"] or a["finish_reason"] is None:
        return ""
    parts = [f"Answered by {a['model']}"]
    if a["cached"]:
        parts.append("saved from an earlier identical question")
    elif total := a["timings_ms"].get("total"):
        parts.append(f"{total / 1000:.1f} seconds")
    return ", ".join(parts)


def plain(found: list[Block], cites: bool = False) -> str:
    def words(content: list[Inline]) -> str:
        text = "".join((f"[{x.cite}]" if cites else "") if x.cite else x.text for x in content)
        return text if cites else re.sub(r" +([.,;:!?]|$)", r"\1", text)
    parts = []
    for b in found:
        if b.type in ("paragraph", "heading"):
            parts.append(words(b.content))
        elif b.type == "table":  # one line per cell, which a narrow chat window and a screen reader can follow
            names = [words(h) for h in b.header]
            parts.append("\n".join("- " + "; ".join(f"{n}: {words(c)}" if n else words(c) for n, c in zip(
                names + [""] * (len(r) - len(names)), r) if words(c)) for r in b.rows))
        else:
            parts.append("\n".join(f"{'  ' * it.level}{'-' if it.number is None else f'{it.number}.'} {words(it.content)}" for it in b.items))
    return "\n\n".join(parts)


def as_text(h: HumanAnswer) -> str:
    def place(p: Place) -> str:
        return ", ".join(filter(None, (PurePath(p.filename).name, p.where, f"dated {p.dated}" if p.dated else "")))
    parts = [h.notice, f"Question understood as: {h.understood_as}" if h.understood_as else "", h.assumption, plain(h.answer, True)]
    parts += [f"Check: {c}" for c in h.cautions]
    if h.disagreements:
        parts.append("The documents disagree:\n" + "\n".join(
            "- " + " / ".join([s.text + "".join(f" [{n}]" for n in s.source_numbers) for s in d.statements] or [place(p) for p in d.places]) for d in h.disagreements))
    for title, lines in (("Not in the documents:", h.missing), ("Next steps:", h.next_steps), ("You could ask:", h.try_asking),
                         ("Sources:", [f"[{p.number}] {place(p)}" for p in h.sources])):
        if lines:
            parts.append(title + "\n" + "\n".join(x if title == "Sources:" else f"- {x}" for x in lines))
    return "\n\n".join(filter(None, parts))
