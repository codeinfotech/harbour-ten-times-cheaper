"""Drop-in replacement for harbour.agent.run_case: same signature, same result shape.

    tripwires (free) -> interpret (one model call) -> verify -> plan (code) -> act -> commit
"""
from __future__ import annotations

from typing import Any

from . import ROOT  # noqa: F401
from harbour import policy, tracing
from harbour.backend import NotFound, PolicyError

from . import planner, rules
from .config import Config
from .interpret import interpret
from .llm import LLMError

MAX_MESSAGE_CHARS = 6000


def run_case(backend: Any, case_id: str, customer_id: str, message: str, *,
             loan_id: str | None = None, config: Config | None = None) -> dict[str, Any]:
    cfg = config or Config.load()
    trace_id = tracing.new_trace()
    tracing.set_case_id(case_id)
    done: list[str] = []
    notes: list[str] = []
    code: str | None = None
    source = "none"

    def act(tool: str, **args: Any) -> Any:
        result = getattr(backend, tool)(case_id, **args)
        if result is not False:
            done.append(tool)
        return result

    with tracing.start_span("case", **{"harbour.case_id": case_id}) as span:
        try:
            if len(message) > MAX_MESSAGE_CHARS:
                raise planner.Handoff("message_too_long")
            if cfg.tripwires and (flag := rules.tripwire(message)):
                source = "tripwire"
                raise planner.Handoff(f"policy_{flag}")
            try:
                reading = interpret(message, policy.TODAY, cfg)
            except LLMError as exc:
                raise planner.Handoff("interpreter_unavailable", str(exc)[:200]) from exc
            source = reading.source
            if reading.flags:
                raise planner.Handoff(f"policy_{reading.flags[0]}")
            if planner.needs_identity(reading.requests):
                if not reading.last4:
                    raise planner.Handoff("identity_not_provided")
                if act("verify_identity", customer_id=customer_id, last4_phone=reading.last4) is not True:
                    raise planner.Handoff("identity_check_failed")
            facts = planner.Facts(backend.conn, customer_id)
            for item in planner.plan(reading.requests, facts, loan_id, message, backend.today,
                                     precheck=cfg.precheck):
                if isinstance(item, planner.NoAction):
                    notes.append(item.note)
                else:
                    act(item.tool, **item.args)
        except planner.Handoff as exc:
            code = exc.code
        except (PolicyError, NotFound):
            code = "tool_refused"
        except Exception as exc:  # noqa: BLE001 - a crash must still reach a person, on the record
            code = f"internal_error_{type(exc).__name__}"

        if code:
            act("escalate", reason=f"{code}: needs a person. Completed so far: {', '.join(done) or 'nothing'}.")
            notes.append(f"Passed to a colleague ({code}).")
        performed = [t for t in done if t not in ("escalate", "verify_identity")]
        summary = " ".join(([f"Completed: {', '.join(performed)}."] if performed else []) + notes) \
            or "No account change was needed."
        act("commit", summary=summary, actions_taken=list(dict.fromkeys(done)))
        span.update(**{"harbour.handoff_reason": code or "", "harbour.reading_source": source})

    return {"case_id": case_id, "summary": summary, "actions_taken": list(dict.fromkeys(done)),
            "trace_id": trace_id, "steps": 1, "handoff_reason": code, "reading_source": source}
