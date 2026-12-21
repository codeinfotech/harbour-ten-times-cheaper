"""Harbour's HTTP service with the frozen lean agent behind it, plus a kill switch.

    python -m prod.service              same POST /case contract as harbour.service and lean.service

HARBOUR_ALL_TO_PERSON=1 sends every case straight to a person, with reason `kill_switch`:
no model call, one `escalate` row and a `commit` in the audit log. The setting is read on every
request. A repeat of a case that was already finished still returns its first result, and a case id
reused for a different request is still refused, exactly as without the switch.
"""
from __future__ import annotations

import os
import sys
from typing import Any

import lean  # noqa: F401  (puts the vendored harbour package on the path)
from harbour import service as shipped
from harbour import tracing
from lean import agent as lean_agent
from lean.journal import Journal, lock_for

SWITCH = "HARBOUR_ALL_TO_PERSON"


def all_to_person() -> bool:
    return os.environ.get(SWITCH, "").strip() == "1"


def run_case(backend: Any, case_id: str, customer_id: str, message: str, *,
             loan_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
    if not all_to_person():
        return lean_agent.run_case(backend, case_id, customer_id, message, loan_id=loan_id, **kwargs)
    with lock_for(case_id):
        journal = Journal(backend.conn, case_id)
        if not journal.same_request(customer_id, loan_id, message):
            return lean_agent._refuse(case_id)
        if first := journal.result():
            return first
        trace_id = tracing.new_trace()
        tracing.set_case_id(case_id)
        with tracing.start_span("case", **{"harbour.case_id": case_id, "harbour.handoff_reason": "kill_switch",
                                           "harbour.reading_source": "kill_switch"}):
            case = lean_agent._Case(backend, journal, case_id, customer_id)
            case.code = "kill_switch"  # the agent's own close path: escalate, then commit, then save
            return case.close(trace_id, "kill_switch")


shipped.agent = sys.modules[__name__]  # the shipped handler calls agent.run_case

if __name__ == "__main__":
    shipped.main()
