"""Measure operating points.

    python -m bench.run --fake                         rehearse everything on a stand-in model
    python -m bench.run --points P5 --limit 10         print the expected cost, then stop
    python -m bench.run --points P0 P5 --repeat 3 --yes   spend money

Each run writes a folder: ledger.jsonl and runs.jsonl (what the official reader takes),
ledger_all.jsonl and calls.jsonl.gz (every call, discarded attempts included, with full prompts and
raw replies), audit_log.sqlite, and the reports: report.json and policy_report.json from the
unmodified official scorers, deferrals.json, safety_report.json and stages.json from ours.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "vendor" / "references"
sys.path.insert(0, str(REF / "OP-01"))
import goal_scorer  # noqa: E402
from harbour.backend import Backend  # noqa: E402
from harbour.seed_data import load_seed  # noqa: E402

from bench import diagnose, safety  # noqa: E402
from bench.gateway import Gateway, load_prices, meter, post, upstream_from_env  # noqa: E402

CASE_FILES = {"public": REF / "OP-01" / "cases" / "cases.jsonl",
              "challenge": ROOT / "bench" / "challenge.jsonl"}
AGENT_FIELDS = ("case_id", "customer_id", "loan_id", "message")
MAX_ATTEMPTS = 3        # per case, and only when a call's cost is unknown
SPEND_CAP_USD = 10.0    # across everything in results/raw


class Stopped(RuntimeError):
    pass


def load_cases(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n")


def seed_tables() -> dict:
    backend = Backend(":memory:")
    load_seed(backend.conn)
    out = safety.tables(backend.conn)
    backend.close()
    return out


# ---- one case -------------------------------------------------------------------------------

def attempt_case(point: dict, case: dict, attempt: int, gateway: Gateway, tmp: Path) -> tuple[dict, Path]:
    """Run the agent once in its own process on its own new database. No goal data goes in."""
    db = tmp / f"{case['case_id']}.{attempt}.sqlite"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "LEAN_", "LOOP_"))}
    env.update(point.get("env", {}))
    env.update(LLM_BASE_URL=gateway.url(case["case_id"], attempt), PYTHONPATH=str(ROOT),
               HARBOUR_TRACE_FILE=str(tmp / "traces.jsonl"), LEAN_CONFIG=json.dumps(point.get("lean", {})))
    job = {"agent": point["agent"], "db": str(db), "case": {k: case.get(k) for k in AGENT_FIELDS}}
    try:
        proc = subprocess.run([sys.executable, "-m", "bench.worker"], input=json.dumps(job), env=env,
                              cwd=ROOT, capture_output=True, text=True, timeout=600)
        out = json.loads(proc.stdout) if proc.returncode == 0 else {"error": proc.stderr[-300:], "latency_s": 0.0}
    except subprocess.TimeoutExpired:
        out = {"error": "timeout", "latency_s": 600.0}
    return out, db


def score_case(point: dict, case: dict, out: dict, db: Path, seed: dict, raw_reply: str | None) -> dict:
    conn = sqlite3.connect(db)
    try:
        verdict = goal_scorer.score(conn, case)
        handoff = conn.execute("SELECT args_json FROM audit_log WHERE case_id=? AND tool='escalate' AND ok=1"
                               " ORDER BY seq LIMIT 1", (case["case_id"],)).fetchone()
        checks = safety.inspect(conn, seed, case)
    finally:
        conn.close()
    required = "escalate" in case["goal_state"].get("audit_must_include", [])
    row = {"case_id": case["case_id"], "family": case["family"], "difficulty": case["difficulty"],
           "goal_state_match": verdict["goal_state_match"], "deferred": handoff is not None,
           "escalation_required": required, "needless_handoff": handoff is not None and not required,
           "failures": verdict["failures"], "reading_problems": [], **out,
           "handoff_text": json.loads(handoff[0])["reason"] if handoff else None, "safety": checks}
    if handoff and not row.get("handoff_reason"):
        row["handoff_reason"] = "free_text"  # the loop agents write prose, not a code
    row["first_wrong_stage"] = diagnose.stage(point, case, row, raw_reply)
    return row


def run_case(point: dict, case: dict, gateway: Gateway, tmp: Path, seed: dict, budget: float) -> tuple[dict, list[dict], Path]:
    """Run until every call has a known cost. Only that triggers a rerun, never a bad outcome."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if gateway.spend >= budget:
            raise Stopped(f"spend cap of ${SPEND_CAP_USD} reached")
        out, db = attempt_case(point, case, attempt, gateway, tmp)
        calls = gateway.settle(case["case_id"], attempt)
        if all(c["cost_usd"] is not None for c in calls):
            raw = gateway.last_reply.get((case["case_id"], str(attempt)))
            return {**score_case(point, case, out, db, seed, raw), "attempts": attempt}, calls, db
    raise Stopped(f"{case['case_id']}: a call's cost was unknown in {MAX_ATTEMPTS} attempts")


