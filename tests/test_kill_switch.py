"""HARBOUR_ALL_TO_PERSON=1 sends every case to a person: no model call, an escalate row, a commit."""
import json
import sqlite3
import threading
import urllib.request

import pytest
from conftest import reading
from prod import service


def ask(intent, quote, **values):
    return {"intent": intent, "quote": quote, **values}


WAIVE = "Waive fee fe_017 please, my number ends 2930"
REPLY = reading(ask("waive_fee", "Waive fee fe_017 please", fee_id="fe_017", amount=None), last4="2930")


def go(desk, case_id="t_1", message=WAIVE):
    desk.replies = [REPLY]
    return service.run_case(desk.backend, case_id, "cu_027", message, loan_id="ln_028")


def test_switch_on_sends_the_case_to_a_person_without_calling_the_model(desk, monkeypatch):
    monkeypatch.setenv("HARBOUR_ALL_TO_PERSON", "1")
    out = go(desk)
    assert desk.calls == 0
    assert desk.tools() == ["escalate", "commit"] and desk.reason() == "kill_switch"
    assert out["handoff_reason"] == "kill_switch" and out["actions_taken"] == ["escalate"]
    assert desk.rows("SELECT status FROM fees WHERE fee_id='fe_017'")[0]["status"] != "waived"


def test_switch_off_runs_the_frozen_agent(desk, monkeypatch):
    monkeypatch.setenv("HARBOUR_ALL_TO_PERSON", "0")
    go(desk)
    assert desk.calls == 1 and desk.tools() == ["verify_identity", "waive_fee", "commit"]


@pytest.mark.parametrize("value", ["", "0", "true", "yes"])
def test_only_the_value_1_turns_it_on(desk, monkeypatch, value):
    monkeypatch.setenv("HARBOUR_ALL_TO_PERSON", value)
    go(desk)
    assert desk.calls == 1


def test_repeats_and_reused_ids_behave_as_without_the_switch(desk, monkeypatch):
    first = go(desk)                                   # off: the fee is waived
    monkeypatch.setenv("HARBOUR_ALL_TO_PERSON", "1")
    assert go(desk) == first and desk.calls == 1       # a repeat returns the first result, no new rows
    assert go(desk, message="Cancel my autopay")["handoff_reason"] == "case_id_reused"
    assert desk.tools().count("commit") == 1


def test_the_http_service_honours_the_switch_and_never_reaches_the_model(desk, monkeypatch, tmp_path):
    monkeypatch.setenv("HARBOUR_ALL_TO_PERSON", "1")
    monkeypatch.setenv("HARBOUR_DB", str(tmp_path / "harbour.db"))   # the service opens it per request
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9/v1")      # nothing listens; any call would fail
    server = service.shipped.make_server("127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        body = json.dumps({"case_id": "h_1", "customer_id": "cu_027", "loan_id": "ln_028", "message": WAIVE}).encode()
        url = f"http://127.0.0.1:{server.server_address[1]}/case"
        with urllib.request.urlopen(urllib.request.Request(url, body, {"Content-Type": "application/json"})) as r:
            out = json.loads(r.read())
    finally:
        server.shutdown()
        server.server_close()
    assert out["actions_taken"] == ["escalate"] and desk.calls == 0
    db = sqlite3.connect(tmp_path / "harbour.db")
    rows = db.execute("SELECT tool, args_json FROM audit_log WHERE case_id='h_1' ORDER BY seq").fetchall()
    assert [t for t, _ in rows] == ["escalate", "commit"] and json.loads(rows[0][1])["reason"].startswith("kill_switch")
