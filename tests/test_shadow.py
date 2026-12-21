"""Shadow mode: the frozen agent proposes on a copy, staff decide, and the real database is never touched."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from bench import run
from bench.fake_model import FakeModel
from harbour.backend import Backend
from harbour.seed_data import load_seed
from prod import shadow

ROOT = Path(__file__).resolve().parents[1]
IDS = ["c_0001", "c_0032", "c_0062", "c_0134", "c_0166"]


@pytest.fixture
def live_db(tmp_path):
    db = tmp_path / "harbour.db"
    b = Backend(str(db))
    load_seed(b.conn)
    b.close()
    return db


@pytest.fixture
def cases(tmp_path):
    path = tmp_path / "cases.jsonl"
    rows = [c for c in run.load_cases(run.CASE_FILES["public"]) if c["case_id"] in IDS]
    path.write_text("".join(json.dumps(c) + "\n" for c in rows))  # family and goal are in the file: neither reaches the agent
    return path


@pytest.fixture
def stand_in(monkeypatch):
    with FakeModel() as fake:
        monkeypatch.setenv("LLM_BASE_URL", fake.url)
        yield fake


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_proposals_are_recorded_and_nothing_is_applied(tmp_path, live_db, cases, stand_in):
    before = digest(live_db)
    queue = tmp_path / "queue.jsonl"
    rows = shadow.propose(live_db, cases, queue)
    assert digest(live_db) == before                     # the real database was never written
    assert [r["case_id"] for r in rows] == IDS and all(r["decision"] is None for r in rows)
    waive = next(r for r in rows if r["case_id"] == "c_0001")
    assert [p["tool"] for p in waive["proposed"]] == ["verify_identity", "waive_fee"] and waive["money"]
    handed = next(r for r in rows if r["case_id"] == "c_0134")
    assert handed["handoff_reason"] == "identity_check_failed" and not handed["money"]
    assert sum(stand_in.calls.values()) > 0              # the model was really asked


def test_the_agent_never_sees_the_family_or_goal(tmp_path, live_db, cases, stand_in, monkeypatch):
    seen = []
    real = shadow.lean_agent.run_case
    monkeypatch.setattr(shadow.lean_agent, "run_case", lambda *a, **k: seen.append((a[1:], k)) or real(*a, **k))
    shadow.propose(live_db, cases, tmp_path / "q.jsonl")
    for args, kwargs in seen:
        assert len(args) == 3 and set(kwargs) == {"loan_id"}  # case_id, customer_id, message, loan_id only


def test_a_case_is_proposed_once_even_if_propose_runs_again(tmp_path, live_db, cases, stand_in):
    queue = tmp_path / "queue.jsonl"
    shadow.propose(live_db, cases, queue)
    calls = sum(stand_in.calls.values())
    assert len(shadow.propose(live_db, cases, queue)) == 5 and sum(stand_in.calls.values()) == calls


def test_decisions_and_agreement_by_family(tmp_path, live_db, cases, stand_in):
    queue = tmp_path / "queue.jsonl"
    rows = {r["case_id"]: r for r in shadow.propose(live_db, cases, queue)}
    shadow.decide(queue, "c_0001", "reject", "asha", "wrong fee")
    shadow.decide(queue, "c_0166", "approve", "asha")
    shadow.decide(queue, "c_0062", "approve", "ravi")
    rep = shadow.report(queue)
    fee = rep[rows["c_0001"]["family"]]
    assert fee["rejected"] == 1 and fee["rejected_money_actions"] == 1 and fee["agreement"] == 0 and not fee["meets_gate"]
    statement = rep[rows["c_0166"]["family"]]
    assert statement["agreement"] == 1.0 and statement["meets_gate"]
    assert sum(f["pending"] for f in rep.values()) == 2
    shadow.decide(queue, "c_0001", "approve", "lead")    # the last decision stands; every one is kept
    row = next(r for r in shadow.read_queue(queue) if r["case_id"] == "c_0001")
    assert row["decision"] == "approve" and [d["verdict"] for d in row["decisions"]] == ["reject", "approve"]


@pytest.mark.parametrize("args,error", [(("c_9999", "approve", "asha"), KeyError), (("c_0001", "maybe", "asha"), ValueError),
                                        (("c_0001", "approve", " "), ValueError)])
def test_bad_decisions_are_refused(tmp_path, live_db, cases, stand_in, args, error):
    queue = tmp_path / "queue.jsonl"
    shadow.propose(live_db, cases, queue)
    with pytest.raises(error):
        shadow.decide(queue, *args)


def test_the_command_line(tmp_path, live_db, cases, stand_in):
    queue = tmp_path / "queue.jsonl"
    env = {"PATH": "/usr/bin:/bin", "LLM_BASE_URL": stand_in.url, "HARBOUR_TRACE_FILE": str(tmp_path / "t.jsonl")}
    cli = lambda *a: subprocess.run([sys.executable, "-m", "prod.shadow", *a], cwd=ROOT, env=env,  # noqa: E731
                                    capture_output=True, text=True, timeout=120)
    out = cli("propose", "--db", str(live_db), "--cases", str(cases), "--queue", str(queue))
    assert out.returncode == 0 and "5 proposals" in out.stdout and "nothing was applied" in out.stdout, out.stderr
    assert cli("decide", "--queue", str(queue), "c_0166", "approve", "--by", "asha").returncode == 0
    rep = cli("report", "--queue", str(queue))
    assert rep.returncode == 0 and "meets" in rep.stdout and "agreement" in rep.stdout
    assert json.loads(cli("report", "--queue", str(queue), "--json").stdout)
