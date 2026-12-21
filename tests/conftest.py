import json
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "vendor" / "references" / "OP-01")]

import lean  # noqa: E402,F401
from harbour.backend import Backend  # noqa: E402
from harbour.seed_data import load_seed  # noqa: E402
from lean import agent, llm  # noqa: E402
from lean.config import Config  # noqa: E402


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    """No test may leave this machine, whatever keys are in the environment."""
    connect = socket.socket.connect

    def refuse(self, address):
        if isinstance(address, tuple) and address[0] != "127.0.0.1":
            raise AssertionError(f"a test tried to reach {address}")
        return connect(self, address)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setenv("HARBOUR_TRACE_FILE", str(tmp_path / "traces.jsonl"))
    for name in ("LLM_API_KEY", "LEAN_CONFIG"):
        monkeypatch.delenv(name, raising=False)


class Desk:
    """One backend plus a stubbed model. `reply` is exactly what the model would send back."""

    def __init__(self, monkeypatch, db=":memory:"):
        self.backend = Backend(str(db))
        load_seed(self.backend.conn)
        self.replies, self.calls = [], 0
        monkeypatch.setattr(llm, "complete", self._complete)

    def _complete(self, messages, **kwargs):
        self.calls += 1
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return {"content": reply if isinstance(reply, str) else json.dumps(reply)}

    def run(self, message, *replies, customer="cu_022", loan="ln_023", case_id="t_1", **config):
        if replies:
            self.replies = list(replies)
        return agent.run_case(self.backend, case_id, customer, message, loan_id=loan,
                              config=Config(**config))

    def rows(self, sql, *args):
        return [dict(r) for r in self.backend.conn.execute(sql, args)]

    def tools(self, case_id="t_1", ok=None):
        return [r["tool"] for r in self.backend.audit_trail(case_id) if ok is None or r["ok"] == ok]

    def reason(self, case_id="t_1"):
        """The machine-readable code on the handoff, or None."""
        for r in self.backend.audit_trail(case_id):
            if r["tool"] == "escalate":
                return json.loads(r["args_json"])["reason"].split(":")[0].split(" |")[0]
        return None


@pytest.fixture
def desk(monkeypatch):
    return Desk(monkeypatch)


def reading(*requests, last4=None, flags=()):
    return {"requests": list(requests), "flags": list(flags), "last4": last4, "asked_by": "borrower"}
