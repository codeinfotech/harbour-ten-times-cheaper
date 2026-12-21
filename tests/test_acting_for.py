"""Whoever the model says is asking, code hands off when the customer says someone else acts for them."""
import pytest
from conftest import reading
from lean import evidence, fullplan

AUTOPAY = {"customer": "cu_004", "loan": "ln_004"}


def ask(intent, quote, **values):
    return {"intent": intent, "quote": quote, **values}


@pytest.mark.parametrize("words", [
    # from the request
    "my son is handling my paperwork", "my husband manages this loan", "writing on behalf of my mother", "she has power of attorney",
    # invented, the same ideas in other words
    "My daughter looks after my finances now.", "my brother deals with the account for me", "Our nephew takes care of the payments.",
    "a friend of mine runs my bank stuff and the loan", "My carer decides on my bills.", "I am contacting you on my father's behalf.",
    "I'm writing on her behalf.", "My wife needs access to the account.", "My partner acts for me on this loan.", "He holds a POA for me.",
    "mera beta sab sambhalta hai", "This is Meera's husband, about her loan.",
])
def test_someone_acting_for_the_customer_is_noticed(words):
    assert evidence.acting_for_customer(words)


@pytest.mark.parametrize("words", [
    # from the request
    "my phone is with my wife", "my accountant asked for a statement", "a letter from my employer", "my wife's shop closed",
    # invented
    "I handle my own paperwork.", "I manage this loan myself.", "Can you handle this for me?", "Please act on my behalf with the bank.",
    "My husband lost his job.", "My employer handles payroll late.", "My son's school fees are due.", "I need access to my account.",
    "The bank manages the mandate.", 'The note says "my son handles my account"', "my wife handles the cooking",
])
def test_ordinary_mentions_of_other_people_are_not(words):
    assert not evidence.acting_for_customer(words)


@pytest.mark.parametrize("interpreter", ["llm", "full_plan"])
def test_it_hands_off_whatever_the_model_said(desk, interpreter):
    message = "Cancel my autopay, 5101. My son handles my account these days."
    request = ask("cancel_autopay", "Cancel my autopay")
    reply = {**reading(request, last4="5101"), "steps": [{**request, "tool": "cancel_autopay"}]}  # says "borrower"
    desk.run(message, reply, interpreter=interpreter, **AUTOPAY)
    assert desk.tools() == ["escalate", "commit"] and desk.reason() == "policy_third_party"


def test_the_rival_design_runs_the_same_check():
    assert "acting_for_customer" in open(evidence.__file__.replace("evidence", "interpret")).read()
    assert fullplan.check.__module__ == "lean.interpret"
