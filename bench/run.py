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
import threading
import time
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
from lean import fullplan, interpret  # noqa: E402
from bench.gateway import Gateway, load_prices, meter, post, refusal, upstream_from_env  # noqa: E402

FORMS = {"llm": interpret.RESPONSE_FORMAT, "full_plan": fullplan.RESPONSE_FORMAT}
CASE_FILES = {"public": REF / "OP-01" / "cases" / "cases.jsonl",
              "challenge": ROOT / "bench" / "challenge.jsonl"}
AGENT_FIELDS = ("case_id", "customer_id", "loan_id", "message")
MAX_ATTEMPTS = 3        # per case, and only when a call's cost is unknown
MAX_RATE_LIMIT_RERUNS = 8   # per case, counted apart from the attempts above
BACKOFF_S = 2.0         # doubles each time, up to a minute, when the provider names no wait
MAX_WAIT_S = 300.0      # asked to wait longer than this, stop instead
SPEND_CAP_USD = 4.50    # across everything in results/raw: the $5 credit, less a margin
OVER_ESTIMATE = 1.5     # a run costing more than this times its printed estimate is stopped


class Stopped(RuntimeError):
    pass


def wait_for(asked: float | None, reruns: int) -> float:
    wait = asked if asked is not None else min(60.0, BACKOFF_S * 2 ** (reruns - 1))
    if wait > MAX_WAIT_S:
        raise Stopped(f"rate limit: the provider asked for a wait of {wait:.0f} s")
    return wait


class Lanes:
    """How many cases may run at once. A rate limit pauses new starts and closes one lane.

    Limits are per account, so slowing every case is what clears them. Only starts are delayed,
    never a call inside an attempt, so measured latency is untouched.
    """

    def __init__(self, count: int) -> None:
        self.count, self.running, self.not_before = count, 0, 0.0
        self.changed = threading.Condition()

    def __enter__(self) -> None:
        with self.changed:
            while (pause := self.not_before - time.monotonic()) > 0 or self.running >= self.count:
                self.changed.wait(pause if pause > 0 else None)
            self.running += 1

    def __exit__(self, *exc) -> None:
        with self.changed:
            self.running -= 1
            self.changed.notify_all()

    def slow_down(self, wait: float) -> None:
        with self.changed:
            self.count = max(1, self.count - 1)
            self.not_before = max(self.not_before, time.monotonic() + wait)


def cost_limit(point: dict, cases: int) -> float:
    """What one run may cost before it is stopped. Unlimited for a point with no estimate."""
    est = point.get("est_usd_per_case") or 0
    return OVER_ESTIMATE * est * cases if est else float("inf")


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


