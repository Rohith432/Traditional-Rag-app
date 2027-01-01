"""The answer while it is being written. It is shown before its sources are checked, so it only leaves out what is never
part of an answer: the lines for the program, and the word that means nothing was found."""
from __future__ import annotations

from collections.abc import Callable

from app.generation.notes import NOTE
from app.generation.prompts import ABSTAIN

SIGNALS = (ABSTAIN, "MISSING:", "CONFLICT:")


class Draft:
    def __init__(self, show: Callable[[str], None]):
        self.show, self.line, self.shown, self.done, self.gap = show, "", 0, False, ""

    def add(self, text: str):
        for part in text.splitlines(keepends=True):
            if self.done:
                return
            self.line += part
            self._show()
            if part.endswith("\n"):
                self.line, self.shown = "", 0

    def _show(self):
        """The new part of the line, unless the line is, or may become, one of the signals."""
        bare = self.line.strip().lstrip("-*•_` ").replace(" ", "")
        if NOTE.fullmatch(self.line.strip()):  # only notes follow a note
            self.done = True
            return
        if (at := self.line.find(ABSTAIN)) >= 0:
            if before := self.line[self.shown:at].strip(" *_`"):
                self.show(self.gap + before)
                self.gap = ""
            self.shown = len(self.line)
            return
        if not self.shown and (not bare and not self.line.endswith("\n") or any(x.startswith(bare.rstrip("*_`")) for x in SIGNALS if bare)):
            return
        new = self.line[self.shown:]
        tail = next((n for n in range(min(len(ABSTAIN), len(new)), 0, -1) if ABSTAIN.startswith(new[-n:])), 0)
        new = new[:len(new) - tail] if tail else new
        self.shown += len(new)
        if not new.strip():  # keep blank lines until there is text after them
            self.gap += new
        elif new:
            self.show(self.gap + new)
            self.gap = ""
