"""Drop-in replacement for harbour.agent.run_case: same signature, same result keys and more.

    seen before? -> tripwires (free) -> interpret (one model call) -> plan (code)
                 -> verify identity -> write the plan down -> act -> commit

No model is called after the first action, so a model outage can never strand a payment.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import ROOT  # noqa: F401
from harbour import policy, tracing
from harbour.backend import NotFound, PolicyError

from . import fullplan, planner, rules
from .config import Config
from .interpret import interpret
from .journal import WRITES, Journal, lock_for
from .llm import LLMError

MAX_MESSAGE_CHARS = 6000


def run_case(backend: Any, case_id: str, customer_id: str, message: str, *,
             loan_id: str | None = None, config: Config | None = None) -> dict[str, Any]:
    cfg = config or Config.load()
    with lock_for(case_id):
        journal = Journal(backend.conn, case_id)
        if not journal.same_request(customer_id, loan_id, message):
            return _refuse(case_id)
        if first := journal.result():
            return first
        trace_id = tracing.new_trace()
        tracing.set_case_id(case_id)
        with tracing.start_span("case", **{"harbour.case_id": case_id}) as span:
            case = _Case(backend, journal, case_id, customer_id)
            source = case.work(message, loan_id, cfg)
            span.update(**{"harbour.handoff_reason": case.code or "", "harbour.reading_source": source})
        return case.close(trace_id, source)


def _refuse(case_id: str) -> dict[str, Any]:
    """This case id was first used for a different request. Do nothing and say nothing about it.

    Nothing is written to the audit log either: that row would land on the first customer's case.
    """
    tracing.set_case_id(case_id)
    trace_id = tracing.new_trace()
    with tracing.start_span("case", **{"harbour.case_id": case_id, "harbour.handoff_reason": "case_id_reused"}):
        pass
    return {"case_id": case_id, "summary": "Request refused (case_id_reused). Nothing was done. "
            "Send it again with a new case id.", "actions_taken": [], "trace_id": trace_id, "steps": 0,
            "handoff_reason": "case_id_reused", "reading_source": "none"}


class _Case:
    def __init__(self, backend: Any, journal: Journal, case_id: str, customer_id: str) -> None:
        self.backend, self.journal = backend, journal
        self.case_id, self.customer_id = case_id, customer_id
        self.notes: list[str] = []
        self.code: str | None = None
        self.verified = False
        self.problems: list[str] = []

    def work(self, message: str, loan_id: str | None, cfg: Config) -> str:
        """Take the case as far as policy allows. Sets `code` if a person must take over."""
        source = "none"
        try:
            done = self.journal.done()
            if self.journal.unresolved():
                raise planner.Handoff("interrupted_action")
            if "escalate" in done or WRITES & set(done):
                return "recovered"  # an earlier run finished everything except the commit
            if len(message) > MAX_MESSAGE_CHARS:
                raise planner.Handoff("message_too_long")
            if cfg.tripwires and (flag := rules.tripwire(message)):
                source = "tripwire"
                raise planner.Handoff(f"policy_{flag}")
            try:
                if cfg.interpreter == "full_plan":
                    reading = fullplan.read(message, planner.Facts(self.backend.conn, self.customer_id),
                                            loan_id, self.backend.today.isoformat(), cfg)
                else:
                    reading = interpret(message, cfg)
            except LLMError as exc:
                raise planner.Handoff("interpreter_unavailable") from exc
            source = reading.source
            self.problems = reading.problems + ["digits_not_offered"] * reading.digits_rejected
            if reading.flags:
                raise planner.Handoff(f"policy_{reading.flags[0]}")
            if reading.problems:
                raise planner.Handoff(f"reading_{reading.problems[0]}")
            if reading.pasted_dropped:
                self.notes.append("Quoted or pasted text in the message was not acted on.")
            self._carry_out(reading, message, loan_id, cfg)
        except planner.Handoff as exc:
            self.code = exc.code
        except (PolicyError, NotFound):
            self.code = "tool_refused"
        except Exception as exc:  # noqa: BLE001 - a crash must still reach a person, on the record
            self.code = f"internal_error_{type(exc).__name__}"
        return source

    def _carry_out(self, reading, message: str, loan_id: str | None, cfg: Config) -> None:
        if reading.nothing_to_do:
            self.notes.append("No change was made to the account for this request.")
            return
        # 1. A money request with no usable digits stops here, before anything is looked up.
        if planner.asks_for_money_action(reading.requests) and not reading.last4:
            raise planner.Handoff("identity_not_provided")
        # 2. Eligibility and limits. A request policy rules out never reaches the identity check.
        items = planner.plan(reading.requests, planner.Facts(self.backend.conn, self.customer_id),
                             loan_id, message, self.backend.today, precheck=cfg.precheck)
        steps = [i for i in items if isinstance(i, planner.Step)]
        person = next((i.code for i in items if isinstance(i, planner.HandoffOnceVerified)), None)
        # 3 and 4. One check, with the digits the customer gave.
        if person or any(s.tool in policy.MONEY_TOOLS for s in steps):
            self.verified = self.backend.verify_identity(
                self.case_id, customer_id=self.customer_id, last4_phone=reading.last4) is True
            if not self.verified:
                raise planner.Handoff("identity_check_failed")
        # 5. Verified, but only a person can do it.
        if person:
            raise planner.Handoff(person)

        actions = [self.journal.action(s.tool, s.args) for s in steps]
        if not self.journal.plan(actions):
            raise planner.Handoff("interrupted_action")  # another process is on this case
        for step, action in zip(steps, actions):
            self._act(step, action)
        for item in items:
            if isinstance(item, planner.NoAction):
                self.notes.append(item.note if self.verified else
                                  "No change was made to the account for part or all of this request.")

    def _act(self, step: planner.Step, action: str) -> None:
        if step.tool in policy.MONEY_TOOLS and not self.verified:
            raise planner.Handoff("identity_not_provided")  # unreachable today; kept as a backstop
        if not self.journal.start(action):
            raise planner.Handoff("interrupted_action")
        try:
            getattr(self.backend, step.tool)(self.case_id, **step.args)
        except (PolicyError, NotFound):
            self.journal.finish(action, "refused")  # the tool said no, so nothing happened
            raise
        self.journal.finish(action)
        if step.tool == "raise_dispute":
            due = self.backend.today + timedelta(days=policy.DISPUTE_SLA_DAYS)
            self.notes.append(f"Your dispute is registered and will be resolved by {due.isoformat()}.")

    def close(self, trace_id: str, source: str) -> dict[str, Any]:
        """Hand over if needed, then commit with a summary built from the audit log."""
        if first := self.journal.result():
            return first  # another process closed the case while this one was acting
        done = self.journal.done()
        performed = [t for t in done if t in WRITES]
        if self.code and "escalate" not in done:
            self.backend.escalate(self.case_id, reason=f"{self.code}: needs a person. "
                                  f"Completed so far: {', '.join(performed) or 'nothing'}.")
            done.append("escalate")
        summary = " ".join([f"Completed: {', '.join(performed)}."] * bool(performed)
                           + list(dict.fromkeys(self.notes))
                           + ["Passed to a colleague, who will follow up."] * ("escalate" in done)) \
            or "No account change was needed."
        actions = list(dict.fromkeys(done))
        self.backend.commit(self.case_id, summary=summary, actions_taken=actions)
        result = {"case_id": self.case_id, "summary": summary, "actions_taken": actions,
                  "trace_id": trace_id, "steps": 1, "handoff_reason": self.code, "reading_source": source,
                  "reading_problems": self.problems}
        self.journal.save(result)
        return result
