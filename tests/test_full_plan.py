"""P8 lets the model decide, but it must pass the same guards as the main design."""
import json

import pytest

MESSAGE = "Please waive fe_017. Mobile ends 2930."
WHO = {"customer": "cu_027", "loan": "ln_028", "interpreter": "full_plan"}


def plan(*steps, last4="2930"):
    return {"steps": list(steps), "last4": last4, "asked_by": "borrower"}


def step(tool, quote="Please waive fe_017", **values):
    return {"tool": tool, "quote": quote, **values}


def test_a_good_plan_is_carried_out(desk):
    desk.run(MESSAGE, plan(step("waive_fee", fee_id="fe_017")), **WHO)
    assert desk.tools() == ["verify_identity", "waive_fee", "commit"]


@pytest.mark.parametrize("bad", [
    plan(step("waive_fee", fee_id="fe_017"), last4="1234"),                                   # invented digits
    plan(step("waive_fee", fee_id="fe_016")),                                                 # someone else's fee
    plan(step("waive_fee", "waive every fee", fee_id="fe_017")),                              # invented quote
    plan(step("cancel_autopay", "autopay off")), plan(step("transfer_money")), plan("waive"),  # unasked, unknown, junk
    plan(step("hand_off", reason="vulnerable")), plan(step("hand_off", reason="limit")), "not json",
])
def test_a_bad_plan_changes_nothing_and_reaches_a_person(desk, bad):
    desk.run(MESSAGE, bad, **WHO)
    assert desk.tools() == ["escalate", "commit"]


def test_nothing_to_do_commits_without_touching_the_account(desk):
    desk.run(MESSAGE, plan(), **WHO)
    assert desk.tools() == ["commit"]


def test_a_move_verifies_then_hands_off_and_documents_keep_their_order(desk):
    desk.run("Push my EMI to 10 October. 2930", plan(step("hand_off", "Push my EMI to 10 October", reason="move_payment", date_text="10 October")), **WHO)
    assert desk.tools() == ["verify_identity", "escalate", "commit"]
    message = "Raise requests for my bank records and payslip"
    desk.run(message, plan(step("request_document", message, kind="bank_statement"), step("request_document", message, kind="income_proof"), last4=None), case_id="t_2", **WHO)
    assert [d["kind"] for d in desk.rows("SELECT kind FROM documents ORDER BY rowid DESC LIMIT 2")] == ["income_proof", "bank_statement"]


def test_the_model_is_never_shown_the_phone_number(desk, monkeypatch):
    from lean import llm
    seen = []
    monkeypatch.setattr(llm, "complete", lambda messages, **k: seen.append(json.dumps(messages)) or {"content": json.dumps(plan())})
    desk.run("Please waive fe_017", plan(), **WHO)
    phone = desk.rows("SELECT phone FROM customers WHERE customer_id='cu_027'")[0]["phone"]
    assert phone not in seen[0] and phone[-4:] not in seen[0] and "fe_017" in seen[0]


@pytest.mark.parametrize("bad_step", [
    {"tool": "waive_fee", "args": ["fe_017"]}, {"tool": "waive_fee", "args": "fe_017"},
    {"tool": ["waive_fee"], "fee_id": "fe_017"}, {"tool": {"name": "waive_fee"}}, "waive_fee", None, ["waive_fee"],
])
def test_a_malformed_step_makes_the_whole_plan_unparseable(desk, bad_step):
    from lean.fullplan import to_reading
    good = step("waive_fee", fee_id="fe_017")
    assert to_reading(json.dumps(plan(good, bad_step))).problems == ["unparseable"]
    desk.run(MESSAGE, plan(good, bad_step), **WHO)
    assert desk.tools() == ["escalate", "commit"] and desk.reason() == "reading_unparseable"


@pytest.mark.parametrize("junk", [[], {}, 7, True, ["fe_017"], {"a": 1}, "x" * 500])
@pytest.mark.parametrize("interpreter", ["llm", "full_plan"])
def test_junk_values_never_crash_either_design(desk, junk, interpreter):
    names = ("fee_id", "payment_id", "dispute_id", "amount", "date_text", "months", "outcome", "who_was_right", "kinds", "kind", "email", "phone", "quote")
    pairs = {"waive_fee": "waive_fee", "new_payment": "schedule_payment", "hardship": "apply_hardship_plan", "open_dispute": "raise_dispute",
             "close_dispute": "close_dispute", "request_document": "request_document", "send_statement": "send_statement", "update_contact": "update_contact"}
    n = 0
    for intent, tool in pairs.items():
        for name in names:
            n += 1
            body = {"quote": "Please waive fe_017", name: junk}
            reply = plan({"tool": tool, **body}) if interpreter == "full_plan" else {"requests": [{"intent": intent, **body}], "flags": [], "last4": "2930", "asked_by": "borrower"}
            desk.run(MESSAGE, reply, case_id=f"j_{n}", customer="cu_027", loan="ln_028", interpreter=interpreter)
            assert not (desk.reason(f"j_{n}") or "").startswith("internal_error"), (intent, name, junk)
