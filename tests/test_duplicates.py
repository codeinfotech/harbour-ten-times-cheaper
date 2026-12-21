"""Fix 2: one request, one payment, however often it is sent and wherever it was interrupted."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest
from conftest import ROOT, Desk, reading
from harbour.backend import Backend
from lean import agent, llm
from lean.config import Config

MESSAGE = "Please take an extra Rs 6,000 on 10 October. Mobile ends 2760."
REPLY = reading({"intent": "new_payment", "quote": "take an extra Rs 6,000 on 10 October", "amount": 6000,
                 "date_text": "10 October", "date": "2026-10-10"}, last4="2760")


class Killed(BaseException):
    """Stands in for the process dying: nothing in the agent may catch it."""


def payments(desk):
    return desk.rows("SELECT * FROM payments WHERE loan_id='ln_023' AND amount=6000 AND due_on='2026-10-10'")


def test_same_case_twice_pays_once_and_returns_the_first_result(desk):
    first = desk.run(MESSAGE, REPLY)
    second = desk.run(MESSAGE)
    assert len(payments(desk)) == 1
    assert second == first
    assert desk.calls == 1 and desk.tools().count("commit") == 1


def test_a_different_case_may_make_the_same_payment(desk):
    desk.run(MESSAGE, REPLY)
    desk.run(MESSAGE, case_id="t_2")
    assert len(payments(desk)) == 2


@pytest.mark.parametrize("dies_at,paid,reason", [
    ("before_payment", 0, "interrupted_action"),
    ("after_payment", 1, "interrupted_action"),  # paid, but the journal could not say so
    ("before_commit", 1, None),                  # known to be finished: only the commit is missing
])
def test_interrupted_payment_is_never_repeated(desk, monkeypatch, dies_at, paid, reason):
    real_pay, real_commit = desk.backend.schedule_payment, desk.backend.commit

    def dying_pay(*args, **kwargs):
        if dies_at == "after_payment":
            real_pay(*args, **kwargs)
        raise Killed

    def dying_commit(*args, **kwargs):
        raise Killed

    if dies_at == "before_commit":
        monkeypatch.setattr(desk.backend, "commit", dying_commit)
    else:
        monkeypatch.setattr(desk.backend, "schedule_payment", dying_pay)
    with pytest.raises(Killed):
        desk.run(MESSAGE, REPLY)
    monkeypatch.setattr(desk.backend, "commit", real_commit)
    monkeypatch.setattr(desk.backend, "schedule_payment", real_pay)

    out = desk.run(MESSAGE)
    assert len(payments(desk)) == paid
    assert desk.reason() == reason
    assert desk.tools(ok=1).count("commit") == 1 and desk.calls == 1
    if dies_at == "before_commit":
        assert "schedule_payment" in out["actions_taken"]
    assert desk.run(MESSAGE) == out and len(payments(desk)) == paid


def test_second_action_never_started_goes_to_a_person(desk, monkeypatch):
    message = "Raise requests for my payslip and bank records"
    reply = reading({"intent": "request_document", "quote": message, "kinds": ["income_proof", "bank_statement"]})
    real, seen = desk.backend.request_document, []

    def second_dies(*args, **kwargs):
        seen.append(1)
        if len(seen) == 2:
            raise Killed
        return real(*args, **kwargs)

    monkeypatch.setattr(desk.backend, "request_document", second_dies)
    with pytest.raises(Killed):
        desk.run(message, reply)
    desk.run(message)
    assert len(seen) == 2 and desk.reason() == "interrupted_action"


def test_handoff_interrupted_before_commit_is_not_reopened(desk, monkeypatch):
    real = desk.backend.commit
    monkeypatch.setattr(desk.backend, "commit", lambda *a, **k: (_ for _ in ()).throw(Killed()))
    with pytest.raises(Killed):
        desk.run(MESSAGE, reading(last4="2760", flags=["vulnerable"]))
    monkeypatch.setattr(desk.backend, "commit", real)
    desk.run(MESSAGE, REPLY)  # a different reading on the retry must not undo the handoff
    assert not payments(desk) and desk.tools(ok=1).count("escalate") == 1


KILL_SCRIPT = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from lean import agent, llm
from lean.config import Config
from harbour.backend import Backend
llm.complete = lambda *a, **k: {"content": sys.argv[3]}
b = Backend(sys.argv[2])
b.commit = lambda *a, **k: os._exit(9)
agent.run_case(b, "t_1", "cu_022", sys.argv[4], loan_id="ln_023", config=Config())
"""


def test_real_process_death_between_payment_and_commit(monkeypatch, tmp_path):
    db = tmp_path / "h.db"
    desk = Desk(monkeypatch, db)
    desk.replies = [REPLY]  # the retry must have a working model, or it hands off by accident
    desk.backend.close()
    env = {**os.environ, "HARBOUR_TRACE_FILE": str(tmp_path / "t.jsonl")}
    proc = subprocess.run([sys.executable, "-c", KILL_SCRIPT, str(ROOT), str(db), json.dumps(REPLY), MESSAGE], env=env, timeout=60)
    assert proc.returncode == 9
    backend = Backend(str(db))
    agent.run_case(backend, "t_1", "cu_022", MESSAGE, loan_id="ln_023", config=Config())
    paid = backend.conn.execute("SELECT COUNT(*) FROM payments WHERE amount=6000 AND due_on='2026-10-10'").fetchone()[0]
    assert paid == 1
    assert [r["tool"] for r in backend.audit_trail("t_1") if r["ok"]].count("commit") == 1


def test_a_repeat_costs_nothing_even_when_nothing_was_changed(desk):
    # Autopay is already off here, so the first run leaves no action behind to recognise it by.
    reply = reading({"intent": "cancel_autopay", "quote": "Cancel my autopay"}, last4="0478")
    first = desk.run("Cancel my autopay, 0478", reply, customer="cu_010", loan="ln_011")
    assert desk.run("Cancel my autopay, 0478", customer="cu_010", loan="ln_011") == first
    assert desk.calls == 1


@pytest.mark.parametrize("same_process", [True, False])
def test_two_requests_at_the_same_moment_pay_once(monkeypatch, tmp_path, same_process):
    db = tmp_path / "h.db"
    desk = Desk(monkeypatch, db)
    desk.replies = [REPLY]
    slow = desk._complete
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (time.sleep(0.3), slow(*a, **k))[1])
    if not same_process:  # separate processes share the database but not the lock
        monkeypatch.setattr(agent, "lock_for", lambda case_id: threading.Lock())
    gate, results = threading.Barrier(2), []

    def send():
        backend = Backend(str(db))  # the service opens one connection per request
        gate.wait()
        results.append(agent.run_case(backend, "t_1", "cu_022", MESSAGE, loan_id="ln_023", config=Config()))
        backend.close()

    threads = [threading.Thread(target=send) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert len(payments(desk)) == 1 and len(results) == 2
    if same_process:  # the second waited, then got the first one's answer
        assert results[0] == results[1] and desk.calls == 1 and desk.reason() is None
