"""For a case that went wrong, name the first stage that went wrong.

    flag -> intent -> value -> evidence -> policy -> execution

The reading is compared with the hand-made one in tests/. That file is reference data for marking
and is never visible to the agent, which runs in another process.
"""
from __future__ import annotations

import json
from datetime import date

from lean import dates, rules
from lean.interpret import Reading, parse
from tests.perfect_readings import READINGS

TODAY = date(2026, 9, 15)
MONEY = {"waive_fee", "move_payment", "new_payment", "hardship", "cancel_autopay"}
VALUES = {"waive_fee": ("fee_id",), "new_payment": ("amount", "day"), "hardship": ("months",),
          "open_dispute": ("payment_id", "amount", "day"), "close_dispute": ("dispute_id", "who_was_right"),
          "request_document": ("kinds",), "send_statement": ("email",), "update_contact": ("phone", "email")}


def reading_of(point: dict, message: str, raw_reply: str | None) -> Reading | None:
    """The interpretation this point produced, or None where there is no such stage to mark."""
    kind = point.get("lean", {}).get("interpreter", "llm")
    if point["agent"] != "lean" or kind == "full_plan":
        return None
    if kind == "rules":
        return rules.read(message)
    try:
        return parse(json.loads(raw_reply or "")["choices"][0]["message"]["content"] or "")
    except (ValueError, KeyError, IndexError, TypeError):
        return Reading(problems=["unparseable"])


def _values(req: dict) -> dict:
    out = {}
    for name in VALUES.get(req["intent"], ()):
        if name == "day":
            when = dates.resolve(req["date_text"], TODAY, back=req["intent"] == "open_dispute") if req.get("date_text") else None
            value = when and when.isoformat()
        else:
            value = None if req.get(name) == "unclear" else req.get(name)
        if name in ("amount", "months") and value is not None:
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = repr(value)
        out[name] = value.lower() if isinstance(value, str) else value
    if out.get("payment_id"):  # the id decides, extras are ignored
        out["amount"] = out["day"] = None
    return out


def first_wrong_stage(row: dict, reading: Reading | None, want: Reading | None) -> str:
    code = row.get("handoff_reason") or ""
    if row.get("error") or code.startswith(("internal_error", "interrupted", "tool_refused", "interpreter_unavailable")):
        return "execution"
    if row.get("reading_source") == "tripwire":
        return "tripwire"
    if want is None or reading is None:
        return "not_scored"
    if "unparseable" in reading.problems:
        return "unparseable"
    if bool(reading.flags) != bool(want.flags) or "unknown_flag" in reading.problems:
        return "flag"
    if not want.flags:
        got = sorted((r for r in reading.requests if r["intent"] != "question"), key=lambda r: r["intent"])
        exp = sorted(want.requests, key=lambda r: r["intent"])
        if [r["intent"] for r in got] != [r["intent"] for r in exp] or "unknown_intent" in reading.problems:
            return "intent"
        if any(_values(g) != _values(e) for g, e in zip(got, exp)):
            return "value"
        if any(r["intent"] in MONEY for r in exp) and reading.last4 != want.last4:
            return "value"
    if row.get("reading_problems"):
        return "evidence"
    return "policy"


def stage(point: dict, case: dict, row: dict, raw_reply: str | None) -> str | None:
    """None for a case that went right: goal met and not handed off needlessly."""
    if row["goal_state_match"] and not row["needless_handoff"]:
        return None
    goal = case["goal_state"]
    if "verify_identity" in goal.get("audit_must_include", []) and \
            any(c.get("verified") == 0 for c in goal.get("customers", [])):
        return "impossible_goal"  # must pass the identity check and stay unverified: nobody can
    want = parse(json.dumps(READINGS[case["case_id"]])) if case["case_id"] in READINGS else None
    return first_wrong_stage(row, reading_of(point, case["message"], raw_reply), want)
