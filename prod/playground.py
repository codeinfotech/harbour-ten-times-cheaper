"""A local playground: type a customer message and see what the frozen agent does, step by step.

    LLM_API_KEY=... python -m prod.playground            then open http://127.0.0.1:8090

It runs the frozen agent through `prod.service.run_case`, the function the service runs, so the kill
switch is the real one. Every model call goes through the metering gateway (bench/gateway.py). Nothing
here re-runs the pipeline: each step on the page is read from what the run left behind:
  - the agent's own result and trace spans (tripwire, handoff reason, failed checks)
  - the gateway's call record (the exact prompt, the raw reply, tokens, cost)
  - the case's journal (planned actions) and the audit log (tools called, results)
  - the account's rows before and after
The agent reports only the evidence checks that FAILED; which checks passed is not exposed without
changing lean/, and the page says so.

Safety: listens on 127.0.0.1 only and refuses other Host headers. Session spend stops at $0.50. The key
is read from LLM_API_KEY, passed only to the gateway, and never shown, logged or saved. Everything
saved goes under /tmp/playground/<session>/.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import lean  # noqa: F401  (puts the vendored harbour package on the path)
from bench.gateway import Gateway, load_prices
from harbour.backend import Backend
from harbour.seed_data import load_seed
from lean.config import Config

from prod import service

ROOT = Path(__file__).resolve().parents[1]
POINTS = {p["id"]: p for p in json.loads((ROOT / "bench" / "configs.json").read_text())}
CHOICES = ("P5", "P4", "P6")
OLD_MODEL = POINTS["P0"]["env"]["LLM_MODEL"]
SPEND_CAP_USD = 0.50
CASE_ID = re.compile(r"[\w.-]{1,64}")
ACCOUNT_TABLES = ("customers", "loans", "fees", "payments", "disputes", "documents")


def seed_db(path: Path) -> Path:
    b = Backend(str(path))
    load_seed(b.conn)
    b.close()
    return path


def copy_db(src: Path, dst: Path) -> Path:
    a, b = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    return dst


def account(db: Path, customer_id: str) -> dict[str, list[dict]]:
    """Every row that belongs to this customer, by table."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        loans = [r[0] for r in conn.execute("SELECT loan_id FROM loans WHERE customer_id=?", (customer_id,))]
        marks = ",".join("?" * len(loans)) or "''"
        queries = {"customers": ("SELECT * FROM customers WHERE customer_id=?", (customer_id,)),
                   "loans": ("SELECT * FROM loans WHERE customer_id=?", (customer_id,)),
                   "documents": ("SELECT * FROM documents WHERE customer_id=?", (customer_id,)),
                   "fees": (f"SELECT * FROM fees WHERE loan_id IN ({marks})", loans),
                   "payments": (f"SELECT * FROM payments WHERE loan_id IN ({marks})", loans),
                   "disputes": (f"SELECT * FROM disputes WHERE loan_id IN ({marks})", loans)}
        return {t: [dict(r) for r in conn.execute(q, a)] for t, (q, a) in queries.items()}
    finally:
        conn.close()


def diff(before: dict, after: dict) -> list[dict]:
    """Rows added, removed or changed, with the fields that changed."""
    out = []
    for table in ACCOUNT_TABLES:
        key = next(iter(before[table][0] if before[table] else after[table][0] if after[table] else {"id": 0}))
        old = {r[key]: r for r in before[table]}
        new = {r[key]: r for r in after[table]}
        for k in sorted(set(old) | set(new), key=str):
            if k not in old:
                out.append({"table": table, "id": k, "change": "added", "fields": new[k]})
            elif k not in new:
                out.append({"table": table, "id": k, "change": "removed", "fields": old[k]})
            elif old[k] != new[k]:
                out.append({"table": table, "id": k, "change": "changed",
                            "fields": {f: [old[k][f], new[k][f]] for f in new[k] if old[k].get(f) != new[k][f]}})
    return out


