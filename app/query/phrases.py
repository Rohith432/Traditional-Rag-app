"""Looser wordings of an intent, tried only when the exact rules of intent.py found none.

A wrong match changes the form of the answer and how many passages are read, never what is searched."""
from __future__ import annotations

import re
from difflib import get_close_matches

from app.query.names import KIND

SHORT = {"plz": "please", "pls": "please", "whats": "what's", "hows": "how's", "b/w": "between", "bw": "between", "diff": "difference",
         "summarize": "summarise", "docs": "documents", "doc": "document", "u": "you", "r": "are", "wat": "what", "waht": "what", "hw": "how", "abt": "about"}
KEYWORDS = ("difference", "differences", "compare", "comparison", "summary", "summarise", "between", "procedure", "process",
            "overview", "document", "different", "similar", "better", "cheaper", "overall", "charges", "documents")

LONGEST = 300
NUMBER = r"(?:\W*\d|(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|half|once|twice)\b)"
LIMIT = r"(?:i|we|you|he|she|they|it|what|that|this|usual|normal|allowed|permitted|required|needed|expected|before|ever|(?:last|this|next|previous) \w+|(?:the|my|our) (?:limit|maximum|minimum|allowed|permitted|usual|agreed|approved|deadline|due|required))\b"
MORE = r"(?:more|less|fewer|better|worse|(?!(?:number|other|rather|under|over|after|ever|never|whether|either|order|paper|user|manager|offer|member|later|earlier)\b)[a-z]{3,}er)"
COMPARISON = re.compile(
    r"\bdifferences?\b.*\b(?:between|from|vs)\b|^\W*differences?\b|\b\w+ and .+ differences?\W*$|\bwhat makes .+ different\b"
    r"|\b(?:sets?|tells?) .+ apart\b|\b(?:stack|stacks|measure|measures) up\b|\bside by side\b|\bhead to head\b"
    r"|\b(?:distinguish(?:es)?|distinction|contrast)\b"
    rf"|^(?!(?:is|was|are|were|will) (?:it|this|that|they)\b).*\b{MORE}\b(?: \w+){{0,3}} than (?!{NUMBER}|{LIMIT})"
    rf"|\bwhich\b.*\b(?:{MORE}|most|least|best)\b.*\bor\b|\bor\b.*\b(?:which|what|who)\b.*\b(?:{MORE}|best|most|least|should|suits?|pays?|costs?)\b"
    rf"|^(?:is|are|does|do|would|should|will)\b.+\bor\b.+\b(?:{MORE})\b|\bwhich (?:is|one is|of the two|of these two)\b.*\bor\b|\bwhich of the two\b"
    rf"|^(?:is|are|was|were)\b.+\b(?:the same|as \w+) as\b(?! {NUMBER})(?! (?:last|this|next|before|previous)\b)"
    r"|\b(?:alike|in common|relative to|as against|as opposed to|similar(?:ly)? to|similarit\w+)\b|\b(?:compares?|contrasted|different|differently) (?:to|with|against|from|than)\b"
    rf"|\b(?:gap|changed?|changes) (?:between|from)\b.+\b(?:and|to)\b|\bbetween\b.+\band\b.+\b(?:which|who|{MORE})\b|\b(?:which|who)\b.+\b(?:{MORE}|most|best)\b.+\bbetween\b"
    r"|\bhow (?:do|does|did|is|are) .+\b(?:and|with|to|from) .+ (?:differ|vary|match up|contrast)\b"
    r"|\bhow (?:are|were) (?:they|these|those|the two|both) different\b|\b(?:conflicts?|clash(?:es)?|contradicts?|disagrees?) with\b|\bnot the same\b"
    r"|\bof the (?:two|three|four|five)\b.*\b(?:which|who)\b.*\b(?:\w+est|most|least|more|less)\b|\b(?:which|who)\b.*\b(?:\w+est|most|least)\b.*\bof the (?:two|three|four|five)\b"
    r"|\b(?:gone|went|go) (?:up|down) (?:since|from|compared)\b|\b(?:changed?|changes|new|increased|decreased|risen|fallen) (?:since|from) (?:the |our )?(?:last|previous|old|earlier)\b"
    r"|\b(?:choose|choosing|decide|pick|go for|opt for|prefer) .+ (?:or|over) ", re.I)

