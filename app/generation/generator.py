"""Build the context, ask the model once, and check its citations in code."""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from app.chunking.chunkers import count_tokens
from app.generation.checks import CITATION, Evidence, Sentence, figures, sentences
from app.generation.draft import Draft
from app.generation.notes import split_notes
from app.generation.prompts import ABSTAIN, ask, system
from app.interfaces import LLM, Claim, Completion, Hit, Issue

NO_ANSWER = "I could not find this in your documents."
DECLINED = "The model declined to answer this question."
TOKEN = re.compile(rf"[*_`]*{ABSTAIN}[*_`]*\.?")


@dataclass
class Answer:
    status: str  # answered | partial | uncited | not_found
    text: str
    citations: list[int] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    completion: Completion | None = None
    prompt: str = ""
    claims: list[Claim] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # as reported by the model; empty does not prove that nothing is
    conflicts: list[dict] = field(default_factory=list)  # source_numbers and claim_ids, also reported by the model
    finish: str = ""  # stop | length | refusal | other, or empty when no model was asked

    @property
    def warnings(self) -> list[str]:
        return [i.message for i in self.issues]


def _pages(first: int | None, last: int | None) -> str:
    return "" if first is None else f"page {first}" if first == last else f"pages {first}-{last}"


def _place(h: Hit, pages: str) -> str:
    return ", ".join(filter(None, (h.filename, pages, h.section)))


def location(h: Hit) -> str:
    """Where the text comes from. With a parent, the pages of all of it, and the page that matched."""
    match, read = _pages(h.page_start, h.page_end), _pages(h.parent_page_start, h.parent_page_end)
    return _place(h, f"{read} (match on {match})" if h.parent_text and read and read != match else match)


def _group(h: Hit) -> tuple:
    """Hits with the same group show the model the same text."""
    return (h.document_id, h.parent_start, h.parent_end) if h.parent_text else (id(h),)


def select(hits: list[Hit], budget: int) -> list[Hit]:
    """Best-first until the token budget is full. A shared parent is paid for once, and a parent that does not
    fit gives way to the matched passage alone, so the top hit always fits by chunk size."""
    out, used, paid = [], 0, set()
    for h in hits:
        extra = count_tokens(h.context) + 30
        cost = extra + (0 if _group(h) in paid else count_tokens(h.parent_text or h.text))
        if h.parent_text and used + cost > budget and _group(h) not in paid:
            h = replace(h, parent_text="", parent_start=None, parent_end=None, parent_page_start=None, parent_page_end=None)
            cost = extra + count_tokens(h.text)
        if out and used + cost > budget:
            break
        out.append(h)
        used += cost
        paid.add(_group(h))
    return out


def build_prompt(question: str, hits: list[Hit], standalone: str = "", assumption: str = "") -> str:
    tag = f"source-{secrets.token_hex(4)}"  # unguessable, so a document cannot close its own tag
    groups: dict[tuple, list[tuple[int, Hit]]] = {}
    for n, h in enumerate(hits, 1):
        groups.setdefault(_group(h), []).append((n, h))
    parts = []
    for members in groups.values():
        h = members[0][1]
        text, pages = h.text, _pages(h.page_start, h.page_end)
        if h.parent_text:
            text, pages = h.parent_text, _pages(h.parent_page_start, h.parent_page_end)
        where = _attribute(_place(h, pages))
        if len(members) > 1:  # mark where each matched passage starts, so each keeps its own number
            for n, m in sorted(members, key=lambda p: -p[1].start):
                at, place = m.start - m.parent_start, _attribute(_place(m, _pages(m.page_start, m.page_end)))
                text = f'{text[:at]}<{tag}-passage number="{n}" from="{place}"/>{text[at:]}'
        numbers = ", ".join(str(n) for n, _ in members)
        header = h.context[len(h.section):].strip() if h.context.startswith(h.section) else h.context
        dated = f' dated="{_attribute(h.dated)}"' if h.dated else ""
        parts.append(f'<{tag} number="{numbers}" from="{where}"{dated}>\n{header + chr(10) if header else ""}{text}\n</{tag}>')
    if len(groups) < len(hits):
        parts.append("Where a source has several numbered passages, cite the number of the passage you used.")
    return "\n\n".join(parts) + "\n\n" + ask(question, standalone, assumption)


def _attribute(text: str) -> str:
    return re.sub(r"[<>\"\n]", " ", text)


def check(text: str, sources: list[Hit], question: str = "") -> tuple[str, list[int], list[str]]:
    text, cited, _, issues = review(text, sources, question)
    return text, cited, [i.message for i in issues if i.code != "uncited"]