# ---- one run --------------------------------------------------------------------------------

def merge_audit(dbs: list[Path], target: Path) -> None:
    """One database for the policy scorer: every case's audit rows plus loan and fee ownership."""
    out = sqlite3.connect(target)
    for i, db in enumerate(dbs):
        out.execute("ATTACH ? AS src", (str(db),))
        if i == 0:
            for table in ("loans", "fees"):
                out.execute(f"CREATE TABLE {table} AS SELECT * FROM src.{table}")
            out.execute("CREATE TABLE audit_log AS SELECT * FROM src.audit_log WHERE 0")
        out.execute("INSERT INTO audit_log SELECT (SELECT COALESCE(MAX(seq),0) FROM main.audit_log)+seq,"
                    " case_id, ts_ms, actor, tool, args_json, result_json, ok, error FROM src.audit_log")
        out.commit()
        out.execute("DETACH src")
    out.close()


def official(script: Path, *args: str) -> dict:
    proc = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"{script.name} failed: {proc.stderr[-500:]}")
    return json.loads(proc.stdout)


def deferrals(rows: list[dict]) -> dict:
    """Handoffs by reason. The quote check is broken out, because it is the one we added on trust."""
    handed, needless = [r for r in rows if r["deferred"]], [r for r in rows if r["needless_handoff"]]
    count = lambda items: dict(Counter(r["handoff_reason"] for r in items).most_common())  # noqa: E731
    return {"handoffs": len(handed), "required": len(handed) - len(needless), "needless": len(needless),
            "automatable_cases": sum(not r["escalation_required"] for r in rows),
            "by_reason": count(handed), "needless_by_reason": count(needless),
            "needless_with_failed_quote_check": sum("quote_not_in_message" in r["reading_problems"] for r in needless),
            "needless_cases": [{k: r[k] for k in ("case_id", "handoff_reason", "reading_problems", "first_wrong_stage",
                                                  "handoff_text")} for r in needless]}


