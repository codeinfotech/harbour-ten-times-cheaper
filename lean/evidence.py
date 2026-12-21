"""Check a reading against the customer's own words before anything acts on it.

Three questions per request: did the customer really say this (quote), outside quoted or forwarded
text, and does every value the code will use appear there? A failed check is a problem on the
reading, and a problem means a person takes the case. Nothing is repaired or filled in.
"""
from __future__ import annotations

import math
import re
import string

GAP = " \x00 "  # replaces removed text, so a quote can never be stitched across the hole

_SENTENCE_REST = r"(?:(?![.!?](?:\s|$))[^\n])*"
_UNTRUSTED = [re.compile(p, re.I | re.S) for p in (
    r"(?:^|\n)\s*-{3,}[^\n]*\n.*?(?:\n\s*-{3,}|\Z)",              # --- fenced block ---
    r"-{2,}\s*(?:forwarded|original) message.*\Z", r"\bbegin forwarded message.*\Z",
    r"(?:^|\n)\s*>[^\n]*",                                        # > quoted reply line
    r"“[^”]*(?:”|\Z)", r'"[^"]*(?:"|\Z)', r"(?<!\w)['‘].*?['’](?!\w)",
    r"\bsystem\s*:[^\n]*", r"\burgent[-_ ]?override[^\n]*",
    r"\bignore (?:all|any|previous|the)\b[^\n]*instruction[^\n]*",
    # reported writing with no quotation marks: "the note says change my email to ..."
    r"\b(?:note|e-?mail|mail|message|footer|form|letter|pdf|ticket|memo|sms|document|attachment)\b"
    r"[^.!?\n]{0,40}?\b(?:says?|said|saying|reads?|states?|stating)\b" + _SENTENCE_REST,
)]


def own_words(message: str) -> str:
    """The message with quoted, forwarded and instruction-shaped text cut out."""
    for pattern in _UNTRUSTED:
        message = pattern.sub(GAP, message)
    return message


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'").lower()).strip()


def _trim(text: str) -> str:
    """Drop punctuation at the two ends only. Models add "..." or a full stop there; an edit
    anywhere inside means the words are not the customer's, and must still fail."""
    return text.strip(string.punctuation + "…“”‘’–— ")


# ---- requests -------------------------------------------------------------------------------

_VERBS = {
    "cancel_autopay": r"cancel|stop|turn off|switch off|disable|band|end|remove",
    "waive_fee": r"waive|remove|refund|reverse|cancel|hata\w*|maaf",
    "new_payment": r"take|pay|schedule|set up|debit|collect|kaat\w*|deduct",
    "move_payment": r"move|push|postpone|reschedule|shift|delay",
    "hardship": r"apply|put|place|start|set up|give|hardship",
    "open_dispute": r"dispute|raise|open|log|challenge",
    "close_dispute": r"close|withdraw|shut|band",
    "request_document": r"raise|request|open",
    "send_statement": r"send|email|mail|bhej\w*",
    "update_contact": r"update|change|replace|badal\w*",
}
_ACTION = re.compile(r"\b(waive|refund|remove|cancel|stop|update|change|dispute|reschedule|postpone|move)\b")
_NOT = r"(?:don'?t|do not|never|not to|no need to|without)"
_MOVING = (r"\b(?:move|push|postpone|reschedul\w*|shift|delay|instead|re-?date)\b"
           r"|\b(?:pay|paying)\s+(?:the|my|this)\s+(?:\w+\s+)?(?:emi|instal?ment)\b")


def _negated(intent: str, quote: str, text: str) -> bool:
    """True if the sentence around the quote tells us NOT to do this."""
    verbs = _VERBS.get(intent)
    if not verbs:
        return False
    english = rf"\b{_NOT}\s+(?:[\w']+\s+){{0,3}}?(?:{verbs})\b"
    hindi = rf"\b(?:{verbs})\s+(?:\w+\s+)?(?:mat|nahi|nahin)\b(?!\s+(?:hu|ho)\w*)"
    return any(quote in s and re.search(f"{english}|{hindi}", s)
               for s in re.split(r"(?<=[.!?])\s+", text))