def review(text: str, sources: list[Hit], question: str = "") -> tuple[str, list[int], list[Claim], list[Issue]]:
    """Drop citations to sources that were not given, flag sentences without one, and flag figures that the sources
    cited in the same sentence lack. A figure from the question is not checked."""
    cited, bad, removed = [], [], 0  # bad: places in the new text where a citation was removed

    def fix(m):
        nonlocal removed
        numbers = [int(n) for n in re.findall(r"\d+", m[1])]
        keep = [n for n in numbers if 1 <= n <= len(sources)]
        cited.extend(n for n in keep if n not in cited)
        if len(keep) < len(numbers):
            bad.append(m.start() - removed)
        new = "".join(f"[{n}]" for n in keep)
        removed += len(m[0]) - len(new)
        return new
    text = CITATION.sub(fix, text)
    found = sentences(text)
    claims = [Claim(f"c{n}", s.start, s.end, text[s.start:s.end], sorted(s.cited)) for n, s in enumerate(found, 1)]
    issues = []
    if bad:
        ids = [next((c.id for c in reversed(claims) if c.start <= at), None) for at in bad]
        issues.append(Issue("unknown_source", "The model cited a source that does not exist; that citation was removed",
                            [i for i in dict.fromkeys(ids) if i]))
    missing, nearby = _check_figures(found, claims, sources, cited, question) if cited else ({}, {})
    uncited = []
    for s, c in zip(found, claims):
        if c.id in missing:  # one warning per sentence is enough
            c.check = "figures_missing"
        elif s.needs_source:
            c.check = "no_source"
            uncited.append(c.id)
        elif c.id in nearby:
            c.check = "figures_nearby"
        elif s.frames or not s.cited:
            c.check = "not_needed"

    def shown(by_claim: dict[str, list[str]]) -> str:
        return ", ".join(list(dict.fromkeys(f for figures in by_claim.values() for f in figures))[:8])
    if missing:
        issues.append(Issue("figure_missing", f"Not found in the cited text, so check them: {shown(missing)}", list(missing)))
    if nearby:
        issues.append(Issue("figure_nearby", "Found only in the text around the cited passage, not in the passage itself: "
                            + shown(nearby), list(nearby)))
    if not cited:
        issues.append(Issue("uncited", "This answer has no valid citation, so do not rely on it", uncited))
    elif uncited:
        first = next(s.text for s, c in zip(found, claims) if c.id == uncited[0])
        more = f" (and {len(uncited) - 1} more)" if len(uncited) > 1 else ""
        issues.append(Issue("no_source", f'No source is given for: "{first[:120]}"{more}', uncited))
    return text, cited, claims, issues


def _check_figures(found: list[Sentence], claims: list[Claim], sources: list[Hit], cited: list[int],
                   question: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """By claim id: figures that are not in its sources, and figures that are only near them."""
    asked = Evidence(question)
    passages = {n: Evidence(f"{sources[n - 1].text}\n{sources[n - 1].section}\n{sources[n - 1].context}") for n in cited}
    around = {n: Evidence(sources[n - 1].parent_text) for n in cited}
    missing, nearby = {}, {}
    for s, c in zip(found, claims):
        ours = s.cited or set(cited)
        for f in figures(_without_references(s.text, [sources[n - 1] for n in ours])):
            if str(s.items) in f.readings or asked.has(f) or any(passages[n].has(f) for n in ours):
                continue  # "3 steps:" above a list of three is a count, not a claim
            (nearby if any(around[n].has(f) for n in ours) else missing).setdefault(c.id, []).append(f.shown)
    return missing, nearby


def _without_references(text: str, sources: list[Hit]) -> str:
    """Leave out numbers that name a source, a step, or a file or page that was really read."""
    for h in sources:
        text = text.replace(h.filename, " ")
    text = re.sub(r"\b(?:sources?|steps?) \d+(?:(?:, | and |, and )\d+)*", " ", text, flags=re.I)
    pages = {p for h in sources for a, b in ((h.page_start, h.page_end), (h.parent_page_start, h.parent_page_end))
             if a is not None for p in range(a, (b or a) + 1)}
    return re.sub(r"\b(?:pages?|pp?\.) ?(\d+)(?: ?(?:-|–|to|and) ?(\d+))?",
                  lambda m: " " if {int(g) for g in m.groups() if g} <= pages else m[0], text, flags=re.I)


def generate(llm: LLM, question: str, sources: list[Hit], *, intent: str = "fact", standalone: str = "",
             assumption: str = "", on_text: Callable[[str], None] | None = None) -> Answer:
    """on_text gets the draft as the model writes it. The answer returned is the checked one."""
    if not sources:
        return Answer("not_found", NO_ANSWER)
    prompt = build_prompt(question, sources, standalone, assumption)
    write = on_text and getattr(llm, "stream", None)  # a model without streaming still answers, all at once
    done = write(system(intent), prompt, Draft(on_text).add) if write else llm.complete(system(intent), prompt)
    finish = "length" if done.truncated else done.finish
    abstained = ABSTAIN in done.text
    text, missing, disputes = split_notes(TOKEN.sub("", done.text), sources)
    text, cited, claims, issues = review(text, sources, f"{question}\n{standalone}")
    if not (cited and claims):  # without a source, a refusal or "the documents do not say" holds nothing to use
        if finish == "refusal":
            return Answer("not_found", DECLINED, completion=done, prompt=prompt, finish=finish)
        if abstained or (missing if not claims else all(s.only_about_sources or s.closes for s in sentences(text))):
            return Answer("not_found", NO_ANSWER, completion=done, prompt=prompt, finish=finish)
    if done.truncated:
        issues.append(Issue("truncated", "The answer was cut off at the length limit", [c.id for c in claims[-1:]]))
    elif finish == "other":
        issues.append(Issue("unknown_ending", "The model stopped for an unknown reason, so the answer may be incomplete",
                            [c.id for c in claims[-1:]]))
    conflicts = [{"source_numbers": numbers, "claim_ids": _sides(numbers, claims)} for numbers in disputes]
    status = "uncited" if not cited else "partial" if missing or abstained else "answered"
    return Answer(status, text, cited, issues, done, prompt, claims, missing, conflicts, finish)


def _sides(numbers: list[int], claims: list[Claim]) -> list[str]:
    """The sentence that states each side of a conflict. Empty unless every source has exactly one."""
    each = [[c.id for c in claims if n in c.source_numbers and c.check != "not_needed"] for n in numbers]
    return list(dict.fromkeys(ids[0] for ids in each)) if all(len(ids) == 1 for ids in each) else []