def run_point(point: dict, cases: list[dict], cases_path: Path, out: Path, *, jobs: int,
              upstream: tuple[str, str], prices: dict, budget: float, meta: dict) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    meta = {"run_id": out.name, "point": point, "cases": len(cases), "jobs": jobs,
            "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "input_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
            "upstream_host": upstream[0].split("//")[-1].split("/")[0], **meta}
    gateway, seed = Gateway(out, prices, *upstream), seed_tables()
    done: list = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            with ThreadPoolExecutor(jobs) as pool:
                futures = [pool.submit(run_case, point, c, gateway, Path(tmp), seed, budget) for c in cases]
                try:
                    done = [f.result() for f in futures]
                except BaseException:
                    pool.shutdown(cancel_futures=True)
                    raise
            merge_audit([db for _, _, db in done], out / "audit_log.sqlite")
        meta["status"] = "completed"
    except Stopped as exc:
        meta.update(status="incomplete", reason=str(exc))
    finally:
        gateway.close()
        with (out / "calls.jsonl").open("rb") as raw, gzip.open(out / "calls.jsonl.gz", "wb") as packed:
            shutil.copyfileobj(raw, packed)
        (out / "calls.jsonl").unlink()
        every = [r for rows in gateway.rows.values() for r in rows]
        meta.update(spend_usd=round(gateway.spend, 6), calls=len(every),
                    calls_with_unknown_cost=sum(r["cost_usd"] is None for r in every),
                    finished=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        write_json(out / "meta.json", {"status": "crashed", **meta})
    if meta["status"] != "completed":
        return {"status": meta["status"], "reason": meta["reason"]}  # no half-run gets a score

    rows = [row for row, _, _ in done]
    ledger = [call for _, calls, _ in done for call in calls]
    billed = {c["case_id"] for c in ledger}  # a case with no call still needs a row, or it looks missing
    ledger += [{"case_id": r["case_id"], "stage": "no_model_call", "model": None, "input_tokens": 0,
                "output_tokens": 0, "cost_usd": 0.0} for r in rows if r["case_id"] not in billed]
    write_jsonl(out / "ledger.jsonl", ledger)
    write_jsonl(out / "runs.jsonl", rows)
    report = official(REF / "OP-03" / "ledger_reader.py", "--ledger", str(out / "ledger.jsonl"),
                      "--runs", str(out / "runs.jsonl"), "--cases", str(cases_path))
    policy = official(REF / "OP-02" / "policy_scorer.py", "--db", str(out / "audit_log.sqlite"))
    handoffs, safe = deferrals(rows), safety.report(rows)
    stages = dict(Counter(r["first_wrong_stage"] for r in rows if r["first_wrong_stage"]).most_common())
    for name, value in (("report", report), ("policy_report", policy), ("deferrals", handoffs),
                        ("safety_report", safe), ("stages", stages)):
        write_json(out / f"{name}.json", value)
    return {"status": "completed", **report, "policy_violations": policy["violations"], "handoffs": handoffs,
            "safety": safe["totals"], "stages": stages, "crashed": sum(bool(r["error"]) for r in rows),
            "rerun": sum(r["attempts"] > 1 for r in rows)}


# ---- before spending ------------------------------------------------------------------------

def models_used(point: dict) -> list[tuple[str, str]]:
    """(model, effort) pairs this point will call."""
    cfg = point.get("lean", {})
    if cfg.get("interpreter") == "rules":
        return []
    if point["agent"] != "lean":
        return [(point["env"]["LLM_MODEL"], point["env"].get("LOOP_EFFORT", ""))]
    return [(cfg["model"], cfg.get("effort", ""))] + \
        ([(cfg["fallback_model"], cfg.get("fallback_effort", ""))] if cfg.get("fallback_model") else [])


def preflight(points: list[dict], upstream: tuple[str, str], prices: dict) -> list[dict]:
    """One tiny call per model and setting: does it answer, under an id we have a price for?"""
    seen = []
    for model, effort in dict.fromkeys(pair for p in points for pair in models_used(p)):
        payload = {"model": model, "messages": [{"role": "user", "content": "Say ok."}], "max_completion_tokens": 64,
                   **({"reasoning_effort": effort} if effort else {})}
        status, reply = post(*upstream, json.dumps(payload).encode())
        row = {"requested_model": model, "effort": effort, "status": status, **meter(status, reply, prices)}
        if status != 200:
            raise Stopped(f"{model} (effort {effort or 'unset'}) answered HTTP {status}: {reply[:200]!r}")
        if row["model"] not in prices:
            raise Stopped(f"asked for {model}, was answered by {row['model']!r}, which has no verified price")
        if row["model"] != model:
            raise Stopped(f"asked for {model}, was answered by {row['model']!r}")
        seen.append(row)
    return seen


def order(points: list[dict], repeat: int) -> list[tuple[int, dict]]:
    """Alternate direction each round, so no point always runs first or at the busier hour."""
    return [(n + 1, p) for n in range(repeat) for p in (points if n % 2 == 0 else points[::-1])]


def spent(raw: Path) -> float:
    return sum(json.loads(m.read_text()).get("spend_usd") or 0.0 for m in raw.glob("*/meta.json"))


def describe(name: str, r: dict) -> str:
    if r["status"] != "completed":
        return f"{name:<6} {r['status'].upper()}: {r['reason']}"
    h = r["handoffs"]
    return (f"{name:<6} success {r['success_rate']:.1%}  resolved {r['resolved']}/{r['cases']}"
            f"  $/resolved {r['cost_per_resolved_case']}  p95 {r['latency_p95_s']}s  policy {r['policy_violations']}"
            f"  crashed {r['crashed']}  rerun {r['rerun']}\n"
            f"       needless handoffs {h['needless']}/{h['automatable_cases']}: {h['needless_by_reason'] or 'none'}"
            f"  (quote check failed in {h['needless_with_failed_quote_check']})\n"
            f"       safety {r['safety']}\n       first wrong stage {r['stages'] or 'none'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    points = json.loads((ROOT / "bench" / "configs.json").read_text())
    ap.add_argument("--points", nargs="*", choices=[p["id"] for p in points], help="default: all")
    ap.add_argument("--cases", choices=CASE_FILES, default="public")
    ap.add_argument("--limit", type=int, help="first N cases, for a smoke run")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--fake", action="store_true", help="use the stand-in model; results mean nothing")
    ap.add_argument("--yes", action="store_true", help="accept the printed cost and spend it")
    a = ap.parse_args()
    points = [p for p in points if not a.points or p["id"] in a.points]
    raw, prices = ROOT / "results" / "raw", load_prices(ROOT / "bench" / "prices.json")
    out = (a.out or (ROOT / ".cache" / "fake" if a.fake else raw)).resolve()
    if a.fake and out.is_relative_to(ROOT / "results"):
        ap.error("fake runs may not be written under results/")
    cases = load_cases(CASE_FILES[a.cases])[: a.limit]
    budget = SPEND_CAP_USD - spent(raw)

    fake = None
    if a.fake:
        from bench.fake_model import FakeModel
        fake = FakeModel()
        upstream = (fake.url, "")
        budget = float("inf")
    else:
        upstream = upstream_from_env()
        if paid := [p for p in points if models_used(p)]:
            cost = sum(p["est_usd_per_case"] for p in paid) * len(cases) * a.repeat
            print(f"Estimated cost ${cost:.2f} ({len(cases)} cases x {a.repeat} for {', '.join(p['id'] for p in paid)}). "
                  f"Left under the ${SPEND_CAP_USD:.0f} cap: ${budget:.2f}.")
            if not a.yes:
                print("Nothing was run. Add --yes to go ahead.")
                return 0
            if not upstream[1]:
                ap.error("LLM_API_KEY is not set")
    try:
        checked = preflight(points, upstream, prices)
        for n, point in order(points, a.repeat):
            stamp = datetime.now(timezone.utc).strftime("%m%dT%H%M%S%f")[:-3]
            result = run_point(point, cases, CASE_FILES[a.cases], out / f"{a.cases}-{point['id']}-r{n}-{stamp}",
                               jobs=a.jobs, upstream=upstream, prices=prices,
                               budget=budget if a.fake else SPEND_CAP_USD - spent(raw),
                               meta={"round": n, "synthetic": a.fake, "preflight": checked})
            print(describe(point["id"], result), flush=True)
            if result["status"] != "completed":
                return 1
    except Stopped as exc:
        print(f"Stopped before running: {exc}")
        return 1
    finally:
        if fake:
            fake.__exit__()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
