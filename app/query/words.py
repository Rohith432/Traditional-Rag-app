"""Words of a question, for the rules. Other languages than English have no function words here, so they count as content."""
from __future__ import annotations

import re
import unicodedata

from app.scripts import UNSPACED

MARKS = "\u0300-\u036f\u064b-\u065f\u0900-\u0963\u0966-\u0dff\u0e00-\u0eff\u1000-\u1049\u1050-\u109f\u1780-\u17d3"
TOKEN = re.compile(rf"{UNSPACED}[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]*|(?:(?!{UNSPACED})[\w{MARKS}'])+")
QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”|«([^»]+)»|(?<!\w)\'([^\']+)\'(?!\w)')
FUNCTION = set("""a about again all also am an and any are as at be been being both but by can could did do does doing done
each either for from give had has have how i if in into is it its just let like many may me might more much must my no not of on or
our out please shall she should so some such tell than that the their theirs them then there these they this those to too
up us was we were what when where which while who whom whose why will with would yes you your he him her his hers one ones
same other else former latter above previous earlier here ok okay really well wo ca""".split())
# Words of a request that name nothing to search for.
VAGUE = set("continue describe detail details elaborate example examples explain expand further go help happen "
            "happens info information keep know long mean means next often say show something stuff thing things "
            "want need simply simple briefly short".split())
TWO_SIDED = set("may will can must might need want".split())
REFERENCE = set("it its they them their theirs this that these those he him his she her hers one ones former latter "
                "both same other others there then above previous earlier second first third last".split())


def clean(text: str) -> str:
    """One way to write apostrophes, accents and spaces, so that rules and names compare equal."""
    return " ".join(unicodedata.normalize("NFC", text).replace("’", "'").split())


def tokens(text: str) -> list[str]:
    return [w for t in TOKEN.findall(clean(text)) if (w := t.strip("'_"))]


def _shouted(text: str) -> bool:
    return text.upper() == text


def acronym(word: str, text: str) -> bool:
    """IT and US in a normally written question are names, not pronouns."""
    return len(word) > 1 and word.isupper() and (not _shouted(text) or text.strip(" ?!.") in ("IT", "US", "WHO"))


def plain(word: str) -> bool:
    """A word that carries no topic: does, doesn't, what's, more."""
    head = word.lower().split("'")[0]
    return bool({word.lower(), head, head.removesuffix("n")} & (FUNCTION | VAGUE))


def _name(word: str, before: str, text: str) -> bool:
    """A month or person in 'in May' or 'who is Will', and a thing in 'what is a will'."""
    return word.lower() in TWO_SIDED and (word.istitle() and bool(before) and not text.istitle() and not _shouted(text)
                                          or before.lower() in ("a", "the", "my", "our"))


def content(text: str) -> list[str]:
    words = tokens(text)
    return [w for before, w in zip([""] + words, words) if acronym(w, text) or not plain(w) or _name(w, before, text)]


def unquoted(text: str) -> str:
    return QUOTED.sub(" § ", text)
