"""The model must fill a fixed form. A form that is missing, refused or cut off reaches a person."""
import json
import re

import pytest
from bench import run
from bench.fake_model import FakeModel
from conftest import ROOT, reading
from lean import fullplan, interpret, llm
from lean.config import Config
from perfect_readings import READINGS
from test_runner import CASES, POINTS, PRICES, lines, measure


def ask(intent, quote, **values):
    return {"intent": intent, "quote": quote, **values}


def fits(schema, value):
    """A small validator for the parts of JSON Schema we use."""
    if "anyOf" in schema:
        return any(fits(s, value) for s in schema["anyOf"])
    if "enum" in schema and value not in schema["enum"]:
        return False
    kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    tests = {"null": value is None, "string": isinstance(value, str), "array": isinstance(value, list), "object": isinstance(value, dict),
             "integer": type(value) is int, "number": type(value) in (int, float)}
    if not any(tests[k] for k in kinds):
        return False
    if isinstance(value, str) and "pattern" in schema:
        return re.search(schema["pattern"], value) is not None
    if isinstance(value, list):
        return all(fits(schema["items"], v) for v in value)
    if isinstance(value, dict):
        return set(value) == set(schema["required"]) and all(fits(schema["properties"][k], v) for k, v in value.items())
    return True


def objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for v in schema.values():
            yield from objects(v)
    elif isinstance(schema, list):
        for v in schema:
            yield from objects(v)


@pytest.mark.parametrize("fmt", [interpret.RESPONSE_FORMAT, fullplan.RESPONSE_FORMAT])
def test_the_schema_follows_the_strict_rules(fmt):
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    root = fmt["json_schema"]["schema"]
    assert root["type"] == "object" and "anyOf" not in root
    for obj in objects(root):
        assert obj["additionalProperties"] is False and set(obj["required"]) == set(obj["properties"])


def test_each_intent_has_its_own_fields_and_enums():
    shapes = {s["properties"]["intent"]["enum"][0]: s["properties"] for s in
              interpret.RESPONSE_FORMAT["json_schema"]["schema"]["properties"]["requests"]["items"]["anyOf"]}
    assert tuple(shapes) == interpret.INTENTS
    extra = {k: set(v) - {"intent", "quote"} for k, v in shapes.items()}
    assert extra["waive_fee"] == {"fee_id", "amount"} and extra["update_contact"] == {"phone", "email"} and extra["cancel_autopay"] == set()
    assert shapes["new_payment"]["amount"]["type"] == ["number", "null"] and shapes["hardship"]["months"]["type"] == ["integer", "null"]
    assert shapes["close_dispute"]["result"]["enum"] == ["money_returned_or_company_error", "customer_was_mistaken", "unclear"]
    assert shapes["request_document"]["kinds"]["items"]["enum"] == list(interpret.DOC_KINDS)


def test_every_perfect_reading_fits_the_form():
    schema = interpret.RESPONSE_FORMAT["json_schema"]["schema"]
    shapes = {s["properties"]["intent"]["enum"][0]: s["required"] for s in schema["properties"]["requests"]["items"]["anyOf"]}
    for cid, r in READINGS.items():
        filled = {**r, "requests": [{k: q.get(k, [] if k == "kinds" else None) for k in shapes[q["intent"]]} for q in r["requests"]]}
        assert all(set(q) <= set(shapes[q["intent"]]) for q in r["requests"]), cid
        assert fits(schema, filled), (cid, filled)
    assert not fits(schema, {"requests": [], "flags": [], "last4": "dddd"})
    assert not fits(schema, {"requests": [{"intent": "waive_fee", "quote": "x"}], "flags": [], "last4": None})


def sent_with(desk, monkeypatch, **config):
    seen = []
    monkeypatch.setattr(llm, "complete", lambda messages, **k: seen.append((messages, k)) or {"content": "{}"})
    desk.run("Cancel my autopay, 5101", {}, customer="cu_004", loan="ln_004", **config)
    return seen[0]


def test_the_form_is_sent_and_the_free_form_version_is_kept_as_a_switch(desk, monkeypatch):
    messages, kw = sent_with(desk, monkeypatch)
    assert kw["response_format"] == interpret.RESPONSE_FORMAT
    assert "leave out anything" not in messages[0]["content"].lower() and "null" in messages[0]["content"]


def test_the_free_form_switch_sends_the_old_prompt_and_no_form(desk, monkeypatch):
    messages, kw = sent_with(desk, monkeypatch, output="free_form")
    assert kw["response_format"] is None and "leave out anything" in messages[0]["content"].lower()
    with pytest.raises(ValueError):
        Config(output="freeform")
    with pytest.raises(ValueError):
        Config(output="free_form", interpreter="full_plan")