PERSON = r"(?:i|we|you|u|one|someone|somebody|people|staff|an? \w+|(?:a |the )?new \w+|employees?|customers?|users?|members?|managers?|students?|parents?|tenants?)"
HOW_TO = re.compile(
    rf"\bhow (?:to|(?:do|can|should|could|must|shall|would|does|might) {PERSON}|{PERSON} (?:can|should|could|must|would))\b(?! (?:know|tell|feel)\b)"
    r"|\bhow (?:can|should|must|could) .+ be \w+(?:ed|one|ade|ent|en)\b"
    r"|\bhow (?:one|you|i|we) (?!doing|feel)[a-z]+\b"
    r"|\b(?:steps?|procedure|process|instructions?|guide|method|walkthrough|(?:right|correct|best|proper|easiest|quickest|only|a|any) way|way) "
    r"(?:to|for|in|of|that|involved|i (?:need|have))\b(?!.*\bsay\b)|\bwhat steps\b|\bstep[ -]by[ -]step\b|\b(?:procedure|process|steps)\W*$"
    r"|\bwhat (?:do|should|must|can|shall|would) (?:i|we|you) do\b|\bwhere do (?:i|we) (?:start|begin)\b|\bhow (?:do|should) (?:i|we) go about\b"
    r"|\bhow'?s? (?:does one|to)\b|\b(?:walk|guide|talk|take) (?:me|us) through\b|\bteach me\b|\bwhat do (?:i|we) have to do\b|\bhow (?:is|are) (?:it|this|that|they) (?:done|made)\b|\bhelp (?:me|us) (?!understand|find|decide|choose|with the)(?:to )?[a-z]+\b(?= (?:in |out |up )?(?:a|an|the|my|our|this)\b)|\bshow me how\b|\bwhat(?:'s| is| do i do) next\b", re.I)
NOT_STEPS = re.compile(rf"^(?:who|when|where|why|how (?:long|much|many|often|soon|far)|is|are|does|did|has|have|was|were)\b(?!.*\bhow (?:to|do|can|should) {PERSON}|.*\bdo (?:i|we) (?:start|begin)\b)", re.I)

SINGULAR = (r"(?:\w*(?:ss|us|is)|does|has|was|hours|timings?|times|days|weeks|months|years|minutes|charges|fees|rates|costs|terms|"
            r"dimensions|chances|odds|percentages|means|happens|this|lens|news|savings|basics)")
MANY = rf"(?:(?!of\b|for\b)[\w/-]+ ){{0,3}}?(?!{SINGULAR}\b)[\w/-]+(?:s|people|children|staff|criteria|equipment|paperwork|documentation|stuff|things)"
LIST = re.compile(
    rf"^(?:so |and |ok |please )*(?:what|which)(?: all)? (?:of the |of our |of my )?{MANY} (?:do|does|did|are|were|come|comes|can|could|should|must|may|will|would|"
    r"need|needs|have|count|qualify|get|require|apply|fall|make|go|shall|cover|offer|accept|allow|support|contain|mention)\b"
    r"|\b(?:identify|outline|highlight|spot) (?:the |all |any )?(?:[\w-]+ )?[\w-]+s\b|\b(?:full|complete|entire|whole) list\b|\bunder what (?:circumstances|conditions)\b"
    r"|\bhow many of (?:the|our|my|these|those)\b|\bin total,? how many\b|^(?:any|some) [\w-]+s\b|\band their (?:\w+ )?\w+s\b"
    rf"|^(?!(?:who|what|when|where|why|how|which|is|are|was|were|do|does|did|can|thanks|as|now)\b){MANY} (?:to|for|that|which|who|under|in|from) "
    r"(?!.*(?<!that )(?<!which )(?<!who )\b(?:is|are|was|were|can|do|does)\b)(?=\w)"
    rf"|^(?:so |and |ok |please )*what(?:'re| are| were) (?:(?:all|some|all of) )?(?:the |my |our |your )?{MANY}(?: (?:of|for|in|under|to|on|from|that|which|when|if|an?|i|we|you|with|at|by|covered|listed|needed|required|allowed|available|included|offered|given)\b|\W*$)"
    r"|\bwhat all\b|\bwho all\b|\bwhere all\b|\bwhich all\b|^who are (?:the|our|my)\b|\bwho else\b"
    r"|\b(?:pull (?:out|up|together)|find|get|give|show|tell|send|fetch|collect|gather|extract|note down|write down|want|need|see|know|mention|name)\b[^?]*?\b(?:(?:all|every|each)\b(?!-| (?:\w+ )?(?:year|month|week|day|time|parties)\b)|a list\b)"
    r"|\b(?:give|show|tell|want|need|know|list)\b[^?]*?\b(?:everything|everyone)\b"
    rf"|^{MANY} (?:i |we |you |that |which |are )*(?:needed?|required?|available|covered|allowed|included|offered|excluded|listed|mentioned|accepted)\b"
    rf"|\b(?:give|tell|show|send|need|want) (?:me |us |to know )?(?:the |our |my )?{MANY}(?: (?:needed|required|for|of|in|that|which|under|from|available|who|an?|i|we|you)\b|\W*$)"
    r"|\beverything (?:i|we|that|you|in|on|covered|included|needed|about)\b|\ball of them\b|\bone by one\b|\bas (?:a list|bullets?|bullet points)\b"
    r"|^(?:please )?(?:list|enumerate|name)\b(?! price| of\b)|(?<!the )(?<!our )\b(?:lists?|names|inventory|catalogue|checklist) of\b(?! price)|\bchecklist\b"
    r"|^what(?:'s| is) (?:all )?(?:included|covered|excluded|not covered|not included|inside)\b|^(?:what|which)(?: \w+)? else\b"
    r"|\b(?:what|which) (?:sorts?|kinds?|types?|categories) of\b|\bhow many (?:different|separate|types|kinds)\b|\bany other\b.*\bbesides\b"
    r"|^all (?:the |of the |our )?\w+|^(?:every|each) \w+", re.I)

