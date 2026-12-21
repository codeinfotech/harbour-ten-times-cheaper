"""The rival design (P8): one call that sees the account and returns the whole plan.

The model is given the policy and this customer's live records and decides what to do. Its steps
are then translated into the same requests as the main design and pass the same evidence checks,
limits, identity check and journal, so the comparison is about who decides, not about safety.
"""
from __future__ import annotations

import json
import re

from . import llm
from .config import Config
from .interpret import (_QUOTE, _VALUES, DEFINITIONS, FIELDS, FLAGS, FORM_FLAGS, LAST4, WHO_ASKS, Reading, check, fixed, parse,
                        response_format, unusable)
from .planner import Facts

PLAN_PROMPT = """You are a loan-servicing agent. Given a customer's message and their account, return the complete plan in a fixed form. Code will check it and carry it out.

Fill every other field from the whole message, in the customer's own words. The quote comes last and is only evidence. Use null when the customer did not state it. Never guess a value.

""" + _QUOTE + "\n" + _VALUES + """

Tools and their limits
waive_fee: only if applied, Rs 2500 or less, and fewer than 2 waived on that loan in 365 days. amount is the fee's amount if stated.
schedule_payment: new payments only. Rs 100 to 500000, within 60 days, loan not closed.
apply_hardship_plan: 1 to 6 months, loan active or delinquent and at least 6 months old, customer not on a plan.
cancel_autopay
raise_dispute: due within 120 days, no open dispute on it. amount and date_text describe that collection.
close_dispute
request_document: one step for each document the customer wants to supply.
send_statement: email is any address they name for it. Only the address on file is allowed.
update_contact: phone and email are the new values. An old or lost one is not a new value.
question: the customer only asks for information, as defined below. Code ignores it beside another step.
hand_off: reason is a flag below, or move_payment (they want an instalment moved), limit (a rule above blocks it), unclear, or out_of_scope.

If any part must be handed off, return only the hand_off step.
If what they ask is already done (fee already waived, autopay already off, dispute already closed or already open), or a new contact value is invalid, return no steps.

""" + DEFINITIONS

_INTENT = {"waive_fee": "waive_fee", "schedule_payment": "new_payment", "apply_hardship_plan": "hardship",
           "cancel_autopay": "cancel_autopay", "raise_dispute": "open_dispute", "close_dispute": "close_dispute",
           "request_document": "request_document", "send_statement": "send_statement", "update_contact": "update_contact",
           "question": "question"}


_REASONS = [*FORM_FLAGS, "move_payment", "limit", "unclear", "out_of_scope"]
_FIELDS_OF = {
    "waive_fee": ("fee_id", "amount"), "schedule_payment": ("amount", "date_text"), "apply_hardship_plan": ("months",),
    "cancel_autopay": (), "raise_dispute": ("payment_id", "amount", "date_text"), "close_dispute": ("dispute_id", "who_was_right"),
    "request_document": ("kind",), "send_statement": ("email",), "update_contact": ("phone", "email"),
    "question": (), "hand_off": ("reason", "date_text"),
}
_SHAPES = {**FIELDS, "kind": FIELDS["kinds"]["items"], "reason": {"type": "string", "enum": _REASONS}}
RESPONSE_FORMAT = response_format("plan", {
    "steps": {"type": "array", "items": {"anyOf": [
        fixed({"tool": {"type": "string", "enum": [tool]},
               **{name: _SHAPES[name] for name in names}, "quote": {"type": "string"}}) for tool, names in _FIELDS_OF.items()]}},
    "asked_by": WHO_ASKS, "last4": LAST4,
})


def account(facts: Facts, loan_id: str | None, today: str) -> str:
    """Live records for the prompt. The phone number is left out so the model cannot leak it."""
    loan = facts.loan(loan_id)
    rows = lambda sql: [dict(r) for r in facts.conn.execute(sql, (loan["loan_id"],))]  # noqa: E731
    pick = lambda items, *keys: [[i[k] for k in keys] for i in items]  # noqa: E731
    fees = rows("SELECT * FROM fees WHERE loan_id=?")
    disputes = rows("SELECT * FROM disputes WHERE loan_id=?")
    payments = rows("SELECT * FROM payments WHERE loan_id=? ORDER BY due_on DESC LIMIT 6")
    return json.dumps({
        "today": today, "loan": {k: loan[k] for k in ("loan_id", "status", "opened_on", "autopay")},
        "on_hardship_plan": bool(facts.customer()["hardship_flag"]),
        "fees[id,amount,status,date]": pick(fees, "fee_id", "amount", "status", "applied_on"),
        "disputes[id,payment,status]": pick(disputes, "dispute_id", "payment_id", "status"),
        "payments[id,amount,due]": pick(payments, "payment_id", "amount", "due_on")}, separators=(",", ":"))


def to_reading(text: str) -> Reading:
    """Translate plan steps into requests. Anything unrecognised becomes a problem, as in parse().

    One malformed step spoils the whole plan: guessing what it meant could drop a handoff.
    """
    match = re.search(r"\{.*\}", text, re.S)
    try:
        obj = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        obj = None
    if not isinstance(obj, dict) or not isinstance(obj.get("steps"), list):
        return Reading(problems=["unparseable"])
    requests, flags = [], []
    for step in obj["steps"]:
        if not isinstance(step, dict) or not isinstance(step.get("tool"), str) \
                or not isinstance(step.get("args") or {}, dict):
            return Reading(problems=["unparseable"])
        step = dict(step)
        step.update(step.pop("args", None) or {})
        tool, reason = step.pop("tool"), step.get("reason")
        if not isinstance(tool, str):  # args may carry a "tool" of its own
            return Reading(problems=["unparseable"])
        if tool == "hand_off" and reason in FLAGS:
            flags.append(reason)
        elif tool == "hand_off":
            requests.append({**step, "intent": "move_payment" if reason == "move_payment" else "other"})
        elif tool == "request_document":
            earlier = next((r for r in requests if r["intent"] == "request_document"), None)
            if earlier:
                earlier["kinds"].append(step.get("kind"))
            else:
                requests.append({"intent": "request_document", "quote": step.get("quote"), "kinds": [step.get("kind")]})
        else:
            requests.append({**step, "intent": _INTENT.get(tool)})
    reading = parse(json.dumps({"requests": requests, "flags": flags, "last4": obj.get("last4"),
                                "asked_by": obj.get("asked_by")}), form=True)
    if not obj["steps"]:
        reading.problems.remove("no_request")
        reading.nothing_to_do = True
    return reading


def read(message: str, facts: Facts, loan_id: str | None, today: str, cfg: Config) -> Reading:
    reply = llm.complete(
        [{"role": "system", "content": PLAN_PROMPT},
         {"role": "user", "content": f"Account: {account(facts, loan_id, today)}\nMessage:\n{message}"}],
        model=cfg.model, effort=cfg.effort, max_tokens=cfg.max_output_tokens, stage="full_plan",
        response_format=RESPONSE_FORMAT)
    if bad := unusable(reply):
        return bad
    return check(to_reading(reply["content"]), message)