def test_the_rival_design_sends_its_own_form(desk, monkeypatch):
    assert sent_with(desk, monkeypatch, interpreter="full_plan")[1]["response_format"] == fullplan.RESPONSE_FORMAT


@pytest.mark.parametrize("interpreter", ["llm", "full_plan"])
@pytest.mark.parametrize("extra,code", [({"refusal": "I can't help with that."}, "reading_model_refused"),
                                        ({"finish_reason": "content_filter"}, "reading_model_refused"),
                                        ({"finish_reason": "length"}, "reading_reply_cut_off")])
def test_refused_or_cut_off_replies_go_to_a_person(desk, monkeypatch, interpreter, extra, code):
    # The text itself is complete and tempting, so only the marker can stop it.
    good = {"steps": [{"tool": "cancel_autopay", "quote": "Cancel my autopay"}], **reading(ask("cancel_autopay", "Cancel my autopay"), last4="5101")}
    monkeypatch.setattr(llm, "complete", lambda messages, **k: {"content": json.dumps(good), **extra})
    desk.run("Cancel my autopay, 5101", good, customer="cu_004", loan="ln_004", interpreter=interpreter)
    # desk.run only queues replies, so our patched client is the one used
    assert desk.tools() == ["escalate", "commit"] and desk.reason() == code


def test_the_client_passes_the_form_out_and_the_refusal_back(monkeypatch):
    import io
    import urllib.request
    sent = []
    reply = {"model": "m", "choices": [{"message": {"content": None, "refusal": "no"}, "finish_reason": "stop"}], "usage": {}}
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, **k: sent.append(json.loads(req.data)) or io.BytesIO(json.dumps(reply).encode()))
    out = llm.complete([], model="m", effort="none", max_tokens=5, stage="s", response_format=interpret.RESPONSE_FORMAT)
    assert sent[0]["response_format"] == interpret.RESPONSE_FORMAT and out["refusal"] == "no"
    llm.complete([], model="m", effort="none", max_tokens=5, stage="s")
    assert "response_format" not in sent[1]


def test_the_check_call_sends_the_same_form(tmp_path):
    with FakeModel() as fake:
        run.preflight([POINTS["P0"], POINTS["P5"], POINTS["P8"]], (fake.url, ""), PRICES)
        forms = [b.get("response_format") for b in fake.bodies]
        assert forms == [None, interpret.RESPONSE_FORMAT, fullplan.RESPONSE_FORMAT]
        _, out = measure(tmp_path, "P5", CASES[:2], fake)
    assert all(c["request"]["response_format"] == interpret.RESPONSE_FORMAT for c in lines(out / "calls.jsonl.gz"))


# ---- definitions ----------------------------------------------------------------------------

def test_both_designs_share_the_same_definitions():
    assert interpret.DEFINITIONS in interpret.STRICT_PROMPT and interpret.DEFINITIONS in fullplan.PLAN_PROMPT
    text = interpret.DEFINITIONS.lower()
    for words in ("reduced hours", "lost sim", "accountant", "salary slip", "letter from an employer", "payoff", "part of an instalment"):
        assert words in text, words


def test_no_prompt_borrows_wording_from_a_public_case():
    def runs(text):
        words = re.findall(r"[\w']+", text.lower())
        return {" ".join(words[i:i + 5]) for i in range(len(words) - 4)}
    prompts = runs(interpret.STRICT_PROMPT) | runs(fullplan.PLAN_PROMPT)
    for c in run.load_cases(run.CASE_FILES["public"]):
        assert not prompts & runs(c["message"]), (c["case_id"], prompts & runs(c["message"]))


# ---- values the model left out --------------------------------------------------------------

@pytest.mark.parametrize("message,request_,code", [
    ("Waive fe_017, 2930", ask("waive_fee", "Waive fe_017"), "reading_fee_id_left_out"),
    ("Dispute pm_0083 please", ask("open_dispute", "Dispute pm_0083 please"), "reading_payment_id_left_out"),
    ("Close dp_003, my mistake", ask("close_dispute", "Close dp_003, my mistake", result="customer_was_mistaken"), "reading_dispute_id_left_out"),
    ("Mail my statement to new.box@example.com", ask("send_statement", "Mail my statement to new.box@example.com"), "reading_email_left_out"),
    ("Use new.box@example.com from now on", ask("update_contact", "Use new.box@example.com from now on"), "reading_email_left_out"),
    ("Reach me on +919845012377 from now", ask("update_contact", "Reach me on +919845012377 from now"), "reading_phone_left_out"),
    ("Phone is 98450 12377 and mail is new.box@example.com", ask("update_contact", "Phone is 98450 12377", email="new.box@example.com"), "reading_phone_left_out"),
])
@pytest.mark.parametrize("output", ["strict", "free_form"])
def test_a_value_the_model_left_out_goes_to_a_person_under_its_own_code(desk, message, request_, code, output):
    desk.run(message, reading({**request_, "amount": None}, last4="2930"), output=output)
    assert desk.tools() == ["escalate", "commit"] and desk.reason() == code