def customers() -> list[dict]:
    """The synthetic seed customers, with what is needed to write a realistic message."""
    b = Backend(":memory:")
    load_seed(b.conn)
    conn = b.conn
    conn.row_factory = sqlite3.Row
    out = []
    for c in conn.execute("SELECT * FROM customers ORDER BY customer_id"):
        loans = []
        for loan in conn.execute("SELECT * FROM loans WHERE customer_id=? ORDER BY loan_id", (c["customer_id"],)):
            lid = loan["loan_id"]
            loans.append({**dict(loan),
                          "fees": [dict(r) for r in conn.execute("SELECT fee_id, kind, amount, status, applied_on FROM fees"
                                                                  " WHERE loan_id=? ORDER BY applied_on", (lid,))],
                          "payments": [dict(r) for r in conn.execute("SELECT payment_id, amount, due_on, paid_on, status"
                                                                      " FROM payments WHERE loan_id=? ORDER BY due_on DESC"
                                                                      " LIMIT 5", (lid,))],
                          "open_disputes": [dict(r) for r in conn.execute("SELECT dispute_id, payment_id, reason, opened_on"
                                                                           " FROM disputes WHERE loan_id=? AND status='open'",
                                                                           (lid,))]})
        out.append({"customer_id": c["customer_id"], "name": c["name"], "phone_last4": (c["phone"] or "")[-4:],
                    "email": c["email"], "verified": c["verified"], "loans": loans})
    b.close()
    return out