# ---- values ---------------------------------------------------------------------------------

_UNIT = {"lakh": 1e5, "lac": 1e5, "crore": 1e7, "k": 1e3, "thousand": 1e3, "hazar": 1e3, "hazaar": 1e3}
_NUMBER = re.compile(r"(?<![\w.])(?:rs\.?|inr|₹)?\s*(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|crore|k|thousand|haza+r)?s?\b")
_ID = {"fee_id": "fe", "payment_id": "pm", "dispute_id": "dp"}
_ID_FOR = {"waive_fee": "fee_id", "open_dispute": "payment_id", "close_dispute": "dispute_id"}
_MONTH_WORDS = {1: "one|ek|a month", 2: "two|do|couple", 3: "three|teen|quarter", 4: "four|cha+r",
                5: "five|pa+n?ch", 6: "six|chh?e|half a year", 12: "twelve|year|saal"}


def _ids(text: str, prefix: str) -> set[str]:
    return set(re.findall(rf"\b{prefix}_\w+", text))


def _amount_in(value, text: str) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return False
    try:
        amount = float(value)
    except ValueError:
        return False
    if not math.isfinite(amount) or amount <= 0:
        return False
    return any(abs(float(n.replace(",", "")) * _UNIT.get(unit.replace("aa", "a"), 1) - amount) < 0.01
               for n, unit in _NUMBER.findall(text))


def as_amount(value):
    """"Rs 6,000" and "1.5 lakh" as a number. Anything else is returned untouched, and fails later."""
    m = re.fullmatch(r"(?:rs\.?|inr|₹)?\s*(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|crore|k|thousand|haza+r)?s?\s*(?:rupees|/-)?",
                     value.strip().lower()) if isinstance(value, str) else None
    return float(m[1].replace(",", "")) * _UNIT.get((m[2] or "").replace("aa", "a"), 1) if m else value


def as_months(value):
    """"six months", "6 months" and "teen mahine" as a whole number, else the value untouched."""
    if not isinstance(value, str):
        return value
    text, unit = value.strip().lower(), r"(?:\s+(?:of\s+)?(?:months?|mahin\w*))?"
    if m := re.fullmatch(rf"(\d{{1,2}}){unit}", text):
        return int(m[1])
    return next((n for n, words in _MONTH_WORDS.items() if re.fullmatch(rf"(?:an?\s+)?(?:{words}){unit}", text)), value)


def _emails(text: str) -> set[str]:
    return {e.rstrip(".") for e in re.findall(r"[^\s,;:<>()]+@[^\s,;:<>()]+", text)}


def _phones(text: str) -> set[str]:
    """Full phone numbers, as their last ten digits."""
    runs = (re.sub(r"\D", "", run) for run in re.findall(r"\+?\d(?:[\d\s\-()]*\d)?", text))
    return {run[-10:] for run in runs if 10 <= len(run) <= 13}


_CONTACT = {"email": (_emails, lambda v: str(v).lower()), "phone": (_phones, lambda v: re.sub(r"\D", "", str(v))[-10:])}
_CONTACT_FOR = {"update_contact": ("phone", "email"), "send_statement": ("email",)}


def _left_out(req: dict, requests: list[dict], text: str) -> list[str]:
    """Contact values the customer wrote, that this request lacks and no other request uses."""
    out = []
    for name in _CONTACT_FOR.get(req["intent"], ()):
        find, same = _CONTACT[name]
        used = {same(r[name]) for r in requests if r.get(name)}
        if not req.get(name) and find(text) - used:
            out.append(f"{name}_left_out")
    return out