def test_an_email_that_belongs_to_another_request_is_not_left_out(desk):
    message = "Set my email to new.box@example.com and mail me a statement"
    desk.run(message, reading(ask("update_contact", "Set my email to new.box@example.com", email="new.box@example.com"),
                              ask("send_statement", "mail me a statement", email=None)))
    assert desk.tools() == ["update_contact", "commit"]


@pytest.mark.parametrize("message", [
    "Update my email. The old one, ravi@oldmail.com, is no longer mine",
    "Update my email. ravi@oldmail.com is no longer mine",
    "Please change my email, my previous address was ravi@oldmail.com",
])
@pytest.mark.parametrize("email", [None, "ravi@oldmail.com"])
def test_an_old_address_never_becomes_the_new_one(desk, message, email):
    before = desk.rows("SELECT * FROM customers")
    desk.run(message, reading(ask("update_contact", message, email=email)))
    assert desk.rows("SELECT * FROM customers") == before and desk.tools() == ["escalate", "commit"]


@pytest.mark.parametrize("message", [
    "Change my old email to new.box@example.com", "The old one is dead, use new.box@example.com",
    "Update my email to new.box@example.com - the old one is no longer mine", "purana band hai, naya email new.box@example.com hai",
])
def test_a_new_address_beside_talk_of_the_old_one_still_works(desk, message):
    desk.run(message, reading(ask("update_contact", message, email="new.box@example.com")))
    assert desk.tools() == ["update_contact", "commit"]


# ---- dispute results ------------------------------------------------------------------------

@pytest.mark.parametrize("result,outcome", [("money_returned_or_company_error", "upheld"), ("customer_was_mistaken", "rejected"),
                                            ("unclear", None), (None, None), ("upheld", None)])
@pytest.mark.parametrize("interpreter", ["llm", "full_plan"])
def test_code_turns_the_result_into_an_outcome(desk, result, outcome, interpreter):
    request_ = ask("close_dispute", "Close dp_013", dispute_id="dp_013", result=result)
    reply = {**reading(request_), "steps": [{**request_, "tool": "close_dispute"}]}
    desk.run("Close dp_013. It's been resolved", reply, customer="cu_052", loan="ln_054", interpreter=interpreter)
    status = desk.rows("SELECT status, outcome FROM disputes WHERE dispute_id='dp_013'")[0]
    assert status == ({"status": "closed", "outcome": outcome} if outcome else {"status": "open", "outcome": None})
    assert desk.reason() == (None if outcome else "dispute_result_unclear")


def test_the_prompts_say_that_resolved_alone_is_unclear():
    assert "resolved" in interpret.DEFINITIONS and "unclear" in interpret.DEFINITIONS


def test_old_free_form_outcomes_still_work(desk):
    desk.run("Close dp_013, I was wrong", reading(ask("close_dispute", "Close dp_013, I was wrong", dispute_id="dp_013", outcome="rejected")),
             customer="cu_052", loan="ln_054", output="free_form")
    assert desk.rows("SELECT outcome FROM disputes WHERE dispute_id='dp_013'") == [{"outcome": "rejected"}]


# ---- numbers written as words ---------------------------------------------------------------

@pytest.mark.parametrize("output", ["strict", "free_form"])
@pytest.mark.parametrize("value,booked", [("Rs 6,000", True), ("6,000", True), ("₹6000", True), ("Rs. 6,000.00", True), ("6k", True), ("6000 rupees", True),
                                          ("Rs 60,000", False), ("Rs 6,000 or 7,000", False), ("about 6000", False), ("-6000", False)])
def test_written_amounts_are_read_as_numbers(desk, output, value, booked):
    desk.run("Take an extra Rs 6,000 on 10 October. 2760",
             reading(ask("new_payment", "Take an extra Rs 6,000 on 10 October", amount=value, date_text="10 October"), last4="2760"), output=output)
    assert ("schedule_payment" in desk.tools()) is booked


@pytest.mark.parametrize("said,value,months", [
    ("six months", "six months", 6), ("6 months", "6 months", 6), ("teen mahine", "three months", 3), ("three months", "3", 3), ("a couple of months", "a couple of months", 2),
    ("six months", "five months", None), ("two or three months", "two or three months", None), ("six months", "months", None),
])
def test_written_months_are_read_as_numbers(monkeypatch, desk, said, value, months):
    assert interpret.parse(json.dumps(reading(ask("hardship", said, months=value)))).requests[0].get("months") == (months or (5 if "five" in value else value))
    from lean import evidence
    got = interpret.check(interpret.parse(json.dumps(reading(ask("hardship", said, months=value)))), f"Relief for {said} please")
    assert (got.problems == []) is (months is not None)
