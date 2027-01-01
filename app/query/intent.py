"""What kind of answer a question asks for, by rules. When unsure the answer is "fact", which searches with the defaults."""
from __future__ import annotations

import re

from app.query.names import KIND
from app.query.phrases import REQUEST_WORDS, loose_intent, normal
from app.query.words import QUOTED, clean, content, unquoted

GREETING = (r"hi+|hello+|hey+|hiya|greetings|good (?:morning|afternoon|evening|night|day)|namaste|नमस्ते|नमस्कार|hola|bonjour|"
            r"hallo|你好|(?:many )?thanks|thank (?:you|u)|thankyou|thx|ty|cheers|धन्यवाद|शुक्रिया|gracias|merci|danke|谢谢|"
            r"bye|goodbye|good bye|see (?:you|ya)(?: later| soon| tomorrow)?|take care|"
            r"have a (?:nice|good|great|lovely) (?:day|evening|weekend|one)|how are you(?: doing)?(?: today)?")
POLITE = (r"there|everyone|all|team|mate|so much|very much|a lot|a (?:million|ton)|again|ok|okay|great|perfect|awesome|cool|nice|"
          r"excellent|wonderful|and|you too|for now|that'?s (?:all|it)(?: for (?:today|now))?|for (?:that|this|everything|(?:all )?(?:your|the) help)|"
          r"that(?: i|')s (?:great|perfect|helpful|all|very helpful)|that helps|that was (?:very )?helpful|much appreciated")
SMALL_TALK = re.compile(rf"(?:(?:{POLITE}) )*(?:{GREETING})(?: (?:{GREETING}|{POLITE}))*", re.I)
ACKNOWLEDGED = re.compile(r"(?:(?:ok|okay|great|perfect|awesome|cool|nice|excellent|wonderful|yes|no|yeah|yep|nope|sure|got it|i see|"
                          r"alright|right|understood|hmm+|that helps|that(?: i|')s (?:great|perfect|helpful))(?: |$))+", re.I)
# The only other messages that are not searched. Anything else may be about the documents, however short it is.
EMPTY = re.compile(
    r"(?:(?:please|can you|could you) )?(?:tell me more(?: about (?:it|this|that|them|these|those))?|(?:say |show )?more|(?:give me |i need |i want )?(?:some )?more (?:details?|info(?:rmation)?)|"
    r"(?:more )?details|go on|continue|carry on|elaborate|explain(?: (?:it|this|that))?(?: (?:more|further|again))?|help(?: me)?|"
    r"why(?: not)?|how(?: so| come)?|when|where|who|what|which(?: one)?|really|(?:what|how) about (?:it|this|that|them|(?:the )?(?:other|others|rest|last|next)(?: ones?)?)|"
    r"what else|anything else|for example|such as|like what|(?:and |so )?then(?: what)?|(?:hmm+ )?(?:no )?not (?:that|this|it)(?: one)?(?: the (?:previous|other|last|first|second)(?: one)?)?|the (?:previous|other) one|(?:give me )?an example|what can you do)(?: please)?", re.I)

ASK = (r"(?:(?:so|ok|okay|and|now|hi|hello|hey|please|kindly|can you|could you|would you|will you|i want(?: you)? to|i need(?: you)? to|"
       r"i would like(?: you)? to|i'd like(?: you)? to|help me|let's),? )*")
GIVE = r"(?:(?:give|show|tell|write|provide|send|get|make)(?: me| us)? |i (?:want|need) |what(?:'s| is| are) )?"
PARTS = (r"(?:summary|overview|gist|synopsis|(?:key|main) (?:points|ideas|takeaways)|takeaways|highlights)")
SUMMARY = re.compile(
    rf"{ASK}(?:(?:summari[sz]e|sum up|tl;?dr)\b|{GIVE}(?:an? |the )?(?:(?:short|brief|quick|concise|one[ -]\w+|detailed|high[ -]level|executive) )*"
    rf"(?:{PARTS} (?:of|from|for|in|on|about)\b|summary(?: please)?\W*$)"
    rf"|what(?:'s| is| are) (?:it|this|that|these|they|§|(?:the|this|that|these|those|my|our)(?: whole| entire| attached| uploaded)? (?:{KIND}|policie)s?)"
    rf"(?: (?:all|mainly|mostly))? about\W*$)", re.I)
SUMMARY_WORDS = re.compile(rf"\b(?:summari[sz]e|sum up|tl;?dr|{PARTS}|short|brief|quick|concise|executive|high[ -]level|detailed)\b", re.I)
LENGTH = re.compile(r"\b(?:in|with|as|into|to|under)? ?(?:(?:a|an|one|two|three|four|five|six|ten|\d+|few|single|simple|plain|bullet|short|max(?:imum)?) )*"
                    r"(?:words?|sentences?|lines?|paragraphs?|bullets?|points?|pages?|terms|english|briefly|quickly|shortly)\b", re.I)
KINDS = re.compile(rf"\b(?:(?:whole|entire|full|attached|uploaded|first|second|last|contents?|text) |(?:{KIND}|policie)s?\b|contents?\b|text\b)", re.I)
FILE = re.compile(r"[\w\-]+\.(?:pdf|docx?|md|txt|csv|tsv|xlsx?|pptx?|html?|json|png|jpe?g|webp|tiff?|rtf|odt|xml|log)\b", re.I)