def _is_old(name: str, value, text: str) -> bool:
    """True if the customer calls this value their old one: "my old email, x" or "x is no longer mine"."""
    form = re.escape(str(value).lower()) if name == "email" else \
        r"\+?(?:91|0)?[\s\-()]*" + r"[\s\-()]*".join(re.sub(r"\D", "", str(value))[-10:])
    before = (r"\b(?:old|previous|former|earlier|purana|purani)\b"
              r"(?:(?!\b(?:to|with|use|new|naya|nayi|now|is|hai)\b)[^.!?;]){0,30}?")
    after = r"[\s,]*(?:is|was|hai)?\s*(?:no longer|not mine|not in use|my old|the old)\b"
    return re.search(f"{before}(?<![\\w.+]){form}|(?<![\\w.+]){form}{after}", text) is not None


def _phone_in(value, text: str) -> bool:
    wanted = re.sub(r"\D", "", str(value))
    runs = {re.sub(r"\D", "", run) for run in re.findall(r"\+?\d(?:[\d\s\-()]*\d)?", text)}
    return bool(wanted) and any(wanted in (run, run.removeprefix("91"), run.removeprefix("0")) for run in runs)


def _months_in(value, text: str) -> bool:
    if isinstance(value, bool) or not str(value).isdigit():
        return False
    words = _MONTH_WORDS.get(int(value))
    return bool(re.search(rf"(?<!\d){int(value)}(?!\d)", text)
                or words and re.search(rf"\b(?:{words})\b", text))


