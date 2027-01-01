"""Contracts between modules. Implementations can be swapped without touching callers."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Block:
    """One piece of a parsed document, in reading order."""
    text: str
    page: int | None = None
    section: str = ""
    kind: str = "text"  # text | table | code
    header: str = ""    # table header, repeated as context for every chunk of the table


@dataclass
class Parsed:
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Chunk:
    """text == document_text[start:end], always. context is extra text used only for search."""
    text: str
    start: int
    end: int
    index: int
    context: str = ""
    section: str = ""
    page_start: int | None = None
    page_end: int | None = None
    kind: str = "text"
    # Parent-child only: the wider slice of the document given to the model when this chunk matches.
    parent_start: int | None = None
    parent_end: int | None = None
    parent_page_start: int | None = None
    parent_page_end: int | None = None

    @property
    def search_text(self) -> str:
        return f"{self.context}\n{self.text}" if self.context else self.text


@dataclass
class Hit:
    chunk_id: int
    document_id: str
    filename: str
    text: str
    section: str
    page_start: int | None
    page_end: int | None
    start: int
    end: int
    context: str = ""
    content_hash: str = ""
    scores: dict[str, float] = field(default_factory=dict)
    parent_start: int | None = None
    parent_end: int | None = None
    dated: str = ""  # YYYY-MM-DD written in the document itself, never the upload time
    parent_text: str = ""  # empty unless the chunk has a parent
    parent_page_start: int | None = None
    parent_page_end: int | None = None


@dataclass(frozen=True)
class Turn:
    """One earlier question in a conversation. Kept to understand the next question, never as evidence for an answer."""
    question: str
    standalone: str = ""  # the question as it was searched
    answer: str = ""
    document_ids: tuple[str, ...] = ()  # documents the answer cited


@dataclass(frozen=True)
class Understood:
    """What the pipeline does with a question. There is still one search and one answer."""
    question: str    # as typed
    standalone: str  # complete without the conversation; this is searched and answered
    intent: str = "fact"  # fact | how_to | comparison | list | summary | small_talk | unclear
    rewritten_by: str = ""  # "", "rules" or the model's signature
    document_ids: tuple[str, ...] = ()  # documents the question names or that the conversation is about
    assumption: str = ""  # shown to the user when the question could be read another way
    topic_changed: bool = False  # the conversation was left out because the question starts something new


@dataclass
class Completion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    truncated: bool = False
    finish: str = "stop"  # stop | length | refusal | other


@dataclass
class Claim:
    """One sentence of an answer. answer[start:end] == text; offsets count Unicode code points."""
    id: str
    start: int
    end: int
    text: str
    source_numbers: list[int] = field(default_factory=list)
    check: str = "passed"  # passed | figures_missing | figures_nearby | no_source | not_needed


@dataclass
class Issue:
    """A problem found by code. Codes are stable; messages are for people."""
    code: str  # unknown_source | figure_missing | figure_nearby | no_source | uncited | truncated | unknown_ending
    #            search_degraded | not_saved
    message: str
    claim_ids: list[str] = field(default_factory=list)


class Embedder(Protocol):
    signature: str  # changes whenever vectors stop being comparable

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        """kind is 'document' or 'query'."""


class Reranker(Protocol):
    signature: str

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        """One relevance score per text, in input order."""


class LLM(Protocol):
    signature: str

    def complete(self, system: str, user: str) -> Completion: ...

    # Optional: stream(system, user, on_text) gives the text in pieces as it arrives, and returns the same Completion.


class ProviderError(Exception):
    """A model provider failed. The message is safe to show: it never contains the key."""
