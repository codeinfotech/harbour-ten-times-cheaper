"""Check the real entry point: `python -m lean.service`, POST /case, one fresh database per case.

    python scripts/service_check.py                      stand-in model, 5 public cases, no key, no cost
    python scripts/service_check.py --live c_0001 ...    real model through the metering gateway (LLM_API_KEY)

What it does, for each case:
  1. Starts `python -m lean.service` with HARBOUR_DB on a new file and LLM_BASE_URL on our metering
     gateway. The service is given only what a reviewer's harness gives it: the environment and the body.
     No LEAN_CONFIG is set, so the service runs on its defaults (which are point P5).
  2. Sends POST /case with case_id, customer_id, loan_id and message. Nothing else.
  3. Scores that database with the same code bench/run.py uses, then with the official scorers.

Then it runs bench/run.py's own run_point on the same cases, with the model replaced by a server that
returns the service's recorded replies, byte for byte. Same replies in, so the audit log, the ledger
rows and every score must come out identical. Any difference is printed and the script exits 1.
Live mode pays only for the service's own calls; the comparison run replays them for free.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bench import run  # noqa: E402
from bench.fake_model import FakeModel, customer_message  # noqa: E402
from bench.gateway import Gateway, _Server, load_prices  # noqa: E402

DEFAULT_CASES = ["c_0001", "c_0032", "c_0062", "c_0134", "c_0166"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def through_service(case: dict, gateway: Gateway, tmp: Path) -> tuple[dict, Path]:
    db, port = tmp / f"{case['case_id']}.service.sqlite", free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "LEAN_", "LOOP_", "HARBOUR_"))}
    env.update(HARBOUR_DB=str(db), HARBOUR_PORT=str(port), LLM_BASE_URL=gateway.url(case["case_id"], 1),
               PYTHONPATH=str(ROOT), HARBOUR_TRACE_FILE=str(tmp / "service_traces.jsonl"))
    proc = subprocess.Popen([sys.executable, "-m", "lean.service"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        body = json.dumps({k: case[k] for k in run.AGENT_FIELDS}).encode()
        started = time.perf_counter()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/case", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            status, reply = r.status, json.loads(r.read())
        latency = time.perf_counter() - started
    finally:
        proc.terminate()
        proc.wait(10)
    assert status == 200, (case["case_id"], status, reply)
    assert set(reply) == {"case_id", "summary", "actions_taken", "trace_id"}, reply
    return {"latency_s": round(latency, 4), "error": None, "response": reply}, db


class Replay:
    """Answers each call with the reply the service got for the same customer message."""

    def __init__(self, replies: dict[str, list[bytes]]) -> None:
        self.replies = {k: list(v) for k, v in replies.items()}
        replay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
                queue = replay.replies.get(customer_message(messages)) or [b'{"error": "no recorded reply"}']
                body = queue.pop(0)
                self.send_response(200 if not body.startswith(b'{"error"') else 500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def audit(db: Path, case_id: str) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT actor, tool, args_json, result_json, ok, error FROM audit_log WHERE case_id=?"
                            " ORDER BY seq", (case_id,)).fetchall()
    finally:
        conn.close()


def tables(db: Path) -> dict:
    conn = sqlite3.connect(db)
    try:
        names = [n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'audit_log'")]
        out = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in sorted(names)}
        # trace_id is a new random id on every run by design; it is the only field left out
        out["case_result"] = [(i, json.dumps({k: v for k, v in json.loads(r).items() if k != "trace_id"}))
                              for i, r in out.get("case_result", [])]
        return out
    finally:
        conn.close()


LEDGER_KEYS = ("case_id", "stage", "model", "input_tokens", "output_tokens", "cost_usd")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cases", nargs="*")
    ap.add_argument("--live", action="store_true", help="real model; needs LLM_API_KEY; writes under results/raw")
    a = ap.parse_args()
    ids = a.cases or DEFAULT_CASES[: 3 if a.live else 5]
    cases = [c for c in run.load_cases(run.CASE_FILES["public"]) if c["case_id"] in ids]
    point = {p["id"]: p for p in json.loads((ROOT / "bench" / "configs.json").read_text())}["P5"]
    prices = load_prices(ROOT / "bench" / "prices.json")
    stamp = datetime.now().strftime("%m%dT%H%M%S")
    base = (ROOT / "results" / "raw" if a.live else ROOT / ".cache" / "service_check")
    out = base / f"service-P5-{'live' if a.live else 'fake'}-{stamp}"
    out.mkdir(parents=True)
    fake = None
    if a.live:
        if not os.environ.get("LLM_API_KEY"):
            ap.error("--live needs LLM_API_KEY in the environment")
        if run.spent(ROOT / "results" / "raw") + 0.01 > run.SPEND_CAP_USD:
            ap.error("this would pass the spend cap")
        upstream = ("https://api.openai.com/v1", os.environ["LLM_API_KEY"])
    else:
        fake = FakeModel()
        upstream = (fake.url, "")
    seed = run.seed_tables()

    # 1. through the service ------------------------------------------------------------------------
    gateway = Gateway(out, prices, *upstream, limit=0.01 if a.live else float("inf"))  # live: never more than a cent
    rows, ledger, dbs, responses = [], [], {}, {}
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        try:
            for case in cases:
                res, db = through_service(case, gateway, tmp)
                calls = gateway.settle(case["case_id"], 1)
                assert not gateway.stopped, gateway.stopped
                responses[case["case_id"]] = res.pop("response")
                reply = gateway.last_reply.get((case["case_id"], "1"))
                rows.append({**run.score_case(point, case, res, db, seed, reply), "attempts": 1})
                ledger += calls or [{"case_id": case["case_id"], "stage": "no_model_call", "model": None,
                                     "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}]
                dbs[case["case_id"]] = (audit(db, case["case_id"]), tables(db))
            run.merge_audit([tmp / f"{c['case_id']}.service.sqlite" for c in cases], out / "audit_log.sqlite")
        finally:
            gateway.close()
            if fake:
                fake.__exit__()
    with (out / "calls.jsonl").open("rb") as raw, gzip.open(out / "calls.jsonl.gz", "wb") as packed:
        packed.write(raw.read())
    (out / "calls.jsonl").unlink()
    run.write_jsonl(out / "ledger.jsonl", ledger)
    run.write_jsonl(out / "runs.jsonl", rows)
    (out / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases))
    report = run.official(run.REF / "OP-03" / "ledger_reader.py", "--ledger", str(out / "ledger.jsonl"),
                          "--runs", str(out / "runs.jsonl"), "--cases", str(out / "cases.jsonl"))
    policy = run.official(run.REF / "OP-02" / "policy_scorer.py", "--db", str(out / "audit_log.sqlite"))
    run.write_json(out / "report.json", report)
    run.write_json(out / "policy_report.json", policy)
    run.write_json(out / "responses.json", responses)
    spend = sum(c["cost_usd"] or 0 for c in ledger)
    run.write_json(out / "meta.json", {"status": "completed", "run_id": out.name, "point": point, "cases": len(cases),
                                       "entry_point": "python -m lean.service, POST /case", "synthetic": not a.live,
                                       "spend_usd": round(spend, 6), "upstream_host": upstream[0].split("//")[-1].split("/")[0],
                                       "finished": datetime.now(timezone.utc).isoformat(timespec="seconds")})

    # 2. the same cases through bench/run.py, replaying the service's replies ------------------------
    recorded: dict[str, list[bytes]] = {}
    for call in map(json.loads, gzip.open(out / "calls.jsonl.gz", "rt")):
        recorded.setdefault(customer_message(json.loads(call["request"])["messages"]
                                             if isinstance(call["request"], str) else call["request"]["messages"]),
                            []).append(call["raw_reply"].encode())
    replay = Replay(recorded)
    keep = Path(tempfile.mkdtemp())
    real_tmp = tempfile.TemporaryDirectory

    class KeepDir:  # keep run_point's per-case databases so they can be compared
        def __init__(self, *a, **k): pass
        def __enter__(self): return str(keep)
        def __exit__(self, *exc): return False

    run.tempfile.TemporaryDirectory = KeepDir
    try:
        result = run.run_point(point, cases, run.CASE_FILES["public"], keep / "runner", jobs=1,
                               upstream=(replay.url, ""), prices=prices, budget=1.0, meta={"synthetic": True})
    finally:
        run.tempfile.TemporaryDirectory = real_tmp
        replay.close()
    assert result["status"] == "completed", result
    theirs_rows = {r["case_id"]: r for r in map(json.loads, open(keep / "runner" / "runs.jsonl"))}
    theirs_ledger = [json.loads(x) for x in open(keep / "runner" / "ledger.jsonl")]
    theirs_report = json.loads((keep / "runner" / "report.json").read_text())
    theirs_policy = json.loads((keep / "runner" / "policy_report.json").read_text())

    # 3. compare --------------------------------------------------------------------------------------
    diffs = []
    for case in cases:
        i = case["case_id"]
        db = keep / f"{i}.1.sqlite"
        mine, theirs = dbs[i], (audit(db, i), tables(db))
        if mine[0] != theirs[0]:
            diffs.append(f"{i}: audit log differs\n  service {mine[0]}\n  runner  {theirs[0]}")
        if mine[1] != theirs[1]:
            for t in sorted(set(mine[1]) | set(theirs[1])):
                a_, b_ = set(mine[1].get(t, [])), set(theirs[1].get(t, []))
                if a_ != b_:
                    diffs.append(f"{i}: table {t} differs\n  service only {sorted(a_ - b_)[:3]}\n  runner only  {sorted(b_ - a_)[:3]}")
        row = next(r for r in rows if r["case_id"] == i)
        for k in ("goal_state_match", "deferred", "needless_handoff", "handoff_text", "failures", "safety"):
            if row[k] != theirs_rows[i][k]:
                diffs.append(f"{i}: {k} service={row[k]!r} runner={theirs_rows[i][k]!r}")
        committed = [json.loads(args)["actions_taken"] for _, tool, args, *_ in mine[0] if tool == "commit"]
        if committed != [responses[i]["actions_taken"]]:
            diffs.append(f"{i}: response actions_taken {responses[i]['actions_taken']} vs commit in audit log {committed}")
    pick = lambda rows_: sorted(tuple(r.get(k) for k in LEDGER_KEYS) for r in rows_)  # noqa: E731
    if pick(ledger) != pick(theirs_ledger):
        diffs.append(f"ledger rows differ\n  service {pick(ledger)}\n  runner  {pick(theirs_ledger)}")
    for k in ("cases", "resolved", "deferred", "elective_deferrals", "success_rate", "total_cost_usd", "total_tokens",
              "cost_per_resolved_case"):
        if report.get(k) != theirs_report.get(k):
            diffs.append(f"ledger_reader {k}: service={report.get(k)} runner={theirs_report.get(k)}")
    if policy["violations"] != theirs_policy["violations"]:
        diffs.append(f"policy_scorer violations: service={policy['violations']} runner={theirs_policy['violations']}")

    print(f"{'live' if a.live else 'stand-in model'}: {len(cases)} cases through python -m lean.service, POST /case,"
          f" one fresh database each. Saved in {out.relative_to(ROOT)}")
    for r in rows:
        print(f"  {r['case_id']}  goal {'pass' if r['goal_state_match'] else 'FAIL'}  handoff {(r['handoff_text'] or '-')[:40]}"
              f"  actions {responses[r['case_id']]['actions_taken']}  latency {r['latency_s']}s")
    print(f"  ledger: {len(ledger)} rows, {sum(c['input_tokens'] or 0 for c in ledger)} tokens in,"
          f" {sum(c['output_tokens'] or 0 for c in ledger)} out, ${spend:.6f}")
    print(f"  official ledger_reader: success {report['success_rate']}, resolved {report['resolved']},"
          f" cost per resolved {report['cost_per_resolved_case']}; policy_scorer violations {policy['violations']}")
    print("  compared with bench/run.py on the same replies: audit log, final tables, ledger rows, goal score,"
          " handoff, safety, ledger_reader and policy_scorer")
    print("  SAME" if not diffs else "  DIFFERENT:\n" + "\n".join("   " + d for d in diffs))
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