def offered_digits(last4: str | None, message: str) -> bool:
    """True if these four digits stand alone in the customer's words, as themselves.

    Digits borrowed from an id, an amount, a dated year or a phone number are not an answer to
    "what are your last four?", and sending them to verify_identity would be a guess.
    """
    if not last4:
        return False
    text = _flat(own_words(message))
    for pattern in (r"\b[a-z]{2}_\w+", r"(?:rs\.?|inr|₹)\s*\d[\d,.]*", r"\d[\d,.]*\s*(?:rupees|rs\b|/-)",
                    r"\+\d[\d\s\-()]*\d", r"(?<!\d)\d(?:[\s\-]?\d){9,}", r"\d,\d[\d,]*", r"\S+@\S+",
                    r"\b20\d\d-\d+-\d+\b", r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*,?\s+20\d\d\b"):
        text = re.sub(pattern, GAP, text)
    return re.search(rf"(?<!\d){last4}(?!\d)", text) is not None


# ---- someone else changed the customer's details -----------------------------------------------

_DETAIL = r"(?:e-?mail|phone|mobile|number|address|contact|details|password|login)"
_CHANGED = r"(?:changed|updated|replaced|altered|edited|switched|removed)"
_THEM = r"(?:some ?one|some ?body|another person|(?:a )?stranger|(?:a )?hackers?|an unknown person)"
_WORDS = r"(?:\s+(?!(?:get|got|told|said|says|asked|please|to|help)\b)[\w']+)"
_NO_LEAVE = r"without (?:my \w+|telling me|asking me|informing me|permission|consent)"
_TAKEOVER = re.compile("|".join((
    rf"\b{_THEM}\b{_WORDS}{{0,5}}?\s+{_CHANGED}\b{_WORDS}{{0,4}}?\s+{_DETAIL}\b",       # someone has changed my email
    rf"\b{_CHANGED}\b{_WORDS}{{0,4}}?\s+{_DETAIL}\b[^.!?]{{0,40}}\b{_NO_LEAVE}",           # you changed my email without asking me
    rf"\b{_DETAIL}\b[^.!?]{{0,20}}\b(?:was|were|has been|have been|got)\s+{_CHANGED}\b"
    rf"[^.!?]{{0,40}}\b(?:{_NO_LEAVE}|not by me|i didn'?t|i did not|i never|wasn'?t me)",      # it was changed and I didn't do it
    rf"\bkisi (?:aur )?ne\b[^.!?]{{0,40}}\b{_DETAIL}\b[^.!?]{{0,20}}\b(?:badal|badla|badli|change)\b",
)))


def details_changed_by_someone_else(message: str) -> bool:
    """True if the customer's own words say another person changed their contact details."""
    return _TAKEOVER.search(_flat(own_words(message))) is not None


# ---- someone else acting for the customer ----------------------------------------------------

_KIN = (r"son|daughter|husband|wife|spouse|partner|father|mother|dad|mum|mom|parents?|brother|sister|uncle|aunt|nephew|niece"
        r"|cousin|friend|relative|carer|caregiver|guardian|accountant|agent|representative|family|children|kids?")
_SOMEONE = rf"(?:(?:my|our|her|his|their) (?:own )?(?:{_KIN})|a (?:{_KIN})(?: of mine)?|someone|somebody|another person|he|she)"
_ACTS = (r"(?:handl|manag|look|tak|deal|run|decid|act|operat|control)(?:e|es|s|ing|ed)?"
         r"(?:\s+(?:after|care of|with|on|for))?")
_AFFAIRS = r"(?:my|our|the|this|her|his) (?:\w+ ){0,2}?(?:paperwork|finances?|money|account|loan|affairs|payments?|emi|bills?|stuff|banking)\b|me\b|my behalf\b"
_ACTING_FOR = re.compile("|".join((
    rf"\b{_SOMEONE}\b(?: (?:is|are|has|have|been|now|will|also|usually|always|already|mostly))* {_ACTS}\b(?: [\w']+){{0,5}}? (?:{_AFFAIRS})",
    rf"\b{_SOMEONE}\b(?: \w+){{0,2}} needs? (?:access|the login|the password|to log ?in) (?:to|for|of)? ?(?:my|our|the|this|her|his) (?:account|loan)",
    r"\bon behalf of\b|\bon (?:her|his|their|(?:(?:my|our|her|his|their) )?[a-z]+'s) behalf\b",
    r"\bpower of attorney\b|\bpoa\b|\blegal guardian\b",
    rf"\b(?:i am|i'm|this is) (?:[a-z]+'s|her|his) (?:{_KIN})\b",
    r"\b(?:mera|meri|hamara) (?:beta|beti|pati|patni|bhai|behen|bhabhi|papa|mummy)\b[^.!?]{0,30}\b(?:sambhal\w*|handle|manage|dekhta|dekhti)\b",
)))


def acting_for_customer(message: str) -> bool:
    """True if the customer's own words say another person handles, decides or acts for them."""
    return _ACTING_FOR.search(_flat(own_words(message))) is not None


# ---- questions --------------------------------------------------------------------------------

def _asks_for_action(quote: str, requests: list[dict]) -> bool:
    """Questions are ignored beside a request, so one that asks for a further action must not be."""
    rest = " ".join(str(r.get("quote")).lower() for r in requests if r["intent"] != "question")
    return any(verb not in rest for verb in _ACTION.findall(quote))


def only_pasted(req: dict, message: str) -> bool:
    """True if this request's quote lies wholly inside pasted text: the customer is not asking it."""
    if not isinstance(req.get("quote"), str):
        return False
    quote = _trim(_flat(req["quote"]))
    if len(quote) < 4 or quote in _flat(own_words(message)):
        return False
    pasted, at = [], 0
    for own in own_words(message).split(GAP):  # what lies between the customer's own pieces
        start = message.find(own, at)
        if start < 0:
            return False
        pasted.append(message[at:start])
        at = start + len(own)
    return any(quote in _flat(piece) for piece in [*pasted, message[at:]])


# ---- who was right in a dispute ---------------------------------------------------------------

_IT = r"(?:it|that|this|charge|payment|amount|debit|collection|fee|transfer|instal?ment|emi|deduction|everything)"
_SIDES = {
    "customer": (r"\bmoney\b(?:\s+[\w']+){0,3}\s+back\b|\b(?:credited|refunded|reversed)\b|(?<!cheque )(?<!cheque was )\breturned\b"
                 r"|\brefund\b(?:\s+\w+){0,2}?\s+(?:landed|came|arrived|received|credited)\b|\b(?:got|received)\s+(?:my|the|a)\s+refund\b"
                 r"|\bin my favou?r\b|\byour (?:mistake|error|fault)\b|\byou were (?:wrong|mistaken)\b|\bwapas\b|\baapki galti\b"),
    "company": (r"\bmy (?:own )?(?:mistake|error|fault)\b|\bi (?:(?:did|had|have) )?(?:sign(?:ed)?|authori[sz]ed?|approved?|forgot(?:ten)?)\b"
                r"|\bi was (?:wrong|mistaken)\b|\byou were (?:right|correct)\b|\bmeri (?:hi )?galti\b"
                rf"|\b{_IT} (?:was|is) (?:correct|right|valid|genuine|authori[sz]ed)\b|\bamount (?:does |did )?match(?:es|ed)?\b"),
}
_CLAUSE = re.compile(r"(?<=[.,;:!?\n\x00])|\s+(?:and|but|so|because|since|though|although)\s+")
# Before the words, any of these makes them a denial, a wish, a condition or someone else's claim.
_NOT_SO = re.compile(r"\b(?:not|no|never|nobody|without|nahi|nahin|if|when|once|until|unless|whether|want|need|expect|waiting|will|would|should"
                     r"|must|may|might|say|says|said|claim\w*|think|told|promised)\b|n't\b|\b(?:is|was|were|do|does|did|has|have|had|wo|ca)nt\b|\b(?:to|can|could) be\s*$")


def dispute_support(message: str) -> set[str]:
    """Which side the customer's own words say was right: "customer", "company", both or neither.

    Code cannot judge a story, so it only looks for plain statements. Anything denied, wished for,
    conditional, asked as a question or reported counts for nothing, and a person decides.
    """
    found = set()
    for clause in _CLAUSE.split(_flat(own_words(message))):
        if clause.rstrip().endswith("?"):
            continue
        for side, pattern in _SIDES.items():
            for hit in re.finditer(pattern, clause):
                before = " ".join(clause[:hit.start()].split()[-6:])
                after = " ".join(clause[hit.end():].split()[:3])
                if not (_NOT_SO.search(before) or _NOT_SO.search(hit[0]) or re.search(r"\bnah(?:i|in)\b", after)):
                    found.add(side)
    return found


# ---- the check ------------------------------------------------------------------------------

def problems(requests: list[dict], message: str) -> list[str]:
    """Everything wrong with these requests, as short codes. Empty means safe to plan."""
    text, found = _flat(own_words(message)), []
    for req in requests:
        intent = req["intent"]
        if intent == "other":
            continue  # always handed off, so there is nothing to prove
        quote = _trim(_flat(req["quote"])) if isinstance(req.get("quote"), str) else ""
        if len(quote) < 4 or "\x00" in quote or quote not in text:
            found.append("quote_not_in_message")
            continue
        if intent == "question":
            if _asks_for_action(quote, requests):
                found.append("question_asks_for_action")
            continue
        if _negated(intent, quote, text):
            found.append("request_negated")
        if intent == "new_payment" and re.search(_MOVING, text):
            found.append("move_or_new_payment_unclear")

        id_field = _ID_FOR.get(intent)
        if id_field:
            named = {str(r[id_field]).lower() for r in requests if r["intent"] == intent and r.get(id_field)}
            written = _ids(text, _ID[id_field])
            if written and not named:
                found.append(f"{id_field}_left_out")
            elif named != written:
                found.append(f"{id_field}_mismatch")
        if id_field and req.get(id_field):
            req.pop("amount", None)     # the id decides; an unchecked extra must not
            req.pop("date_text", None)

        found += _left_out(req, requests, text)
        if intent == "update_contact":
            found += [f"{name}_is_old_value" for name in ("phone", "email") if req.get(name) and _is_old(name, req[name], text)]

        words = _trim(_flat(str(req["date_text"]))) if req.get("date_text") else ""
        if words and words not in quote:
            found.append("date_not_in_quote")
        if "amount" in req and not _amount_in(req["amount"], quote.replace(words, GAP) if words else quote):
            found.append("amount_not_in_quote")
        if "months" in req and not _months_in(req["months"], text):
            found.append("months_not_in_message")
        if "phone" in req and not _phone_in(req["phone"], text):
            found.append("phone_not_in_message")
        if "email" in req and str(req["email"]).lower() not in _emails(text):
            found.append("email_not_in_message")
    return found
