"""Run one case in its own process on its own fresh database.

stdin: {agent, db, case: {case_id, customer_id, loan_id, message}}. The goal, family and
difficulty are never passed in, so the agent cannot see them.
"""
from __future__ import annotations

import json
import sys
import time


def main() -> None:
    job = json.load(sys.stdin)
    import lean  # noqa: F401
    from harbour.backend import Backend
    from harbour.seed_data import load_seed
    if job["agent"] == "shipped":
        from harbour.agent import run_case
    elif job["agent"] == "loop":
        from bench.loop import run_case
    else:
        from lean.agent import run_case

    backend = Backend(job["db"])
    load_seed(backend.conn)
    case, error, result = job["case"], None, {}
    started = time.perf_counter()
    try:
        result = run_case(backend, case["case_id"], case["customer_id"], case["message"],
                          loan_id=case.get("loan_id"))
    except Exception as exc:  # noqa: BLE001 - a crash is a failed case, not a missing one
        error = f"{type(exc).__name__}: {exc}"[:300]
    latency = time.perf_counter() - started
    backend.close()
    print(json.dumps({"latency_s": round(latency, 4), "error": error,
                      "handoff_reason": result.get("handoff_reason"),
                      "reading_source": result.get("reading_source"),
                      "reading_problems": result.get("reading_problems") or []}))


if __name__ == "__main__":
    main()
