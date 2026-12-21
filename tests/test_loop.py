"""The ablation loop must differ from the shipped agent only where it says it does."""
import json

import pytest
from bench import loop
from conftest import Desk
from harbour import agent as shipped
from harbour import llm as shipped_llm
from lean import llm as lean_llm

CLEAN = "I'd like to turn off autopay. Registered mobile ends 3325."          # no refused tool
REFUSED = "Please waive fee fe_010. Registered mobile ends 3325."              # over the limit


@pytest.fixture(autouse=True)
def restore(monkeypatch):
    for name in ("LOOP_RESTART", "LOOP_COMPACT", "LOOP_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_FAKE", "1")
    monkeypatch.setattr(shipped, "build_system_prompt", shipped.build_system_prompt)
    monkeypatch.setattr(shipped_llm, "complete", shipped_llm.complete)


def trail(monkeypatch, run, message):
    desk = Desk(monkeypatch)
    run(desk.backend, "t_1", "cu_012", message, loan_id="ln_013")
    return [(r["tool"], r["args_json"], r["ok"]) for r in desk.backend.audit_trail("t_1")]


@pytest.mark.parametrize("message", [CLEAN, REFUSED])
def test_with_no_switches_it_is_the_shipped_agent(monkeypatch, message):
    assert trail(monkeypatch, loop.run_case, message) == trail(monkeypatch, shipped.run_case, message)


def test_without_restarts_it_matches_until_a_tool_refuses(monkeypatch):
    want, refused = trail(monkeypatch, shipped.run_case, CLEAN), trail(monkeypatch, shipped.run_case, REFUSED)
    monkeypatch.setenv("LOOP_RESTART", "0")
    assert [t[:1] + t[2:] for t in trail(monkeypatch, loop.run_case, CLEAN)] == [t[:1] + t[2:] for t in want]
    assert len(trail(monkeypatch, loop.run_case, REFUSED)) < len(refused)


@pytest.mark.parametrize("restart", ["0", "1"])
@pytest.mark.parametrize("effort", ["none", None])
def test_reasoning_effort_is_sent_only_when_asked(monkeypatch, restart, effort):
    sent = []
    done = json.dumps({"tool": "commit", "args": {"summary": "s", "actions_taken": []}})
    monkeypatch.setattr(lean_llm, "complete", lambda messages, **kw: sent.append(kw) or {"content": done})
    monkeypatch.setenv("LOOP_RESTART", restart)
    monkeypatch.setenv("LLM_MODEL", "m")
    if effort:
        monkeypatch.setenv("LOOP_EFFORT", effort)
    backend = Desk.__new__(Desk)
    from harbour.backend import Backend
    from harbour.seed_data import load_seed
    backend = Backend(":memory:")
    load_seed(backend.conn)
    loop.run_case(backend, "t_1", "cu_012", CLEAN, loan_id="ln_013")
    assert [k["effort"] for k in sent] == (["none"] if effort else [])
    assert all(k["max_tokens"] == 800 and k["model"] == "m" for k in sent)