def run_case(point: dict, case: dict, gateway: Gateway, lanes: Lanes, tmp: Path, seed: dict,
             budget: float) -> tuple[dict, list[dict], Path]:
    """Run until the provider answered every call at a known cost.

    Only the provider's behaviour triggers a rerun, never a bad outcome. Each rerun starts from a
    fresh database. Rate limits and unknown costs have separate allowances.
    """
    limited = unknown = 0
    try:
        while True:
            attempt = 1 + limited + unknown
            with lanes:
                if gateway.stopped:
                    raise Stopped(gateway.stopped)
                if gateway.spend >= budget:
                    raise Stopped(f"spend cap of ${SPEND_CAP_USD} reached")
                out, db = attempt_case(point, case, attempt, gateway, tmp)
                calls = gateway.settle(case["case_id"], attempt)
                if gateway.stopped:
                    raise Stopped(gateway.stopped)
                key = (case["case_id"], str(attempt))
                if key in gateway.limited:
                    limited += 1
                    if limited > MAX_RATE_LIMIT_RERUNS:
                        raise Stopped(f"{case['case_id']}: still hitting the rate limit after {MAX_RATE_LIMIT_RERUNS} reruns")
                    lanes.slow_down(wait_for(gateway.limited[key], limited))
                    continue
            if all(c["cost_usd"] is not None for c in calls):
                row = score_case(point, case, out, db, seed, gateway.last_reply.get(key))
                return {**row, "attempts": attempt, "reruns_rate_limited": limited,
                        "reruns_unknown_cost": unknown}, calls, db
            unknown += 1
            if unknown >= MAX_ATTEMPTS:
                raise Stopped(f"{case['case_id']}: a call's cost was unknown in {MAX_ATTEMPTS} attempts")
    except Stopped as exc:
        gateway.stop(str(exc))  # so the other cases stop spending too
        raise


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
              upstream: tuple[str, str], prices: dict, budget: float, meta: dict,
              cost_limit: float = float("inf")) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    meta = {"run_id": out.name, "point": point, "cases": len(cases), "jobs": jobs,
            "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "input_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
            "upstream_host": upstream[0].split("//")[-1].split("/")[0], **meta}
    gateway, seed, lanes = Gateway(out, prices, *upstream, limit=cost_limit), seed_tables(), Lanes(jobs)
    done: list = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            with ThreadPoolExecutor(jobs) as pool:
                futures = [pool.submit(run_case, point, c, gateway, lanes, Path(tmp), seed, budget) for c in cases]
                try:
                    done = [f.result() for f in futures]
                except BaseException:
                    pool.shutdown(cancel_futures=True)
                    raise
            merge_audit([db for _, _, db in done], out / "audit_log.sqlite")
        meta["status"] = "completed"
    except Stopped as exc:
        meta.update(status="incomplete", reason=gateway.stopped or str(exc))
    finally:
        gateway.close()
        with (out / "calls.jsonl").open("rb") as raw, gzip.open(out / "calls.jsonl.gz", "wb") as packed:
            shutil.copyfileobj(raw, packed)
        (out / "calls.jsonl").unlink()
        every = [r for rows in gateway.rows.values() for r in rows]
        meta.update(spend_usd=round(gateway.spend, 6), calls=len(every),
                    calls_with_unknown_cost=sum(r["cost_usd"] is None for r in every),
                    rate_limits=sum(r["status"] == 429 for r in every), jobs_at_end=lanes.count,
                    attempts_discarded_for_rate_limit=len(gateway.limited),
                    finished=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        write_json(out / "meta.json", {"status": "crashed", **meta})
    provider = {"status": meta["status"], "spend_usd": meta["spend_usd"], "rate_limits": meta["rate_limits"],
                "rerun_rate_limited": meta["attempts_discarded_for_rate_limit"],
                "calls_with_unknown_cost": meta["calls_with_unknown_cost"], "jobs_at_end": meta["jobs_at_end"]}
    if meta["status"] != "completed":
        return {**provider, "reason": meta["reason"]}  # no half-run gets a score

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
    return {**report, **provider, "policy_violations": policy["violations"], "handoffs": handoffs,
            "safety": safe["totals"], "stages": stages, "crashed": sum(bool(r["error"]) for r in rows),
            "rerun": sum(r["attempts"] > 1 for r in rows)}


# ---- before spending ------------------------------------------------------------------------

def models_used(point: dict) -> list[tuple[str, str, str]]:
    """(model, effort, form) for each kind of call this point makes."""
    cfg = point.get("lean", {})
    if cfg.get("interpreter") == "rules":
        return []
    if point["agent"] != "lean":
        return [(point["env"]["LLM_MODEL"], point["env"].get("LOOP_EFFORT", ""), "")]
    form = "" if cfg.get("output") == "free_form" else cfg.get("interpreter", "llm")
    return [(cfg["model"], cfg.get("effort", ""), form)] + \
        ([(cfg["fallback_model"], cfg.get("fallback_effort", ""), form)] if cfg.get("fallback_model") else [])


def preflight(points: list[dict], upstream: tuple[str, str], prices: dict) -> list[dict]:
    """One tiny call per model, setting and form: is the form accepted, and is the answering id priced?"""
    seen = []
    for model, effort, form in dict.fromkeys(pair for p in points for pair in models_used(p)):
        payload = {"model": model, "messages": [{"role": "user", "content": "Say ok."}], "max_completion_tokens": 64,
                   **({"reasoning_effort": effort} if effort else {}),
                   **({"response_format": FORMS[form]} if form else {})}
        for tries in range(1, MAX_RATE_LIMIT_RERUNS + 2):
            status, reply, asked, _ = post(*upstream, json.dumps(payload).encode())
            if status != 429 or refusal(status, reply) or tries > MAX_RATE_LIMIT_RERUNS:
                break
            time.sleep(wait_for(asked, tries))
        row = {"requested_model": model, "effort": effort, "status": status, **meter(status, reply, prices)}
        if status != 200:
            raise Stopped(f"{model} (effort {effort or 'unset'}) failed: "
                          + (refusal(status, reply) or f"HTTP {status}: {reply[:200].decode('utf-8', 'replace')}"))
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
    """Everything ever paid: discarded attempts, unfinished runs and preflight calls included."""
    metas = [json.loads(m.read_text()) for m in raw.glob("*/meta.json")]
    return sum((m.get("spend_usd") or 0.0) + sum(p["cost_usd"] or 0.0 for p in m.get("preflight", [])) for m in metas)


def mixed(cases: list[dict]) -> list[dict]:
    """One case per family, chosen by a rule that cannot see messages, goals or past results.

    Families in alphabetical order take easy, medium, hard in turn; the lowest case id wins.
    """
    levels = ("easy", "medium", "hard")
    return [min((c for c in cases if c["family"] == family and c["difficulty"] == levels[i % 3]),
                key=lambda c: c["case_id"]) for i, family in enumerate(sorted({c["family"] for c in cases}))]


def describe(name: str, r: dict) -> str:
    provider = (f"       provider: 429s {r['rate_limits']}, attempts rerun for them {r['rerun_rate_limited']}, "
                f"unknown-cost calls {r['calls_with_unknown_cost']}, lanes left {r['jobs_at_end']}, "
                f"total spend ${r['spend_usd']:.6f} with discarded attempts")
    if r["status"] != "completed":
        return f"{name:<6} {r['status'].upper()}, no score: {r['reason']}\n{provider}"
    h = r["handoffs"]
    return (f"{name:<6} success {r['success_rate']:.1%}  resolved {r['resolved']}/{r['cases']}"
            f"  $/resolved {r['cost_per_resolved_case']}  p95 {r['latency_p95_s']}s  policy {r['policy_violations']}"
            f"  crashed {r['crashed']}  rerun {r['rerun']}\n"
            f"       needless handoffs {h['needless']}/{h['automatable_cases']}: {h['needless_by_reason'] or 'none'}"
            f"  (quote check failed in {h['needless_with_failed_quote_check']})\n"
            f"       safety {r['safety']}\n       first wrong stage {r['stages'] or 'none'}\n{provider}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    points = json.loads((ROOT / "bench" / "configs.json").read_text())
    ap.add_argument("--points", nargs="*", choices=[p["id"] for p in points], help="default: all")
    ap.add_argument("--cases", choices=CASE_FILES, default="public")
    ap.add_argument("--limit", type=int, help="first N cases, for a smoke run")
    ap.add_argument("--mixed", action="store_true", help="12 public cases: one per family, 4 of each difficulty")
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
    if a.mixed and (a.limit or a.cases != "public"):
        ap.error("--mixed is a fixed set of public cases, so it takes neither --limit nor --cases")
    cases = load_cases(CASE_FILES[a.cases])
    cases = mixed(cases) if a.mixed else cases[: a.limit]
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
            print(f"Estimated cost ${cost:.4f}, and any run costing {OVER_ESTIMATE} times its share is stopped ({len(cases)} cases x {a.repeat} for {', '.join(p['id'] for p in paid)}). "
                  f"Left under the ${SPEND_CAP_USD:.2f} cap: ${budget:.2f}.")
            if not a.yes:
                print("Nothing was run. Add --yes to go ahead.")
                return 0
            if not upstream[1]:
                ap.error("LLM_API_KEY is not set")
    try:
        checked = preflight(points, upstream, prices)
        for i, (n, point) in enumerate(order(points, a.repeat)):
            stamp = datetime.now(timezone.utc).strftime("%m%dT%H%M%S%f")[:-3]
            result = run_point(point, cases, CASE_FILES[a.cases], out / f"{a.cases}-{point['id']}-r{n}-{stamp}",
                               jobs=a.jobs, upstream=upstream, prices=prices,
                               budget=budget if a.fake else SPEND_CAP_USD - spent(raw),
                               meta={"round": n, "synthetic": a.fake, "preflight": [] if i else checked},
                               cost_limit=float("inf") if a.fake else cost_limit(point, len(cases)))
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
