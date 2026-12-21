"""Remember what a case has done, so a repeat or a crash can never do it twice.

The plan is written down before the first action. Each action is marked started, then finished.
After a crash that record, with the backend's audit log, says which of three things is true:
nothing happened, it all happened, or we cannot be sure. "Cannot be sure" goes to a person.

Limit: the payment and this journal are separate commits in the original backend, so a crash
between them is reported as unknown, not resolved. A real guarantee needs the payment system to
accept an idempotency key.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from typing import Any

_LOCKS = [threading.Lock() for _ in range(256)]
WRITES = {"schedule_payment", "waive_fee", "apply_hardship_plan", "cancel_autopay", "raise_dispute",
          "close_dispute", "request_document", "send_statement", "update_contact"}


def lock_for(case_id: str) -> threading.Lock:
    """Two copies of a request in this process queue up; the second then finds the first's result."""
    return _LOCKS[hash(case_id) % len(_LOCKS)]


class Journal:
    def __init__(self, conn: sqlite3.Connection, case_id: str) -> None:
        self.conn, self.case_id = conn, case_id
        conn.execute("CREATE TABLE IF NOT EXISTS case_action (case_id TEXT, action TEXT, state TEXT,"
                     " PRIMARY KEY (case_id, action))")
        conn.execute("CREATE TABLE IF NOT EXISTS case_result (case_id TEXT PRIMARY KEY, body TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS case_request (case_id TEXT PRIMARY KEY, fingerprint TEXT)")
        conn.commit()

    def same_request(self, customer_id: str, loan_id: str | None, message: str) -> bool:
        """Bind this case id to its first request. False if it already belongs to another one."""
        mine = hashlib.sha256(json.dumps([customer_id, loan_id, message]).encode()).hexdigest()
        with self.conn:
            self.conn.execute(  # a case with history but no fingerprint is never claimed
                "INSERT OR IGNORE INTO case_request SELECT ?1, ?2 WHERE NOT EXISTS"
                " (SELECT 1 FROM audit_log WHERE case_id=?1)", (self.case_id, mine))
        row = self.conn.execute("SELECT fingerprint FROM case_request WHERE case_id=?",
                                (self.case_id,)).fetchone()
        return row is not None and row[0] == mine

    @staticmethod
    def action(tool: str, args: dict[str, Any]) -> str:
        return json.dumps([tool, args], sort_keys=True)

    def plan(self, actions: list[str]) -> bool:
        """Record every action, all or none. False if another run of this case got there first."""
        try:
            with self.conn:
                self.conn.executemany("INSERT INTO case_action VALUES (?,?,'planned')",
                                      [(self.case_id, a) for a in actions])
            return True
        except sqlite3.IntegrityError:
            return False

    def start(self, action: str) -> bool:
        """Claim one action. Only a single caller can ever move it out of 'planned'."""
        with self.conn:
            return self.conn.execute("UPDATE case_action SET state='started' WHERE case_id=? AND action=?"
                                     " AND state='planned'", (self.case_id, action)).rowcount == 1

    def finish(self, action: str, state: str = "finished") -> None:
        with self.conn:
            self.conn.execute("UPDATE case_action SET state=? WHERE case_id=? AND action=?",
                              (state, self.case_id, action))

    def unresolved(self) -> bool:
        return self.conn.execute("SELECT 1 FROM case_action WHERE case_id=? AND state IN"
                                 " ('planned','started')", (self.case_id,)).fetchone() is not None

    def done(self) -> list[str]:
        """Tools that succeeded for this case, in order, from the backend's own audit log."""
        rows = self.conn.execute("SELECT tool FROM audit_log WHERE case_id=? AND ok=1 AND"
                                 " result_json<>'false' AND tool<>'commit' ORDER BY seq", (self.case_id,))
        return [r[0] for r in rows]

    def result(self) -> dict | None:
        """The first result, if this case has already been committed."""
        row = self.conn.execute("SELECT body FROM case_result WHERE case_id=?", (self.case_id,)).fetchone()
        if row:
            return json.loads(row[0])
        row = self.conn.execute("SELECT result_json FROM audit_log WHERE case_id=? AND tool='commit' AND ok=1"
                                " ORDER BY seq LIMIT 1", (self.case_id,)).fetchone()
        if not row:
            return None
        body = json.loads(row[0])  # died after the commit but before the result was saved
        return {"case_id": self.case_id, "summary": body["summary"], "actions_taken": body["actions_taken"]}

    def save(self, result: dict) -> None:
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO case_result VALUES (?,?)", (self.case_id, json.dumps(result)))
