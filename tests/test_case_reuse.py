"""A case id belongs to one request. Reusing it for another is refused, and says nothing more."""
import json

import pytest
from conftest import reading

MESSAGE = "Please take an extra Rs 6,000 on 10 October. Mobile ends 2760."
REPLY = reading({"intent": "new_payment", "quote": "take an extra Rs 6,000 on 10 October", "amount": 6000,
                 "date_text": "10 October"}, last4="2760")


def snapshot(desk):
    tables = [r["name"] for r in desk.rows("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {t: desk.rows(f"SELECT * FROM {t}") for t in tables}


@pytest.mark.parametrize("change", [
    {"customer": "cu_004"}, {"loan": "ln_004"}, {"loan": None}, {"message": MESSAGE + " Thanks"},
    {"customer": "cu_004", "loan": "ln_004", "message": "Cancel my autopay, 5101"},
])
def test_reused_case_id_is_refused_and_reveals_nothing(desk, change):
    first = desk.run(MESSAGE, REPLY)
    before, calls = snapshot(desk), desk.calls
    sent = {"message": MESSAGE, "customer": "cu_022", "loan": "ln_023", **change}
    out = desk.run(sent.pop("message"), **sent)
    assert out["handoff_reason"] == "case_id_reused" and "case_id_reused" in out["summary"]
    assert snapshot(desk) == before and desk.calls == calls  # no action, no audit row, no model call
    assert out["actions_taken"] == [] and out["trace_id"] != first["trace_id"]
    out.pop("trace_id")
    for secret in ("cu_022", "ln_023", "schedule_payment", "6000", "6,000", first["trace_id"]):
        assert secret not in json.dumps(out)


def test_the_original_request_still_gets_its_result_afterwards(desk):
    first = desk.run(MESSAGE, REPLY)
    desk.run("Something else")
    assert desk.run(MESSAGE) == first


def test_reuse_is_refused_even_if_the_first_run_was_interrupted(desk, monkeypatch):
    class Killed(BaseException):
        pass

    def die(*a, **k):
        raise Killed
    monkeypatch.setattr(desk.backend, "verify_identity", die)
    with pytest.raises(Killed):
        desk.run(MESSAGE, REPLY)
    monkeypatch.undo()
    assert desk.run("Cancel my autopay", customer="cu_004", loan="ln_004")["handoff_reason"] == "case_id_reused"


def test_a_case_with_history_but_no_recorded_request_is_refused(desk):
    # Handled earlier by the shipped agent, say: nothing proves this is the same request.
    desk.backend.commit("t_1", summary="private detail", actions_taken=[])
    out = desk.run(MESSAGE, REPLY)
    assert out["handoff_reason"] == "case_id_reused" and "private" not in json.dumps(out)