PAPER = rf"(?:{KIND}|policie|circular|notice|letter|paper|booklet|brochure|leaflet|minute|memo|email|attachment|upload|thing|text|article|chapter|pdf)s?"
THIS = rf"(?:this|that|it|these|§|(?:the|my|our|this|that|attached)(?: \w+){{0,3}} {PAPER})"
ASKED = r"(?:give|gimme|need|want|get|write|provide|share|have|make|send|prepare|like|show|tell)"
SUMMARY = re.compile(
    rf"\b(?:summari[sz]e|boil .*down|condense|recap|sum (?:it|this|that|them) up|sum up|brief me)\b|\btl;?dr\b|\bshorten {THIS}(?=\W*$|[,.])"
    rf"|\b{ASKED}\b(?:(?! the ).)*?\b(?:summary|overview|gist|synopsis|recap|rundown|main points|key points|takeaways|highlights|abstract|outline|big picture)\b"
    rf"|^(?:an? )?(?:(?:quick|short|brief|one[ -]\w+|high[ -]level|\w+[ -]line|executive) )*(?:summary|overview|gist|synopsis|recap|outline)(?: (?:of|for)\b|\W*$)"
    rf"|\b(?:short|brief|quick|condensed) version of\b|^(?:just |only )?(?:the )?(?:highlights|key points|main points|gist|overview|essentials) (?:of|from|in)\b|\b(?:overall|big|whole|general) picture\b"
    rf"|\b(?:main|key|overall|central|basic|core|general|important) (?:message|idea|point|thrust|theme|argument|takeaway|thing|bit|part|stuff)s? (?:(?:of|in|from) {THIS}(?=\W*$|[,.;:])|here\b)"
    rf"|\b(?:tell me|what(?:'s| is)|talk) (?:about|in|inside) {THIS}\W*$|\b(?:cliff|crib) ?notes\b|\bbottom line\b|\bbird'?s[ -]eye\b"
    rf"|\bwhat(?:'s| is| does| are) {THIS}(?: \w+)? (?:about|saying|say|cover|covering|trying to say|on about|deal with|all about|basically about)(?: overall| in short| exactly| in general| basically)?\W*$"
    rf"|\b(?:explain|describe|skim|read|go through) (?:me )?(?:the )?(?:whole|entire|full)? ?{THIS}\b(?=\W*$|,| (?:and|for me|in|to me|please|briefly|quickly)\b)"
    rf"|\bwhat should i (?:know|take away) (?:from|about) {THIS}\W*$", re.I)
LENGTH_ONLY = re.compile(r"\b(?:in a nutshell|in brief|in short|in (?:\w+ ){0,2}(?:words|lines?|sentences?|bullets|bullet points|paragraph))\b", re.I)
NOT_SUMMARY = re.compile(r"^(?:(?:so|and|ok|but),? )*(?:who|whose|when|where|why|how|which|is|are|was|were|do|does|did|has|have|had|may|must|should|will|would (?!you)|"
                         r"(?:can|could) (?!you|i (?:get|have|see))|what(?:'s| is) (?:a |an )?(?:tl;?dr|recap|overview|summary|gist)\W*$)", re.I)
REQUEST_WORDS = re.compile(r"\b(?:boil|down|condense|recap|brief|nutshell|rundown|outline|big picture|short version|main|key|overall|message|ideas?|points?|"
                           r"theme|purpose|saying|whole|entire|read|time|havent|haven't|got|time|few|plain|quickly|basically|skim|quick)\b", re.I)


def normal(question: str) -> str:
    """Chat spellings, and near misses of the words the rules look for. Used to choose the intent, never to search."""
    out = []
    for word in question.split():
        bare = word.strip(".,;:?!()").lower()
        fixed = SHORT.get(bare)
        if not fixed and len(bare) >= 6 and bare.isalpha() and bare not in KEYWORDS and not any(
                bare.startswith(k) for k in KEYWORDS) and (close := get_close_matches(bare, KEYWORDS, 1, 0.86)):
            fixed = close[0]
        out.append(word.lower().replace(bare, fixed) if fixed else word)
    return " ".join(out)


def loose_intent(text: str) -> str:
    """text as intent_of() has it: quoted parts hidden and apostrophes straight. A long text ends with what is asked, and
    a limit keeps these patterns fast."""
    text = text[-LONGEST:]
    clauses = [c.strip() for c in re.split(r"[,.;:!?]\s+| - ", text) if c.strip()]
    if not any(map(NOT_SUMMARY.match, clauses)):
        if SUMMARY.search(text):
            return "summary"
        if LENGTH_ONLY.search(text) and re.search(THIS, text, re.I):
            return "summary?"  # unless it names a topic, which only the caller can tell
    if COMPARISON.search(text):
        return "comparison"
    if any(HOW_TO.search(c) and not NOT_STEPS.match(c) for c in clauses):
        return "how_to"
    return "list" if any(LIST.search(c) for c in clauses) else ""
