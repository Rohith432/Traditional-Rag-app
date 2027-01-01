"""The date a document gives for itself. A missing date is better than a wrong one: it decides which version is later."""
from __future__ import annotations

import re
from datetime import date

HEAD = 1500  # characters; further down, dates are mostly about something else
MONTHS = {name: n for n, names in enumerate((
    "january jan enero", "february feb febrero", "march mar marzo", "april apr abril", "may mayo", "june jun junio",
    "july jul julio", "august aug agosto", "september sep sept septiembre", "october oct octubre",
    "november nov noviembre", "december dec diciembre"), 1) for name in names.split()}
MONTH = rf"({'|'.join(sorted(MONTHS, key=len, reverse=True))})\.?"
DATE = re.compile(
    rf"(?:(\d{{4}})-(\d\d)-(\d\d)|(\d\d?)(?:st|nd|rd|th|\.)? (?:of |de )?{MONTH},? (?:de |del )?(\d{{4}})"
    rf"|{MONTH} (\d\d?)(?:st|nd|rd|th)?,? (\d{{4}})|(\d\d?)([/.-])(\d\d?)\11(\d{{4}}))(?!\d)", re.I)
IN_NAME = re.compile(r"(?<!\d)(\d{4})([-_.])(\d\d)\2(\d\d)(?!\d)")

# The strongest kind that is present decides: a small correction can be newer than the version that replaced the rule.
KINDS = [re.compile(rf"\b(?:{cue})[ \t:|(]*", re.I) for cue in (
    r"(?:effective|in force|in effect|valid)(?: date)?(?: as)?(?: (?:from|of|on|since))?"
    r"|(?:válid[oa]|vigente|en vigor) (?:desde|a partir)(?: del?| el)?",
    r"(?:last )?(?:updated|revised|modified|edited)(?: on)?|(?:revision|update) date|last (?:update|revision)"
    r"|(?:última actualización|actualizad[oa])(?: el)?",
    r"(?:dated|issued|published|approved|signed)(?: on)?|(?:version|edition)(?: v?[\d.]+)?(?:,| of| dated)?|meeting of|date(?= ?:)")]
DOCUMENT = (r"(?:policy|document|schedule|version|edition|handbook|guide|manual|agreement|contract|procedure|rules|terms|"
            r"notice|report|plan|standard|revision|minutes|instructions|regulations|catalogue|pol[ií]tica|gu[ií]a|normas|"
            r"reglamento)")
NUMBERED = r"(?:[\s,]+(?:version|edition|v?\d[\d.]*))*"
ITSELF = re.compile(rf"(?:(?:this|these) (?:(?!(?:the|an?|our|your|their|to|of|on|under)\b)[\w-]+ ){{0,3}})?{DOCUMENT}{NUMBERED}"
                    r"(?:,? (?:is|are|was|were|has been|comes|came))?[\s,:(–-]*", re.I)
TITLE = re.compile(rf"(?P<before>.*)\b{DOCUMENT}{NUMBERED}(?: (?:for|to|in)\b[^,.;]*(?=[,.(:–-]))?[\s,.:(–-]*", re.I)
OTHER = re.compile(r"\b(?:replac\w*|supersed\w*|previous\w*|former\w*|old|older|earlier|"
                   r"amend\w*|addend\w*|reemplaza|sustituye)\b", re.I)
ANOTHER = re.compile(r"\b(?:to|on|of|about|under|re|regarding|against|with|per|from|see|a|al|del?|sobre)\b", re.I)
# What may follow the date. Anything else, as in "Effective 1 July 2017, GST replaced VAT", is about something else.
REST = re.compile(r"(?:T?\s?\d\d:\d\d\S*)?(?: (?:(?:until|to|through|by|after|and (?:replaces|supersedes)|hasta|por)"
                  r"(?: [^\s,]+){0,6}|(?:for|para)(?: [^\s,]+){1,3}))?"
                  r"(?:,? version [\d.]+|, [A-Z]\w+(?: [A-Z]\w+)?)?\s*(?:$|[.;)|\n]| [-–—] )")
NAME_OF_OTHER = re.compile(r"(?<![a-z])(?:due|until|till|deadline|expir\w*|response|reply|addendum|amendment|to)(?![a-z])", re.I)


def document_date(text: str, filename: str) -> str:
    """YYYY-MM-DD, or "" when the document gives no clear date for itself."""
    head = re.sub(r"(?<!\n)\n(?=[a-záéíóúñ])", " ", text[:HEAD + 200].lstrip())  # a sentence that goes on in the next line
    title = head.find("\n") if "\n" in head else len(head)
    for cue in KINDS:
        found = set()
        for m in cue.finditer(head, 0, HEAD):
            if (d := DATE.match(head, m.end())) and REST.match(head, d.end()) and _about_itself(head, m, title):
                found.add(_read(d))
        if found:
            return found.pop() if len(found) == 1 else ""
    names = {_iso(m[1], m[3], m[4]) for m in IN_NAME.finditer(filename)}
    return names.pop() if len(names) == 1 and not NAME_OF_OTHER.search(filename) else ""


def _about_itself(head: str, cue: re.Match, title: int) -> bool:
    """In the title, at the start of a sentence, or after words such as "This policy is"."""
    at = cue.start()
    if at < title or at == title + 1 and cue[0].lower().startswith("dated"):  # the title can run over two lines
        before = head[:at].strip(" \t\n#*_>(-")
        named = TITLE.fullmatch(before)
        return not before or len(before) < 150 and bool(named) and not (
            OTHER.search(before) or ANOTHER.search(named["before"]))
    before = re.split(r"\n|[.!?;|]\s", head[:at])[-1].strip(" \t#*_>(-")
    return not before or not OTHER.search(before) and bool(ITSELF.fullmatch(before))


def _read(m: re.Match) -> str:
    if m[1]:
        return _iso(m[1], m[2], m[3])
    if m[5]:
        return _iso(m[6], MONTHS[m[5].lower()], m[4])
    if m[7]:
        return _iso(m[9], MONTHS[m[7].lower()], m[8])
    first, second = int(m[10]), int(m[12])
    if first <= 12 and second <= 12 and first != second:
        return ""  # 4/3/2026 is April or March
    return _iso(m[13], min(first, second), max(first, second))


def _iso(year, month, day) -> str:
    try:
        d = date(int(year), int(month), int(day))
    except ValueError:
        return ""
    return d.isoformat() if 1900 <= d.year <= 2100 else ""