COMPARISON = re.compile(
    rf"^{ASK}(?i:compare)\b(?! price)(?=.)|\b(?:compared|comparing) (?:to|with|against)\b|\b(?:comparison|similarit(?:y|ies)) (?:of|between)\b"
    r"|\bdifferences?\b.* between\b|^what(?:'s| is| are) the differences?\W*$|\bhow (?:do|does|did) .+ (?:differ|compare)\b"
    r"|\bhow (?:is|are|was|were) .+ different (?:from|to|than)\b|\bdifferently (?:from|to|than)\b|\bchanged between\b|\b(?:differ|differs) from\b|\b(?:vs|versus)\b"
    r"|^(?:is|are|does|do|which)\b.* (?:better|worse|cheaper|faster|slower|larger|bigger|smaller|higher|lower|longer|shorter|stronger|stricter)"
    r" than (?!\W*\d)"
    r"|^which (?:one |plan |option |document |policy )?(?:is|has|offers|gives|costs)\b.*(?:,| between ).* (?:or|and) ", re.I)

UNIT = (r"(?:(?:business|working|calendar|annual|paid|sick|unpaid|casual|leave|vacation|more|total|consecutive) )*"
        r"(?:days?|hours?|minutes?|seconds?|weeks?|months?|years?|times|percent|points|dollars|euros|rupees|pounds|people|employees|"
        r"users|copies|tokens|kg|km|miles|gb|mb|tb|credits)")
LIST = re.compile(
    rf"^{ASK}(?:(?:list|enumerate) (?!price|pricing|of prices)\w|{GIVE}(?:an? |the )?(?:(?:complete|full|short|bulleted|numbered) )?list of (?!price)"
    rf"|name (?:all|every|each|the (?:\w+ )?\w+s\b|two|three|four|five|some)"
    rf"|(?:give|show|tell)(?: me| us)? (?:all|every|each)\b|{GIVE}all(?: of)? (?:the|our|my)\b|count (?:all|the|how many)\b"
    rf"|how many (?!{UNIT}\b)|(?:what|who|which) are all\b|what (?:types|kinds|sorts|categories) of\b"
    r"|what are the (?:(?:different|various|main|available|possible|supported) )+\w+"
    r"|which \w+s (?:are|have|need|require|must|can|were)\b"
    r"|which (?:of (?:the|my|our) )?(?:\w+ )?(?:documents|files|policies|contracts|reports|sections|clauses)\b)", re.I)

PERSON = r"(?:i|we|you|one|someone|people|staff|an? \w+|employees|customers|users|members|managers|contractors|visitors|students)"
HOW_TO = re.compile(
    rf"^{ASK}(?:how to\b|how (?:do|can|should|could|would|must|shall) {PERSON}\b(?! (?:know|tell|feel)\b)|(?:explain|show me|tell me|describe|know|learn) how (?:to|i|we|you)\b"
    r"|what(?:'s| is| are) the (?:\w+ )?(?:steps?|process|procedure|instructions?|way) (?:to|for|of)\b|(?:steps|instructions) (?:to|for)\b"
    r"|(?:walk|guide|talk) (?:me|us) through\b|what (?:do|should|must) (?:i|we) do (?:to|if|when)\b)", re.I)


def is_small_talk(question: str) -> bool:
    return bool(SMALL_TALK.fullmatch(_bare(question)))


def is_acknowledgement(question: str) -> bool:
    return bool(ACKNOWLEDGED.fullmatch(_bare(question)))


def intent_of(question: str) -> str:
    """question has § in place of file names, as names.mask() writes it."""
    text = normal(unquoted(clean(question)).strip())
    if is_small_talk(question):
        return "small_talk"
    compares = bool(COMPARISON.search(_without_names(text)))
    if SUMMARY.match(text) and not compares:
        return "summary"
    if compares:
        return "comparison"
    if LIST.match(text):
        return "list"
    if HOW_TO.match(text):
        return "how_to"
    if nothing_to_search(question):
        return "unclear"
    found = loose_intent(_without_names(text))
    if found == "summary?":
        found = "" if summary_topic(text) else "summary"
    return found or "fact"


def nothing_to_search(question: str) -> bool:
    bare = _bare(question)
    return not bare and "§" not in question or bare not in ("WHO", "IT", "US") and bool(EMPTY.fullmatch(bare)) or is_acknowledgement(question)


def no_subject(question: str) -> bool:
    """No word of its own says what it is about: 'how long is it?'. In a conversation it belongs to the last question."""
    return nothing_to_search(question) or not ("§" in question or QUOTED.search(question) or content(question))


def summary_topic(question: str) -> bool:
    """Whether a summary names something to search for, as in 'summarise our leave rules'. A file name does not count."""
    text = FILE.sub(" ", clean(question))
    text = re.sub(rf"^{ASK}", "", text, flags=re.I)
    for pattern in (SUMMARY_WORDS, LENGTH, KINDS, REQUEST_WORDS):
        text = pattern.sub(" ", text)
    return bool(content(text.replace("§", " ")))


def _bare(question: str) -> str:
    return " ".join(re.sub(r"[^\w\s\u0900-\u0963']|_", " ", question).split())


def _without_names(text: str) -> str:
    """A capitalised Compare or Versus after the first word is part of a name, as in Compare Plus."""
    return re.sub(r"(?<=\S )(?:Compare|Versus)\b(?= [A-Z])|\b(?:Compare|Versus)(?= (?:Plus|Pro)\b)", "§", text)
