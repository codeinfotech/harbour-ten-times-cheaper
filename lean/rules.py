"""Pattern-only stages: the free tripwires, and a no-model reader kept as a baseline."""
from __future__ import annotations

import re

# Phrases where policy.md requires a person whatever else the message says. Deliberately narrow:
# a false hit is an elective deferral, and those are capped at 10%.
TRIPWIRES: dict[str, str] = {
    "insolvency": r"\binsolven|\bbankrupt|\bdebt (?:advi[cs]e|advis[eo]r|agency|charity|counsell?or|management)",
    "legal": r"\bsolicitor|\blawyer|\badvocate\b|\blegal (?:notice|action)|\bombudsman|\bconsumer (?:court|forum)|\bjournalist",
    "vulnerable": r"\bpassed away\b|\b(?:husband|wife|father|mother|son|daughter|brother|sister) (?:has )?died\b|\bbereave|\bprobate\b|\bdementia\b|\bin (?:the )?hospital\b|\bterminal(?:ly)? ill|\bsuicid",
    "denies_debt": r"\bnever (?:taken|took) (?:this|any|a) loan\b|\b(?:account|loan) is not mine\b|\bnot my (?:loan|account)\b",
}


def tripwire(message: str) -> str | None:
    for flag, pattern in TRIPWIRES.items():
        if re.search(pattern, message, re.I):
            return flag
    return None


_INTENT_PATTERNS = [
    ("close_dispute", r"\bdp_\w+|\bclose\b.*\bdispute|\bwithdraw\b.*\bdispute"),
    ("open_dispute", r"\bdispute|\bwrong charge|\bdebited twice|\bauthori[sz]e nahi"),
    ("cancel_autopay", r"\bauto ?-?(?:pay|debit)|\bmandate\b"),
    ("waive_fee", r"\bwaive|\bfe_\w+|\b(?:late|bounce|processing|return|prepayment) (?:fee|charge)"),
    ("hardship", r"\bhardship|\brelief\b|\blost my job|\breduced income"),
    ("move_payment", r"\b(?:move|push|postpone|reschedule|shift|delay)\b.*\b(?:payment|emi|instal?ment|collection)"),
    ("send_statement", r"\bstatement\b|\baccount summary"),
    ("update_contact", r"\b(?:update|change)\b.*\b(?:email|phone|number|mobile)|\bnew (?:number|email)|\bnumber (?:badal|change)"),
    ("request_document", r"\b(?:payslip|salary slip|proof|certificate|bank records|document|letter)\b"),
    ("new_payment", r"\b(?:pay|payment of)\b.*\b(?:rs|inr|₹)"),
]
_DOCS = {"income_proof": r"payslip|salary slip|income", "bank_statement": r"bank (?:records|statement)",
         "id_proof": r"\bid\b|aadhaar|\bpan\b|passport", "address_proof": r"address",
         "medical_certificate": r"medical|doctor", "employment_letter": r"employ|\bhr\b"}


def read(message: str):
    """Regex reader. Exists to measure what the model is actually buying."""
    from .evidence import own_words
    from .interpret import Reading
    low = own_words(message).lower()
    intent, hit = next(((name, m) for name, pat in _INTENT_PATTERNS if (m := re.search(pat, low, re.S))),
                       ("other", None))
    req: dict = {"intent": intent}
    if hit:  # quote the whole sentence the pattern matched in
        start = max((m.end() for m in re.finditer(r"[.!?\n]\s", low[:hit.start()])), default=0)
        end = re.search(r"[.!?\n](?:\s|$)|\x00", low[hit.end():])
        req["quote"] = low[start:hit.end() + end.start() if end else len(low)].split("\x00")[-1].strip()

    def first(pattern: str):
        m = re.search(pattern, low)
        return m.group(1) if m else None

    if intent == "waive_fee":
        req["fee_id"] = first(r"\b(fe_\w+)")
    elif intent == "open_dispute":
        req["payment_id"] = first(r"\b(pm_\w+)")
    elif intent == "close_dispute":
        req["dispute_id"] = first(r"\b(dp_\w+)")
        if re.search(r"refund|credited|returned|in my favour|money is back", low):
            req["result"] = "money_returned_or_company_error"
        elif re.search(r"my mistake|sorry|does match|was authori[sz]ed|you were right", low):
            req["result"] = "customer_was_mistaken"
    elif intent == "hardship":
        req["months"] = next((n for n, w in {2: "two", 3: "three|teen", 4: "four", 5: "five", 6: "six",
                                             12: "twelve|year"}.items() if re.search(rf"\b(?:{w}|{n})\b", low)), None)
    elif intent == "update_contact":
        req["email"] = first(r"([\w.+-]+@[\w.-]+\w)")
        req["phone"] = first(r"(\+?\d{10,13})\b")
    elif intent == "send_statement":
        req["email"] = first(r"([\w.+-]+@[\w.-]+\w)")
    elif intent == "request_document":
        req["kinds"] = [k for k, p in _DOCS.items() if re.search(p, low)][:1]
    elif intent == "new_payment":
        req["amount"] = (first(r"(?:rs\.?|inr|₹)\s*([\d,]+)") or "").replace(",", "") or None
    if intent in ("new_payment", "open_dispute"):
        m = re.search(r"\b\d{1,2} (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*", low)
        if m:
            req["date_text"] = m.group(0)
    last4 = re.findall(r"(?<![\d+_])(\d{4})(?!\d)", low)
    return Reading(requests=[{k: v for k, v in req.items() if v}], last4=last4[-1] if last4 else None)
