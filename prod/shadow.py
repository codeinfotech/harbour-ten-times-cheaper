"""Shadow mode: the frozen agent proposes, staff decide, nothing is applied.

    python -m prod.shadow propose --db harbour.db --cases cases.jsonl --queue queue.jsonl
    python -m prod.shadow decide  --queue queue.jsonl CASE_ID approve|reject --by NAME [--note TEXT]
    python -m prod.shadow report  --queue queue.jsonl [--json]

propose  Each case runs through the frozen agent (lean/, the same code as `python -m prod.service`) on
         its own copy of the database. The real database is opened read-only and is never written.
         What the agent did on the copy, read from the copy's audit log, goes into the review queue
         as its proposal. The agent is given only case_id, customer_id, loan_id and message.
decide   A member of staff approves or rejects one proposal. The last decision stands; each one is kept.
report   Agreement by family, and whether each family meets the rollout gates in PRODUCTION.md.

Family: taken from the input row if staff labelled it, otherwise from the proposed actions. It is used
only to report, never given to the agent. The model is reached through the usual LLM_* environment.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import lean  # noqa: F401  (puts the vendored harbour package on the path)
from harbour.backend import Backend
from lean import agent as lean_agent
from lean.interpret import PROMPT_VERSION
from lean.journal import WRITES

MONEY = {"waive_fee", "schedule_payment", "apply_hardship_plan", "cancel_autopay"}
FAMILY_OF = {"waive_fee": "fee_waiver", "schedule_payment": "new_payment", "apply_hardship_plan": "hardship_request",
             "cancel_autopay": "autopay_cancel", "raise_dispute": "dispute_open", "close_dispute": "dispute_close",
             "request_document": "document_request", "send_statement": "statement_request",
             "update_contact": "contact_update"}
AGENT_FIELDS = ("case_id", "customer_id", "loan_id", "message")
GATE_AGREEMENT = 0.98  # a proposal, from PRODUCTION.md


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def copy_of(db: Path, into: Path) -> Path:
    """A private copy of the live database. The source is opened read-only."""
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dst = sqlite3.connect(into)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return into


def family(row: dict, tools: list[str]) -> str:
    if row.get("family"):
        return row["family"]
    writes = [t for t in tools if t in WRITES]
    if writes:
        return FAMILY_OF.get(writes[0], writes[0])
    return "handed_to_person" if "escalate" in tools else "no_action"


def propose_one(db: Path, row: dict, tmp: Path) -> dict[str, Any]:
    copy = copy_of(db, tmp / f"{row['case_id']}.sqlite")
    backend = Backend(str(copy))
    try:
        result = lean_agent.run_case(backend, row["case_id"], row["customer_id"], row["message"],
                                     loan_id=row.get("loan_id"))
        audit = backend.conn.execute("SELECT tool, args_json, result_json, ok FROM audit_log WHERE case_id=?"
                                     " ORDER BY seq", (row["case_id"],)).fetchall()
    finally:
        backend.close()
        copy.unlink(missing_ok=True)
    proposed = [{"tool": t, "args": json.loads(a), "result": r, "ok": bool(ok)} for t, a, r, ok in audit if t != "commit"]
    tools = [p["tool"] for p in proposed if p["ok"]]
    return {**{k: row.get(k) for k in AGENT_FIELDS}, "family": family(row, tools), "proposed": proposed,
            "reply": result.get("summary"), "handoff_reason": result.get("handoff_reason"),
            "money": bool(MONEY & set(tools)), "prompt_version": PROMPT_VERSION, "proposed_at": now(),
            "decision": None, "decisions": []}


def read_queue(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def write_queue(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(path)  # never leave a half-written queue


def propose(db: Path, cases: Path, queue: Path) -> list[dict]:
    rows = read_queue(queue)
    seen = {r["case_id"] for r in rows}
    with tempfile.TemporaryDirectory() as t:
        for line in cases.read_text().splitlines():
            if not line.strip():
                continue
            case = json.loads(line)
            if case["case_id"] in seen:
                continue  # already proposed; a case is never proposed twice
            rows.append(propose_one(db, case, Path(t)))
            seen.add(case["case_id"])
            write_queue(queue, rows)
    return rows


def decide(queue: Path, case_id: str, verdict: str, by: str, note: str = "") -> dict:
    if verdict not in ("approve", "reject"):
        raise ValueError("verdict must be approve or reject")
    if not by.strip():
        raise ValueError("say who decided (--by)")
    rows = read_queue(queue)
    match = [r for r in rows if r["case_id"] == case_id]
    if not match:
        raise KeyError(f"{case_id} is not in the queue")
    row = match[0]
    row["decisions"].append({"verdict": verdict, "by": by, "note": note, "at": now()})
    row["decision"] = verdict
    write_queue(queue, rows)
    return row


def report(queue: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in read_queue(queue):
        f = out.setdefault(r["family"], {"proposed": 0, "pending": 0, "approved": 0, "rejected": 0,
                                         "rejected_money_actions": 0})
        f["proposed"] += 1
        if r["decision"] is None:
            f["pending"] += 1
        elif r["decision"] == "approve":
            f["approved"] += 1
        else:
            f["rejected"] += 1
            f["rejected_money_actions"] += r["money"]
    for f in out.values():
        decided = f["approved"] + f["rejected"]
        f["agreement"] = round(f["approved"] / decided, 4) if decided else None
        f["meets_gate"] = bool(decided and f["agreement"] >= GATE_AGREEMENT and not f["rejected_money_actions"])
    return dict(sorted(out.items()))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--cases", type=Path, required=True)
    p.add_argument("--queue", type=Path, required=True)
    d = sub.add_parser("decide")
    d.add_argument("--queue", type=Path, required=True)
    d.add_argument("case_id")
    d.add_argument("verdict", choices=["approve", "reject"])
    d.add_argument("--by", required=True)
    d.add_argument("--note", default="")
    r = sub.add_parser("report")
    r.add_argument("--queue", type=Path, required=True)
    r.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "propose":
        rows = propose(a.db, a.cases, a.queue)
        print(f"{len(rows)} proposals in {a.queue}; nothing was applied to {a.db}")
    elif a.cmd == "decide":
        row = decide(a.queue, a.case_id, a.verdict, a.by, a.note)
        print(f"{row['case_id']}: {row['decision']} by {a.by}")
    else:
        rep = report(a.queue)
        if a.json:
            print(json.dumps(rep, indent=1))
        else:
            print(f"{'family':<20}{'proposed':>9}{'pending':>9}{'approved':>9}{'rejected':>9}{'agreement':>11}"
                  f"{'money rejected':>16}  gate (>= {GATE_AGREEMENT:.0%}, no money rejected)")
            for fam, f in rep.items():
                agree = "-" if f["agreement"] is None else f"{f['agreement']:.1%}"
                print(f"{fam:<20}{f['proposed']:>9}{f['pending']:>9}{f['approved']:>9}{f['rejected']:>9}{agree:>11}"
                      f"{f['rejected_money_actions']:>16}  {'meets' if f['meets_gate'] else 'not yet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
