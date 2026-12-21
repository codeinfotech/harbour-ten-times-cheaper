"""Measure operating points.  python -m bench.run --points B1-lean --cases public

Each point writes results/raw/<run_id>/: ledger.jsonl (gateway), runs.jsonl (outcomes scored by the
unmodified upstream goal scorer), audit_log.sqlite, report.json and policy_report.json (both from
the unmodified upstream readers).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "vendor" / "references"
sys.path.insert(0, str(REF / "OP-01"))
import goal_scorer  # noqa: E402

from bench.gateway import Gateway, load_prices, upstream_from_env  # noqa: E402

CASE_FILES = {"public": REF / "OP-01" / "cases" / "cases.jsonl",
              "challenge": ROOT / "bench" / "challenge.jsonl"}
AGENT_FIELDS = ("case_id", "customer_id", "loan_id", "message")


def load_cases(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def run_one(point: dict, case: dict, gateway: Gateway, tmp: Path, cache: str) -> tuple[dict, Path]:
    db = tmp / f"{case['case_id']}.sqlite"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "LEAN_", "LOOP_"))}
    env.update(point.get("env", {}))
    env.update(LLM_BASE_URL=gateway.url(case["case_id"]), PYTHONPATH=str(ROOT),
               HARBOUR_TRACE_FILE=str(tmp / "traces.jsonl"),
               LEAN_CONFIG=json.dumps({**point.get("lean", {}), **({"cache_path": cache} if cache else {})}))
    job = {"agent": point["agent"], "db": str(db), "case": {k: case.get(k) for k in AGENT_FIELDS}}
    try:
        proc = subprocess.run([sys.executable, "-m", "bench.worker"], input=json.dumps(job), env=env,
                              cwd=ROOT, capture_output=True, text=True, timeout=600)
        out = json.loads(proc.stdout) if proc.returncode == 0 else {"error": proc.stderr[-300:], "latency_s": 0.0}
    except subprocess.TimeoutExpired:
        out = {"error": "timeout", "latency_s": 600.0}
    conn = sqlite3.connect(db)
    try:
        verdict = goal_scorer.score(conn, case)
    finally:
        conn.close()
    return {"case_id": case["case_id"], "family": case["family"], "difficulty": case["difficulty"],
            "goal_state_match": verdict["goal_state_match"],
            "deferred": "escalate" in verdict["successful_tools"],
            "escalation_required": "escalate" in case["goal_state"].get("audit_must_include", []),
            "failures": verdict["failures"], **out}, db


def merge_audit(dbs: list[Path], target: Path) -> None:
    """One database for the policy scorer: every case's audit rows plus loan and fee ownership."""
    target.unlink(missing_ok=True)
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


def run_point(point: dict, cases: list[dict], cases_path: Path, out: Path, *, jobs: int,
              upstream: tuple[str, str], repeat_cache: bool = False) -> dict:
    out.mkdir(parents=True, exist_ok=False)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    gateway = Gateway(out / "ledger.jsonl", load_prices(ROOT / "bench" / "prices.json"), *upstream)
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        cache = str(tmp / "cache.db") if repeat_cache else ""
        with ThreadPoolExecutor(jobs) as pool:
            done = list(pool.map(lambda c: run_one(point, c, gateway, tmp, cache), cases))
        for case in cases:  # a case that made no call still needs a row, or its absence looks free
            if not gateway.seq[case["case_id"]]:
                gateway.write({"case_id": case["case_id"], "stage": "no_model_call", "model": None,
                               "status": None, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                               "wall_ms": 0, "segment_chars": {}})
        gateway.close()
        merge_audit([db for _, db in done], out / "audit_log.sqlite")
    (out / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r, _ in done))
    report = official(REF / "OP-03" / "ledger_reader.py", "--ledger", str(out / "ledger.jsonl"),
                      "--runs", str(out / "runs.jsonl"), "--cases", str(cases_path))
    policy = official(REF / "OP-02" / "policy_scorer.py", "--db", str(out / "audit_log.sqlite"))
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    (out / "policy_report.json").write_text(json.dumps(policy, indent=2) + "\n")
    meta = {"run_id": out.name, "point": point, "started": started, "cases": len(cases), "jobs": jobs,
            "input_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
            "upstream_host": upstream[0].split("//")[-1].split("/")[0],
            "crashed_cases": sum(bool(r["error"]) for r, _ in done), "status": "completed"}
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return {**report, "policy_violations": policy["violations"], "crashed": meta["crashed_cases"]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--points", nargs="*", help="ids from bench/configs.json; default all")
    ap.add_argument("--cases", choices=CASE_FILES, default="public")
    ap.add_argument("--limit", type=int, help="first N cases, for a smoke run")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "raw")
    a = ap.parse_args()
    points = json.loads((ROOT / "bench" / "configs.json").read_text())
    known = {p["id"] for p in points}
    if a.points and not set(a.points) <= known:
        ap.error(f"unknown point; choose from {sorted(known)}")
    points = [p for p in points if not a.points or p["id"] in a.points]
    upstream = upstream_from_env()
    needs_model = [p for p in points if p.get("lean", {}).get("interpreter") != "rules"]
    if needs_model and not upstream[1] and "127.0.0.1" not in upstream[0]:
        ap.error("LLM_API_KEY is not set (only C7-rules-only runs without a model)")
    cases = load_cases(CASE_FILES[a.cases])[: a.limit]
    for n in range(a.repeat):
        for point in points:
            stamp = datetime.now(timezone.utc).strftime("%m%dT%H%M%S")
            r = run_point(point, cases, CASE_FILES[a.cases], a.out / f"{a.cases}-{point['id']}-{stamp}",
                          jobs=a.jobs, upstream=upstream)
            print(f"{point['id']:<20} success {r['success_rate']:.1%}  resolved {r['resolved']:>3}/{r['cases']}"
                  f"  $/resolved {r['cost_per_resolved_case']}  p95 {r['latency_p95_s']}s"
                  f"  elective {r['elective_deferral_rate']:.1%}  violations {r['policy_violations']}"
                  f"  crashed {r['crashed']}", flush=True)


if __name__ == "__main__":
    main()
