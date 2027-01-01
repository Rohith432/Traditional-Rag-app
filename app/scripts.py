"""Scripts written without spaces between words: Chinese, Japanese, Thai, Lao, Khmer and Burmese."""
from __future__ import annotations

import re

LETTERS = ("\u3005-\u3007\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff"
           "\u0e01-\u0e4e\u0e81-\u0ece\u1000-\u103f\u1780-\u17d3")
UNSPACED = f"[{LETTERS}]"
# Vowel signs and tone marks belong to the letter before them.
MARKS = "\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\u0eb1\u0eb4-\u0ebc\u0ec8-\u0ece\u102b-\u103e\u17b4-\u17d3\u3099\u309a"
RUN = re.compile(f"{UNSPACED}+")
LETTER = re.compile(f".[{MARKS}]*")
WIDE = {0xFF01 + i: 0x21 + i for i in range(94)} | {0x3000: 0x20}  # full-width digits and Latin letters


def split_unspaced(text: str) -> str:
    """Write each run of such letters as overlapping pairs, so a keyword index can find words inside it. The last
    letter is added alone, so a one-letter search can find every letter by the start of a pair."""
    def pairs(m: re.Match) -> str:
        letters = LETTER.findall(m[0])
        return " " + " ".join([a + b for a, b in zip(letters, letters[1:])] + letters[-1:]) + " "
    text = text.translate(WIDE)
    if text.isascii():
        return text
    text = re.sub(rf"(?<={UNSPACED})[ \t]*\n[ \t]*(?={UNSPACED})", "", text)  # a line break is not a word break
    return RUN.sub(pairs, text)


def query_terms(words: list[str]) -> list[str]:
    """FTS5 terms for a search: pairs for these scripts, whole words otherwise."""
    out = []
    for word in words:
        for part in re.findall(f"{UNSPACED}+|[^{LETTERS}]+", word):
            letters = LETTER.findall(part) if RUN.match(part) else []
            if len(letters) > 1:
                out += [f'"{a}{b}"' for a, b in zip(letters, letters[1:])]
            else:
                out.append(f'"{part}"*' if letters else f'"{part}"')
    return list(dict.fromkeys(out))
