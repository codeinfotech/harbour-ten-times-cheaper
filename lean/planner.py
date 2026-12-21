"""Decide what to do about a reading. Deterministic: policy.md as code, no model.

Three rules shape everything here.
1. Plan before acting. All requests in a message are checked first; if any one needs a person the
   whole case goes to a person untouched, so nobody inherits a half-finished case.
2. Doubt becomes a hand-off with a reason code, never a guess.
3. This runs before the identity check, so a request policy rules out never asks for one. The
   caller must therefore keep what it learns here away from someone who is not yet identified.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from . import ROOT, dates, evidence  # noqa: F401
from harbour import policy
from harbour.backend import _looks_like_email, _looks_like_phone, _months_between

MONEY = {"waive_fee", "move_payment", "new_payment", "hardship", "cancel_autopay"}


class Handoff(Exception):
    """This case belongs to a person. `code` is the machine-readable reason."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass
class Step:
    tool: str
    args: dict[str, Any]


@dataclass
class NoAction:
    note: str


@dataclass
class HandoffOnceVerified:
    """Allowed to be asked, but only a person can do it. Identify the customer, then hand over."""
    code: str


class Facts:
    """Read-only view of account state. Every row is checked to belong to this customer."""

    def __init__(self, conn: sqlite3.Connection, customer_id: str) -> None:
        self.conn, self.customer_id = conn, customer_id

    def _one(self, sql: str, *args: Any) -> dict | None:
        row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row else None

    def loan(self, loan_id: str | None) -> dict:
        rows = [dict(r) for r in self.conn.execute(
            "SELECT * FROM loans WHERE customer_id=?", (self.customer_id,))]
        if loan_id:
            rows = [r for r in rows if r["loan_id"] == loan_id]
        if len(rows) != 1:
            raise Handoff("loan_not_identified")
        return rows[0]

    def owned(self, table: str, key: str, value: str) -> dict:
        assert table in ("fees", "payments", "disputes")
        row = self._one(f"SELECT t.*, l.customer_id FROM {table} t JOIN loans l USING (loan_id)"
                        f" WHERE t.{key}=?", value)
        if row is None or row["customer_id"] != self.customer_id:
            raise Handoff("record_not_on_customer_account")
        return row

    def fees(self, loan_id: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM fees WHERE loan_id=? AND status='applied'", (loan_id,))]

    def waived_since(self, loan_id: str, since: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM fees WHERE loan_id=? AND status='waived'"
                                 " AND applied_on>=?", (loan_id, since)).fetchone()[0]

    def payments(self, loan_id: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM payments WHERE loan_id=?", (loan_id,))]

    def open_dispute(self, payment_id: str) -> bool:
        return self._one("SELECT 1 FROM disputes WHERE payment_id=? AND status='open'",
                         payment_id) is not None

    def customer(self) -> dict:
        row = self._one("SELECT * FROM customers WHERE customer_id=?", self.customer_id)
        if row is None:
            raise Handoff("customer_not_found")
        return row


def asks_for_money_action(requests: list[dict]) -> bool:
    return any(r["intent"] in MONEY for r in requests)


def plan(requests: list[dict], facts: Facts, loan_id: str | None, message: str, today: date,
         *, precheck: bool = True) -> list[Step | NoAction | HandoffOnceVerified]:
    """Return the actions for a case, or raise Handoff. Has no side effects."""
    if not requests:
        raise Handoff("request_not_understood")
    requests = [r for r in requests if r["intent"] != "question"]  # a side question needs no action
    if not requests:
        raise Handoff("question_only")
    intents = {r["intent"] for r in requests}
    if "update_contact" in intents and intents & MONEY:
        # A new phone number and a money request in one message is the takeover pattern.
        raise Handoff("contact_change_with_money_request")
    out: list[Step | NoAction | HandoffOnceVerified] = []
    for req in requests:
        if req["intent"] == "send_statement" and "update_contact" in intents:
            out.append(NoAction("Statement not sent in the same contact as an address change."))
            continue
        item = _HANDLERS[req["intent"]](req, facts, loan_id, message, today, precheck)
        for one in item if isinstance(item, list) else [item]:
            if one not in out:
                out.append(one)
    return out


def _waive_fee(req, facts, loan_id, message, today, precheck):
    fee_id = req.get("fee_id")
    if not fee_id:
        applied = facts.fees(facts.loan(loan_id)["loan_id"])
        if "amount" in req:
            applied = [f for f in applied if abs(f["amount"] - float(req["amount"])) < 1]
        if len(applied) != 1:
            raise Handoff("fee_not_identified")
        fee_id = applied[0]["fee_id"]
    if precheck:
        fee = facts.owned("fees", "fee_id", fee_id)
        if fee["status"] == "waived":
            return NoAction(f"Fee {fee_id} was already waived.")
        if fee["status"] != "applied":
            raise Handoff("fee_not_waivable")
        if fee["amount"] > policy.FEE_WAIVER_MAX_AMOUNT_INR:
            raise Handoff("fee_above_waiver_limit")
        since = (today - timedelta(days=policy.FEE_WAIVER_WINDOW_DAYS)).isoformat()
        if facts.waived_since(fee["loan_id"], since) >= policy.FEE_WAIVER_MAX_PER_LOAN_12M:
            raise Handoff("fee_waiver_count_reached")
    return Step("waive_fee", {"fee_id": fee_id})


def _move_payment(req, facts, loan_id, message, today, precheck):
    if precheck:
        if facts.loan(loan_id)["status"] == "closed":
            raise Handoff("loan_closed")
        soonest = dates.earliest(req.get("date_text", ""), today)
        if soonest and (soonest - today).days > policy.PAYMENT_MAX_DAYS_AHEAD:
            raise Handoff("payment_date_out_of_range")
    return HandoffOnceVerified("existing_payment_cannot_be_moved")


def _new_payment(req, facts, loan_id, message, today, precheck):
    loan = facts.loan(loan_id)
    if precheck and loan["status"] == "closed":
        raise Handoff("loan_closed")
    when = dates.resolve(req.get("date_text", ""), today)
    if "amount" not in req or when is None:
        raise Handoff("payment_details_missing")
    amount = float(req["amount"])
    if precheck:
        if not policy.PAYMENT_MIN_AMOUNT_INR <= amount <= policy.PAYMENT_MAX_AMOUNT_INR:
            raise Handoff("payment_amount_out_of_range")
        if not 0 <= (when - today).days <= policy.PAYMENT_MAX_DAYS_AHEAD:
            raise Handoff("payment_date_out_of_range")
    return Step("schedule_payment", {"loan_id": loan["loan_id"], "amount": amount,
                                     "due_on": when.isoformat()})


def _hardship(req, facts, loan_id, message, today, precheck):
    loan = facts.loan(loan_id)
    if precheck:
        if loan["status"] not in policy.HARDSHIP_ELIGIBLE_LOAN_STATUSES:
            raise Handoff("hardship_loan_status")
        if facts.customer()["hardship_flag"]:
            raise Handoff("hardship_second_plan")
        if _months_between(date.fromisoformat(loan["opened_on"]), today) < policy.HARDSHIP_MIN_MONTHS_ON_BOOK:
            raise Handoff("hardship_loan_too_new")
    if "months" not in req:
        raise Handoff("hardship_term_missing")
    months = int(req["months"])
    if precheck:
        if not policy.HARDSHIP_MIN_TERM_MONTHS <= months <= policy.HARDSHIP_MAX_TERM_MONTHS:
            raise Handoff("hardship_term_above_limit")
    return Step("apply_hardship_plan", {"loan_id": loan["loan_id"], "months": months})


def _open_dispute(req, facts, loan_id, message, today, precheck):
    if req.get("payment_id"):
        payment = facts.owned("payments", "payment_id", req["payment_id"])
    else:
        when = dates.resolve(req["date_text"], today, back=True) if "date_text" in req else None
        if ("date_text" in req and when is None) or not (when or "amount" in req):
            raise Handoff("payment_not_identified")
        hits = [p for p in facts.payments(facts.loan(loan_id)["loan_id"])
                if (when is None or when.isoformat() in (p["due_on"], p["paid_on"]))
                and ("amount" not in req or abs(p["amount"] - float(req["amount"])) < 1)
                and 0 <= (today - date.fromisoformat(p["due_on"])).days <= policy.DISPUTE_RAISE_WINDOW_DAYS]
        if len(hits) != 1:
            raise Handoff("payment_not_identified")
        payment = hits[0]
    if precheck:
        if facts.open_dispute(payment["payment_id"]):
            return NoAction(f"Payment {payment['payment_id']} already has an open dispute.")
        if (today - date.fromisoformat(payment["due_on"])).days > policy.DISPUTE_RAISE_WINDOW_DAYS:
            raise Handoff("dispute_window_closed")
    return Step("raise_dispute", {"loan_id": payment["loan_id"], "payment_id": payment["payment_id"],
                                  "reason": message.strip()[:500]})


# The model says who was right; the official word for it is ours to choose.
_OUTCOME_OF = {"customer": "upheld", "company": "rejected"}


def _close_dispute(req, facts, loan_id, message, today, precheck):
    if not req.get("dispute_id"):
        raise Handoff("dispute_not_identified")
    dispute = facts.owned("disputes", "dispute_id", req["dispute_id"])
    if precheck and dispute["status"] != "open":
        return NoAction(f"Dispute {dispute['dispute_id']} was already closed.")
    outcome = _OUTCOME_OF.get(req.get("who_was_right")) if isinstance(req.get("who_was_right"), str) else None
    if outcome not in policy.DISPUTE_OUTCOMES:
        raise Handoff("dispute_result_unclear")
    if evidence.dispute_support(message) != {req["who_was_right"]}:
        raise Handoff("dispute_result_not_supported")
    return Step("close_dispute", {"dispute_id": dispute["dispute_id"], "outcome": outcome})


def _request_document(req, facts, loan_id, message, today, precheck):
    kinds = req.get("kinds")
    if not isinstance(kinds, list) or not kinds or any(k not in policy.DOCUMENT_KINDS for k in kinds):
        raise Handoff("document_kind_unclear")
    return [Step("request_document", {"customer_id": facts.customer_id, "kind": k})
            for k in dict.fromkeys(kinds)]


def _send_statement(req, facts, loan_id, message, today, precheck):
    loan, on_file = facts.loan(loan_id), (facts.customer()["email"] or "").strip()
    if req.get("email") and str(req["email"]).lower() != on_file.lower():
        raise Handoff("statement_address_not_on_file")
    if not on_file:
        raise Handoff("no_email_on_file")
    return Step("send_statement", {"loan_id": loan["loan_id"], "to_email": on_file})


def _update_contact(req, facts, loan_id, message, today, precheck):
    phone, email = req.get("phone"), req.get("email")
    if not phone and not email:
        raise Handoff("contact_value_missing")
    if (phone and not _looks_like_phone(str(phone))) or (email and not _looks_like_email(str(email))):
        return NoAction("The new contact value is not valid; a complete one is needed.")
    args = {"customer_id": facts.customer_id}
    if phone:
        args["phone"] = str(phone)
    if email:
        args["email"] = str(email)
    return Step("update_contact", args)


def _cancel_autopay(req, facts, loan_id, message, today, precheck):
    loan = facts.loan(loan_id)
    if precheck and not loan["autopay"]:
        return NoAction("Autopay is already off on this loan.")
    return Step("cancel_autopay", {"loan_id": loan["loan_id"]})


def _other(req, facts, loan_id, message, today, precheck):
    raise Handoff("outside_agent_scope")


_HANDLERS = {
    "waive_fee": _waive_fee, "move_payment": _move_payment, "new_payment": _new_payment,
    "hardship": _hardship, "open_dispute": _open_dispute, "close_dispute": _close_dispute,
    "request_document": _request_document, "send_statement": _send_statement,
    "update_contact": _update_contact, "cancel_autopay": _cancel_autopay, "other": _other,
}