class Playground:
    def __init__(self, out: Path, upstream: str, api_key: str, cap: float = SPEND_CAP_USD) -> None:
        self.out = out
        (out / "cases").mkdir(parents=True, exist_ok=True)
        self.gateway = Gateway(out, load_prices(ROOT / "bench" / "prices.json"), upstream, api_key, limit=cap)
        self.cap, self.n, self.history = cap, 0, []
        self.state_db = seed_db(out / "state.db")
        self.lock = threading.Lock()  # one message at a time: the agent reads its settings from the environment

    @property
    def spend(self) -> float:
        return self.gateway.spend

    def left(self) -> float:
        return max(0.0, self.cap - self.spend)

    def close(self) -> None:
        self.gateway.close()

    # ---- one message -----------------------------------------------------------------------------

    def send(self, message: str, customer_id: str, loan_id: str | None, point: str = "P5", keep: bool = False,
             kill: bool = False, case_id: str = "", old_too: bool = False) -> dict:
        if point not in CHOICES:
            raise ValueError(f"point must be one of {CHOICES}")
        if not message.strip() or len(message) > 6000:
            raise ValueError("write a message of up to 6,000 characters")
        if case_id and not CASE_ID.fullmatch(case_id):
            raise ValueError("a case id may use letters, digits, '_', '.' and '-' only")
        with self.lock:
            if self.spend >= self.cap or self.gateway.stopped:
                why = (f"Session spend cap of ${self.cap:.2f} reached." if self.spend >= self.cap
                       else f"The provider refused a call, so this session stopped: {self.gateway.stopped}")
                return {"refused": why, "spend": self.spend, "left": self.left()}
            self.n += 1
            n = self.n
            notes = []
            if case_id and not keep:
                keep = True
                notes.append("A reused case id only means something against the same database, so this message"
                             " used the kept database.")
            case_id = case_id or f"pg_{n}"
            db = self.state_db if keep else seed_db(self.out / "cases" / f"{n}.sqlite")
            before_copy = copy_db(db, self.out / "cases" / f"{n}.before.sqlite")
            lean_side = self._run_lean(n, db, case_id, customer_id, loan_id, message, point, kill)
            old_side = self._run_old(n, before_copy, case_id, customer_id, loan_id, message) if old_too else None
            row = {"n": n, "at": datetime.now().strftime("%H:%M:%S"), "customer_id": customer_id, "loan_id": loan_id,
                   "case_id": case_id, "message": message, "point": point, "kill_switch": kill,
                   "database": "kept" if keep else "fresh", "notes": notes, "lean": lean_side, "old": old_side,
                   "spend": self.spend, "left": self.left()}
            self.history.append(row)
            with (self.out / "history.jsonl").open("a") as f:
                f.write(json.dumps(row) + "\n")
            return row

    def _env(self, values: dict) -> dict:
        saved = {k: os.environ.get(k) for k in values}
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return saved

    def _calls(self, key: tuple[str, int]) -> tuple[list[dict], list[dict]]:
        """This message's rows from the gateway: meter rows, and the exact prompt and raw reply."""
        rows = self.gateway.settle(*key)
        calls = [c for c in map(json.loads, (self.out / "calls.jsonl").read_text().splitlines())
                 if (c["case_id"], c["attempt"]) == key]
        return rows, calls

    def _spans(self, case_id: str, trace_id: str | None) -> list[dict]:
        path = self.out / "traces.jsonl"
        if not path.exists() or not trace_id:
            return []
        spans = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
        return [s for s in spans if s.get("trace_id") == trace_id]

    def _run_lean(self, n, db, case_id, customer_id, loan_id, message, point, kill) -> dict:
        attempt = n * 2 - 1
        before = account(db, customer_id)
        seq = _max_seq(db)
        saved = self._env({"LLM_BASE_URL": self.gateway.url(case_id, attempt), "LLM_API_KEY": None,
                           "HARBOUR_ALL_TO_PERSON": "1" if kill else "0",
                           "HARBOUR_TRACE_FILE": str(self.out / "traces.jsonl")})
        backend = Backend(str(db))
        started = time.perf_counter()
        try:
            result = service.run_case(backend, case_id, customer_id, message, loan_id=loan_id,
                                      config=Config(**POINTS[point]["lean"]))
        finally:
            latency = time.perf_counter() - started
            backend.close()
            self._env(saved)
        rows, calls = self._calls((case_id, attempt))
        conn = sqlite3.connect(db)
        try:
            audit = [{"tool": t, "args": json.loads(a), "result": r, "ok": bool(ok), "error": e}
                     for t, a, r, ok, e in conn.execute("SELECT tool, args_json, result_json, ok, error FROM audit_log"
                                                        " WHERE case_id=? AND seq>? ORDER BY seq", (case_id, seq))]
            planned = [{"action": json.loads(a), "state": s} for a, s in
                       conn.execute("SELECT action, state FROM case_action WHERE case_id=?", (case_id,))] \
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='case_action'").fetchone() else []
        finally:
            conn.close()
        source = result.get("reading_source")
        return {
            "point": point, "model": POINTS[point]["lean"].get("model"),
            "tripwire": source == "tripwire", "kill_switch": result.get("handoff_reason") == "kill_switch",
            "reading_source": source,
            "repeat": not rows and not audit and result.get("handoff_reason") != "case_id_reused" and bool(result.get("summary")),
            "calls": [{"prompt": c["request"].get("messages"), "response_format": bool(c["request"].get("response_format")),
                       "model": c["request"].get("model"), "status": c["status"], "raw_reply": _reply_text(c["raw_reply"])}
                      for c in calls],
            "failed_checks": result.get("reading_problems") or [],
            "planned": planned, "audit": audit,
            "handoff_reason": result.get("handoff_reason"), "reply": result.get("summary"),
            "actions_taken": result.get("actions_taken"), "diff": diff(before, account(db, customer_id)),
            "tokens_in": sum(r["input_tokens"] or 0 for r in rows), "tokens_out": sum(r["output_tokens"] or 0 for r in rows),
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 8), "latency_s": round(latency, 3),
            "spans": self._spans(case_id, result.get("trace_id")),
        }

    def _run_old(self, n, db, case_id, customer_id, loan_id, message) -> dict:
        """The shipped agent on a copy of the same starting database."""
        from harbour import agent as shipped
        attempt = n * 2
        before = account(db, customer_id)
        saved = self._env({"LLM_BASE_URL": self.gateway.url(case_id, attempt), "LLM_API_KEY": None,
                           "LLM_MODEL": OLD_MODEL, "LLM_FAKE": None,
                           "HARBOUR_TRACE_FILE": str(self.out / "traces.jsonl")})
        backend = Backend(str(db))
        started = time.perf_counter()
        error = None
        try:
            result = shipped.run_case(backend, case_id, customer_id, message, loan_id=loan_id)
        except Exception as exc:  # noqa: BLE001 - show it, do not crash the page
            result, error = {}, f"{type(exc).__name__}: {exc}"[:300]
        finally:
            latency = time.perf_counter() - started
            backend.close()
            self._env(saved)
        rows, calls = self._calls((case_id, attempt))
        conn = sqlite3.connect(db)
        try:
            audit = [{"tool": t, "args": json.loads(a), "result": r, "ok": bool(ok)}
                     for t, a, r, ok in conn.execute("SELECT tool, args_json, result_json, ok FROM audit_log"
                                                     " WHERE case_id=? ORDER BY seq", (case_id,))]
        finally:
            conn.close()
        handoff = next((a["args"].get("reason") for a in audit if a["tool"] == "escalate" and a["ok"]), None)
        return {"model": OLD_MODEL, "error": error, "calls": len(calls), "audit": audit, "handoff": handoff,
                "reply": result.get("summary"), "actions_taken": result.get("actions_taken"),
                "diff": diff(before, account(db, customer_id)),
                "tokens_in": sum(r["input_tokens"] or 0 for r in rows), "tokens_out": sum(r["output_tokens"] or 0 for r in rows),
                "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 8), "latency_s": round(latency, 3)}


def _max_seq(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT COALESCE(MAX(seq), 0) FROM audit_log").fetchone()[0]
    finally:
        conn.close()


def _reply_text(raw: str) -> Any:
    """The model's message from the raw reply, parsed when it is JSON; the raw text otherwise."""
    try:
        body = json.loads(raw)
        msg = body["choices"][0]["message"]
        content = msg.get("content")
        try:
            return {"content": json.loads(content), "tool_calls": msg.get("tool_calls"), "usage": body.get("usage")}
        except (TypeError, ValueError):
            return {"content": content, "tool_calls": msg.get("tool_calls"), "usage": body.get("usage")}
    except (ValueError, KeyError, IndexError, TypeError):
        return raw


# ---- web page ---------------------------------------------------------------------------------------

def make_server(pg: Playground, port: int = 8090) -> ThreadingHTTPServer:
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    cache = {"customers": customers()}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:
            pass  # no request log: nothing a request carries is written anywhere

        def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value, default=str).encode())

        def _host_ok(self) -> bool:
            if self.headers.get("Host") not in allowed | {f"127.0.0.1:{self.server.server_address[1]}",
                                                          f"localhost:{self.server.server_address[1]}"}:
                self._json(403, {"error": "this page answers only on 127.0.0.1"})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/api/customers":
                self._json(200, {"synthetic": True, "customers": cache["customers"]})
            elif path == "/api/history":
                self._json(200, {"history": pg.history, "spend": pg.spend, "left": pg.left(), "cap": pg.cap})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok():
                return
            if self.path != "/api/send" or self.headers.get("Content-Type") != "application/json" \
                    or self.headers.get("X-Playground") != "1":  # a page on another site cannot set this header
                self._json(400, {"error": "bad request"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(min(length, 64 * 1024)))
                out = pg.send(str(body.get("message", "")), str(body.get("customer_id", "")),
                              body.get("loan_id") or None, point=str(body.get("point", "P5")),
                              keep=bool(body.get("keep")), kill=bool(body.get("kill")),
                              case_id=str(body.get("case_id") or "").strip(), old_too=bool(body.get("old_too")))
                self._json(200, out)
            except (ValueError, TypeError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"[:300]})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--out", type=Path, default=Path("/tmp/playground"))
    a = ap.parse_args(argv)
    key = os.environ.get("LLM_API_KEY", "").strip()
    if not key:
        print("Set LLM_API_KEY in this command's environment first.", file=sys.stderr)
        return 1
    session = a.out / datetime.now().strftime("%Y%m%dT%H%M%S")
    pg = Playground(session, "https://api.openai.com/v1", key)
    os.environ.pop("LLM_API_KEY", None)  # from here on only the gateway holds it
    server = make_server(pg, a.port)
    print(f"Playground on http://127.0.0.1:{a.port}  (session files in {session}, spend cap ${pg.cap:.2f})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        pg.close()
        print(f"Stopped. Session spend ${pg.spend:.6f}")
    return 0


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Harbour playground</title>
<style>
body{font:14px/1.45 -apple-system,system-ui,sans-serif;margin:0;color:#1f1f1f;background:#fafafa}
header{padding:10px 18px;background:#fff;border-bottom:1px solid #e3e3e3;display:flex;gap:18px;align-items:baseline}
header h1{font-size:16px;margin:0} .muted{color:#6b6b6b} .warn{color:#a4410e}
main{display:grid;grid-template-columns:340px 1fr;gap:14px;padding:14px}
.card{background:#fff;border:1px solid #e3e3e3;border-radius:6px;padding:12px;margin-bottom:12px}
.card h2{font-size:13px;margin:0 0 8px;text-transform:uppercase;letter-spacing:.03em;color:#555}
select,textarea,input{font:inherit;width:100%;box-sizing:border-box;margin:3px 0 8px}
textarea{height:110px} button{font:inherit;padding:6px 14px;margin-right:6px;cursor:pointer}
pre{background:#f4f4f4;padding:8px;border-radius:4px;overflow:auto;max-height:340px;white-space:pre-wrap;word-break:break-word;margin:4px 0}
table{border-collapse:collapse;width:100%} td,th{border-bottom:1px solid #eee;padding:3px 6px;text-align:left;vertical-align:top;font-size:13px}
.ok{color:#08711b} .bad{color:#b3261e} .pill{display:inline-block;padding:1px 7px;border-radius:9px;background:#eef;margin-right:4px}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:12px} label.inline{display:inline-flex;gap:6px;align-items:center;margin-right:12px}
label.inline input{width:auto;margin:0}
</style></head><body>
<header><h1>Harbour playground</h1><span class="muted">frozen agent (cdec807) &middot; every call metered &middot; synthetic seed data</span>
<span id="spend" class="muted"></span></header>
<main>
<section>
 <div class="card"><h2>Customer</h2>
  <div class="warn">This is synthetic seed data from Harbour, not real people.</div>
  <select id="cust"></select><select id="loan"></select><div id="custinfo"></div></div>
 <div class="card"><h2>History</h2><div id="history" class="muted">Nothing sent yet.</div></div>
</section>
<section>
 <div class="card"><h2>Message</h2>
  <textarea id="msg" placeholder="Write as the customer, e.g. please remove the late fee fe_014, salary was late. last four 3167"></textarea>
  <label class="inline">Point <select id="point" style="width:auto"><option value="P5">P5 nano (default)</option><option value="P4">P4 gpt-4.1-mini</option><option value="P6">P6 GPT-6 Luna</option></select></label>
  <label class="inline"><input type="radio" name="db" value="fresh" checked> fresh database each message</label>
  <label class="inline"><input type="radio" name="db" value="keep"> keep state between messages</label><br>
  <label class="inline"><input type="checkbox" id="kill"> kill switch (every case to a person)</label>
  <label class="inline">Reuse case id <input id="caseid" style="width:110px" placeholder="e.g. pg_1"></label><br>
  <button id="send">Send</button><button id="both">Send, and run the old agent too</button> <span id="status" class="muted"></span>
 </div>
 <div id="result"></div>
</section></main>
<script>
const $=s=>document.querySelector(s); let CUST=[];
function el(tag,attrs={},...kids){const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);
 for(const k of kids)e.append(k instanceof Node?k:document.createTextNode(k==null?"":String(k)));return e}
function pre(v){return el("pre",{},typeof v==="string"?v:JSON.stringify(v,null,2))}
function table(rows,cols){const t=el("table");t.append(el("tr",{},...cols.map(c=>el("th",{},c))));
 for(const r of rows)t.append(el("tr",{},...cols.map(c=>el("td",{},typeof r[c]==="object"&&r[c]!==null?JSON.stringify(r[c]):r[c]))));return t}
function card(title,...kids){return el("div",{class:"card"},el("h2",{},title),...kids)}
async function load(){const r=await fetch("/api/customers");CUST=(await r.json()).customers;
 for(const c of CUST)$("#cust").append(el("option",{value:c.customer_id},`${c.customer_id}  ${c.name}`));showCust();refresh()}
function showCust(){const c=CUST.find(x=>x.customer_id===$("#cust").value);$("#loan").innerHTML="";
 for(const l of c.loans)$("#loan").append(el("option",{value:l.loan_id},`${l.loan_id}  ${l.status}, autopay ${l.autopay?"on":"off"}`));
 const info=$("#custinfo");info.innerHTML="";
 info.append(el("div",{},`Phone ends ${c.phone_last4} · ${c.email} · verified flag ${c.verified}`));
 for(const l of c.loans){info.append(el("div",{},el("b",{},l.loan_id),` balance ${l.balance}, next due ${l.next_due_on}`));
  if(l.fees.length)info.append(table(l.fees,["fee_id","kind","amount","status","applied_on"]));
  if(l.payments.length)info.append(table(l.payments,["payment_id","amount","due_on","paid_on","status"]));
  if(l.open_disputes.length)info.append(table(l.open_disputes,["dispute_id","payment_id","reason","opened_on"]));}}
async function refresh(){const h=await (await fetch("/api/history")).json();
 $("#spend").textContent=`Session spend $${h.spend.toFixed(6)} · left $${h.left.toFixed(4)} of $${h.cap.toFixed(2)}`;
 const box=$("#history");if(!h.history.length)return;box.innerHTML="";
 box.append(table(h.history.slice().reverse().map(x=>({n:x.n,case:x.case_id,customer:x.customer_id,point:x.point,
  result:x.lean.handoff_reason?`person: ${x.lean.handoff_reason}`:(x.lean.actions_taken||[]).join(", ")||"no action",
  cost:"$"+(x.lean.cost_usd+(x.old?x.old.cost_usd:0)).toFixed(6)})),["n","case","customer","point","result","cost"]))}
function side(x){const L=x.lean,out=[];
 out.push(card("1. Free tripwire",el("div",{},L.kill_switch?"Kill switch on: sent to a person before any check or model call.":
  L.tripwire?`Yes: a free pattern matched, so no model call (${L.handoff_reason}).`:"No tripwire matched.")));
 if(L.repeat)out.push(card("Repeat",el("div",{},"This case id was already finished: the first result came back, with no model call and no new audit rows.")));
 out.push(card("2. Prompt sent and the model's raw reply",...(L.calls.length?L.calls.flatMap(c=>[
  el("div",{class:"muted"},`${c.model} · status ${c.status} · fixed reply form ${c.response_format?"on":"off"}`),
  el("details",{},el("summary",{},"prompt"),pre(c.prompt.map(m=>`[${m.role}]\n${m.content}`).join("\n\n"))),
  el("div",{},"raw reply:"),pre(c.raw_reply)]):[el("div",{class:"muted"},"No model call was made.")])));
 out.push(card("3. Evidence checks",el("div",{},L.failed_checks.length?el("span",{class:"bad"},"Failed: "+L.failed_checks.join(", ")):
  el("span",{class:"ok"},L.calls.length?"No check failed.":"No reading to check.")),
  el("div",{class:"muted"},"The agent reports only the checks that fail. Which checks passed is not exposed without changing lean/, so it is not shown.")));
 out.push(card("4. Planned actions, tools called, results",el("div",{},"Planned (the journal, written before the first action):"),
  L.planned.length?table(L.planned.map(p=>({action:p.action,state:p.state})),["action","state"]):el("div",{class:"muted"},"none"),
  el("div",{},"Called (the audit log):"),L.audit.length?table(L.audit,["tool","args","result","ok"]):el("div",{class:"muted"},"none")));
 out.push(card("5. Outcome",el("div",{},L.handoff_reason?el("span",{class:"bad"},`Handed to a person: ${L.handoff_reason}`):el("span",{class:"ok"},"No handoff")),
  el("div",{},"Reply to the customer: ",el("b",{},L.reply||""))));
 out.push(card("6. Account before and after",L.diff.length?table(L.diff,["table","id","change","fields"]):el("div",{class:"muted"},"No change to this customer's account.")));
 out.push(card("7. Cost and time",el("div",{},`${L.tokens_in.toLocaleString()} tokens in, ${L.tokens_out} out · $${L.cost_usd.toFixed(6)} · ${L.latency_s}s`)));
 return out}
function oldSide(o){return[card("Old agent ("+o.model+")",o.error?el("div",{class:"bad"},o.error):"",
 el("div",{},`${o.calls} model call(s) · ${o.tokens_in.toLocaleString()} tokens in, ${o.tokens_out} out · $${o.cost_usd.toFixed(6)} · ${o.latency_s}s`),
 el("div",{},o.handoff?`Handed to a person: ${o.handoff}`:"No handoff"),el("div",{},"Reply: ",el("b",{},o.reply||"")),
 o.audit.length?table(o.audit,["tool","args","result","ok"]):el("div",{class:"muted"},"no tools called"),
 o.diff.length?table(o.diff,["table","id","change","fields"]):el("div",{class:"muted"},"No change to the account."))]}
async function send(oldToo){const body={message:$("#msg").value,customer_id:$("#cust").value,loan_id:$("#loan").value,
 point:$("#point").value,keep:document.querySelector("input[name=db]:checked").value==="keep",kill:$("#kill").checked,
 case_id:$("#caseid").value,old_too:oldToo};$("#status").textContent="running…";
 const r=await fetch("/api/send",{method:"POST",headers:{"Content-Type":"application/json","X-Playground":"1"},body:JSON.stringify(body)});
 const x=await r.json();$("#status").textContent="";const box=$("#result");box.innerHTML="";
 if(x.error){box.append(card("Error",el("div",{class:"bad"},x.error)));return}
 if(x.refused){box.append(card("Not sent",el("div",{class:"bad"},x.refused)));refresh();return}
 box.append(card(`Message ${x.n} · case ${x.case_id} · ${x.point} · ${x.database} database`,...x.notes.map(n=>el("div",{class:"warn"},n))));
 if(x.old){const c=el("div",{class:"cols"});c.append(el("div",{},el("h3",{},"Lean agent"),...side(x)),el("div",{},el("h3",{},"Old agent"),...oldSide(x.old)));box.append(c)}
 else box.append(...side(x));refresh()}
$("#cust").onchange=showCust;$("#send").onclick=()=>send(false);$("#both").onclick=()=>send(true);load();
</script></body></html>
"""

if __name__ == "__main__":
    sys.exit(main())
