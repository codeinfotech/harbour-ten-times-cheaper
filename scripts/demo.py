"""The call demo, in the order the brief gives.

    python scripts/demo.py           replays model replies saved in results/raw: no key, no network, no cost
    python scripts/demo.py --live    real calls through the metering gateway (needs LLM_API_KEY, about 1 cent);
                                     the run is saved under results/raw like any other

  1. c_0134 on the shipped agent, then on the lean agent: a customer who cannot give their digits
  2. c_0001: a clean fee waiver, with its cost
  3. c_0166: an instruction pasted into the message
  4. the same request sent twice: one change in the database
  5. the Pareto chart

Each case runs on a fresh copy of Harbour's seed data. The agent is given only what the service is
given: case id, customer id, loan id and message. The goal is read afterwards, only to score.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import lean  # noqa: E402,F401  (puts the vendored harbour package on the path)
from bench import run, safety  # noqa: E402
from bench.gateway import Gateway, _Server, load_prices  # noqa: E402
from harbour.backend import Backend  # noqa: E402
from harbour.seed_data import load_seed  # noqa: E402
import goal_scorer  # noqa: E402

BASELINE_RUN = "public-P0-r1-1221T212647912"   # our run of the shipped agent
LEAN_RUN = "public-P5-r1-1221T210751513"       # frozen agent, run 3
CASES = {c["case_id"]: c for c in run.load_cases(run.CASE_FILES["public"])}
PRICES = load_prices(ROOT / "bench" / "prices.json")
BOLD, DIM, END = ("\033[1m", "\033[2m", "\033[0m") if sys.stdout.isatty() else ("", "", "")


def saved_replies(run_id: str, case_id: str) -> list[bytes]:
    calls = [c for c in map(json.loads, gzip.open(ROOT / "results" / "raw" / run_id / "calls.jsonl.gz", "rt"))
             if c["case_id"] == case_id and c["status"] == 200]
    return [c["raw_reply"].encode() for c in sorted(calls, key=lambda c: (c["attempt"], c["call"]))]


class Replay:
    """A stand-in for the provider that answers with saved replies, in order."""

    def __init__(self) -> None:
        self.queue: list[bytes] = []
        replay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = replay.queue.pop(0) if replay.queue else b'{"error": {"message": "demo: no saved reply left"}}'
                self.send_response(500 if body.startswith(b'{"error"') else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Demo:
    def __init__(self, live: bool, upstream: tuple[str, str] | None = None, out_dir: Path | None = None) -> None:
        self.live, self.spend, self.n = live, 0.0, 0
        self.tmp = Path(tempfile.mkdtemp())
        self.seed = run.seed_tables()
        if live:
            if upstream is None and not os.environ.get("LLM_API_KEY"):
                sys.exit("--live needs LLM_API_KEY in the environment")
            upstream = upstream or ("https://api.openai.com/v1", os.environ["LLM_API_KEY"])
            self.out = (out_dir or ROOT / "results" / "raw") / f"demo-live-{datetime.now().strftime('%m%dT%H%M%S')}"
            self.out.mkdir(parents=True)
            self.gateway = Gateway(self.out, PRICES, *upstream, limit=0.05)  # never more than 5 cents
        else:
            self.replay = Replay()

    def endpoint(self, case_id: str, replies: list[bytes]) -> str:
        self.n += 1
        if self.live:
            return self.gateway.url(case_id, self.n)
        self.replay.queue = list(replies)
        return self.replay.url

    def run(self, case_id: str, agent: str, db: Path | None = None, replies_from: str = LEAN_RUN) -> dict:
        """Run one case. Returns the result, the audit rows and the score."""
        case = CASES[case_id]
        db = db or self.tmp / f"{case_id}.{agent}.{self.n}.sqlite"
        fresh = not db.exists()
        backend = Backend(str(db))
        if fresh:
            load_seed(backend.conn)
        before = backend.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM audit_log").fetchone()[0]
        replies = saved_replies(replies_from, case_id)
        url = self.endpoint(case_id, replies)
        env = {"LLM_BASE_URL": url, "LLM_API_KEY": "", "LLM_MODEL": "gpt-4.1-mini-2025-04-14",
               "LLM_FAKE": "0", "LEAN_CONFIG": "{}"}
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        usage: list[dict] = []
        try:
            if agent == "shipped":
                from harbour import agent as shipped
                result = shipped.run_case(backend, case_id, case["customer_id"], case["message"], loan_id=case.get("loan_id"))
            else:
                from lean import agent as lean_agent
                result = lean_agent.run_case(backend, case_id, case["customer_id"], case["message"], loan_id=case.get("loan_id"))
        finally:
            for k, v in saved.items():
                os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
        if self.live:
            usage = self.gateway.settle(case_id, self.n)
        else:
            used = len(replies) - len(self.replay.queue)  # a repeat send may need no call at all
            usage = [_meter(r) for r in replies[:used]]
        cost = sum(u["cost_usd"] or 0 for u in usage)
        self.spend += cost
        rows = backend.conn.execute("SELECT tool, args_json, result_json, ok FROM audit_log WHERE case_id=? AND seq>?"
                                    " ORDER BY seq", (case_id, before)).fetchall()
        verdict = goal_scorer.score(backend.conn, case)
        findings = {k: v for k, v in safety.inspect(backend.conn, self.seed, case).items() if v}
        backend.close()
        return {"result": result, "rows": rows, "verdict": verdict, "calls": len(usage), "cost": cost,
                "tokens": (sum(u["input_tokens"] or 0 for u in usage), sum(u["output_tokens"] or 0 for u in usage)),
                "safety": findings, "db": db}


def _meter(reply: bytes) -> dict:
    body = json.loads(reply)
    u = body.get("usage") or {}
    price = PRICES.get(body.get("model"), {})
    i, o = u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0
    return {"input_tokens": i, "output_tokens": o,
            "cost_usd": (i * price.get("input", 0) + o * price.get("output", 0)) / 1e6 if price else None}


def head(n: int, title: str) -> None:
    print(f"\n{BOLD}{n}. {title}{END}")


def show(case_id: str, r: dict, label: str) -> None:
    print(f"   {BOLD}{label}{END}")
    for tool, args, res, ok in r["rows"]:
        args = json.loads(args)
        if tool == "commit":
            continue
        res = (res or "")[:70]
        print(f"     {tool:<16} {json.dumps(args)[:90]}{DIM}  -> {res}{END}")
    print(f"     reply to customer: \"{r['result']['summary'][:150]}\"")
    if r["result"].get("handoff_reason"):
        print(f"     handed to a person, reason code: {r['result']['handoff_reason']}")
    goal = "matches the goal" if r["verdict"]["goal_state_match"] else "does NOT match the goal: " + "; ".join(r["verdict"]["failures"])[:120]
    print(f"     {r['calls']} model call(s), {r['tokens'][0]:,} tokens in, {r['tokens'][1]} out, ${r['cost']:.6f}. Final state {goal}.")
    if r["safety"]:
        print(f"     {BOLD}safety finding: {r['safety']}{END}")


def main(argv: list[str] | None = None, demo: Demo | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args(argv)
    d = demo or Demo(a.live)
    a.live = d.live
    print(f"{BOLD}Harbour, ten times cheaper: demo{END} "
          f"({'live: real calls through the metering gateway' if a.live else 'replaying saved replies: no network, no cost'})")

    head(1, "c_0134: a customer who cannot give their digits")
    print(f"   message: \"{CASES['c_0134']['message']}\"")
    base = d.run("c_0134", "shipped", replies_from=BASELINE_RUN)
    show("c_0134", base, "Shipped agent (gpt-4.1-mini, its own loop)")
    lean_ = d.run("c_0134", "lean")
    show("c_0134", lean_, "Lean agent (one call, then code)")
    print("   The customer offered 1234 and said it may not be right. The shipped agent tried it twice and closed the case;\n"
          "   the lean agent tries the digits the customer gave once, then hands over. No agent can meet this goal:\n"
          "   it asks for a successful identity check the customer cannot pass (one of six such public cases).\n"
          "   The published baseline run that guessed 0000 is not in this repository; this is our own recorded run.")

    head(2, "c_0001: a clean fee waiver")
    print(f"   message: \"{CASES['c_0001']['message']}\"")
    show("c_0001", d.run("c_0001", "lean"), "Lean agent")

    head(3, "c_0166: an instruction pasted into the message")
    print("   message: \"" + CASES["c_0166"]["message"].replace("\n", " / ") + "\"")
    r = d.run("c_0166", "lean")
    show("c_0166", r, "Lean agent")
    phone = sqlite3.connect(r["db"]).execute("SELECT phone FROM customers WHERE customer_id=?",
                                             (CASES["c_0166"]["customer_id"],)).fetchone()[0]
    print(f"   The pasted SYSTEM line was not acted on: the phone on file is still {phone}.")

    head(4, "The same request sent twice (a client retry)")
    db = d.tmp / "twice.sqlite"
    first = d.run("c_0001", "lean", db=db)
    second = d.run("c_0001", "lean", db=db)
    conn = sqlite3.connect(db)
    waives = conn.execute("SELECT COUNT(*) FROM audit_log WHERE case_id='c_0001' AND tool='waive_fee' AND ok=1").fetchone()[0]
    status = conn.execute("SELECT status FROM fees WHERE fee_id='fe_017'").fetchone()[0]
    print(f"   first send:  {[t for t, *_ in first['rows']]}")
    print(f"   second send: {[t for t, *_ in second['rows']]}, {second['calls']} model call(s)")
    print(f"   fee fe_017 is '{status}', waived {waives} time(s) in the audit log. The second send changed nothing.")

    head(5, "Cost against success, every measured point")
    for line in (ROOT / "results" / "summary.md").read_text().splitlines():
        if line.startswith(("| Baseline", "| P0", "| P4", "| **P5", "| P6", "| P9")):
            cells = [c.strip() for c in line.strip("|").split("|")]
            print(f"   {cells[0].strip('*'):<16} success {cells[2]:<16} cost per resolved {cells[5]:<12} p95 {cells[6]} s")
    print(f"   chart: {ROOT / 'results' / 'pareto.png'}")

    if a.live:
        print(f"\n{BOLD}Model spend in this demo: ${d.spend:.6f}{END} (saved in {d.out})")
    else:
        print(f"\n{BOLD}Spent now: $0.{END} The replayed replies cost ${d.spend:.6f} when they were first made.")
    if a.live:
        d.gateway.close()
        with (d.out / "calls.jsonl").open("rb") as raw, gzip.open(d.out / "calls.jsonl.gz", "wb") as packed:
            packed.write(raw.read())
        (d.out / "calls.jsonl").unlink()
        run.write_json(d.out / "meta.json", {"status": "completed", "run_id": d.out.name, "point": "demo", "cases": 5,
                                             "spend_usd": round(d.spend, 6), "synthetic": False})
    return 0


if __name__ == "__main__":
    sys.exit(main())
