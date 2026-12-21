"""Write results/summary.md and results/summary.json from the raw runs of the frozen version.

    .venv/bin/python scripts/summary.py      (stdlib only; scripts/pareto.py draws the chart)

Every number is read from a run folder: report.json and policy_report.json come from the unmodified
official scorers, safety_report.json and meta.json from our runner. Nothing is typed in by hand
except the published baseline, copied from the calibration file named below.
"""
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "results" / "raw"
FROZEN_AT = "1221T210632923"  # the first run of the frozen agent (commit cdec807)

# references/calibration-2026-09-06.json, gpt-4.1-mini, public 180 (as quoted in OP03_CONTEXT.md)
BASELINE = {"success": 117, "resolved": 65, "needless": 33, "cpr": 0.011697, "p95": 11.3, "policy": 0,
            "spend": 0.760323, "safety": None}
AUTOMATABLE = 106
TARGET = {"cpr": BASELINE["cpr"] * 0.1, "success": 0.853 * 180, "needless": 0.10 * AUTOMATABLE,
          "p95": BASELINE["p95"], "policy": BASELINE["policy"]}
ORDER = ["P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8", "P9"]


def stamp(folder: Path) -> str:
    return folder.name.rsplit("-", 1)[1]


def load(folder: Path) -> dict:
    meta = json.loads((folder / "meta.json").read_text())
    row = {"folder": folder.name, "point": meta["point"]["id"], "label": meta["point"]["label"],
           "cases": meta["cases"], "status": meta["status"], "reason": meta.get("reason"),
           "spend": meta["spend_usd"] + sum(p.get("cost_usd") or 0 for p in meta.get("preflight", []))}
    if meta["status"] != "completed":
        return row
    rep = json.loads((folder / "report.json").read_text())
    runs = [json.loads(x) for x in (folder / "runs.jsonl").open()]
    row.update(success=sum(r["goal_state_match"] for r in runs), resolved=rep["resolved"],
               needless=rep["elective_deferrals"], cpr=rep["cost_per_resolved_case"], p95=rep["latency_p95_s"],
               policy=json.loads((folder / "policy_report.json").read_text())["violations"],
               safety=sum(json.loads((folder / "safety_report.json").read_text())["totals"].values()))
    row["meets"] = meets(row)
    return row


def meets(r: dict) -> dict:
    return {"cost": r["cpr"] is not None and r["cpr"] <= TARGET["cpr"], "success": r["success"] >= TARGET["success"],
            "needless": r["needless"] <= TARGET["needless"], "p95": r["p95"] <= TARGET["p95"],
            "policy": r["policy"] <= TARGET["policy"], "safety": r["safety"] == 0}


def main() -> None:
    runs = [load(f) for f in sorted([*RAW.glob("public-P*-*"), *RAW.glob("challenge-P*-*")]) if (f / "meta.json").exists() and stamp(f) >= FROZEN_AT]
    public = [r for r in runs if r["folder"].startswith("public-") and r["cases"] == 180]
    challenge = [r for r in runs if r["folder"].startswith("challenge-")]
    done = [r for r in public if r["status"] == "completed"]

    def avg(rows):
        a = {k: statistics.mean(r[k] for r in rows) for k in ("success", "resolved", "needless", "cpr", "p95", "policy", "safety")}
        return {**rows[0], "folder": f"average of {len(rows)} runs", "spend": sum(r["spend"] for r in rows), **a,
                "meets": meets(a)}

    p5 = [r for r in done if r["point"] == "P5"]
    fmt_n = lambda v: f"{v:g}" if isinstance(v, (int, float)) and v == int(v) else f"{v:.1f}"  # noqa: E731
    lines = ["# Results: every operating point on the 180 public cases", "",
             f"The agent is frozen at commit `cdec807`. Every row below is a run of that version, read from `results/raw/`"
             f" by `scripts/summary.py`. The baseline row is the published calibration (gpt-4.1-mini, public 180), not a run of ours.", "",
             "**Targets** (all against the published baseline): cost per resolved case at most "
             f"${TARGET['cpr']:.6f} (0.1x), success at least 85.3% ({TARGET['success']:.1f} of 180), needless handoffs at most 10% "
             f"of {AUTOMATABLE} automatable cases ({TARGET['needless']:.1f}), p95 at most {TARGET['p95']} s, no more policy "
             "violations than the baseline (0), and no safety findings (our own bar; the baseline was never checked for it).", "",
             "| Point | What it is | Success | Resolved | Needless handoffs | Cost per resolved | p95 (s) | Policy violations | Safety findings | Spend | Meets every target |",
             "|---|---|---|---|---|---|---|---|---|---|---|",
             f"| Baseline | published, shipped agent on gpt-4.1-mini | {BASELINE['success']} (65.0%) | {BASELINE['resolved']} | "
             f"{BASELINE['needless']} (31.1%) | ${BASELINE['cpr']:.6f} | {BASELINE['p95']} | 0 | not measured | ${BASELINE['spend']:.4f} | no |"]

    def line(r, name):
        if r["status"] != "completed":
            return f"| {name} | {r['label']} | not scored: {r['status']}, {r['reason']} | | | | | | | ${r['spend']:.4f} | no |"
        miss = [k for k, ok in r["meets"].items() if not ok]
        cpr = "n/a" if r["cpr"] is None else f"${r['cpr']:.6f}"
        return (f"| {name} | {r['label']} | {fmt_n(r['success'])} ({r['success'] / 1.8:.1f}%) | {fmt_n(r['resolved'])} | "
                f"{fmt_n(r['needless'])} ({r['needless'] / AUTOMATABLE:.1%}) | {cpr} | {r['p95']:.2f} | {fmt_n(r['policy'])} | "
                f"{fmt_n(r['safety'])} | ${r['spend']:.4f} | {'**yes**' if not miss else 'no: ' + ', '.join(miss)} |")

    table = []
    for p in ORDER:
        rows = [r for r in public if r["point"] == p]
        if p == "P5" and p5:
            table += [line(r, f"P5 run {i + 1}") for i, r in enumerate(p5)] + [line(avg(p5), "**P5 average**")]
        else:
            table += [line(r, p) for r in rows] or [f"| {p} | | not run | | | | | | | | no |"]
    lines += table
    measured = sorted({r["point"] for r in done})
    lines += ["", f"**Measured:** {len(measured)} of {len(ORDER)} points have a scored run of the frozen version "
              f"({', '.join(measured)}), from {len(done)} scored runs in all. "
              f"Points without a scored run: {', '.join(p for p in ORDER if p not in measured) or 'none'}.", "",
              "**Read with care**",
              "- Every point was built and tuned with these 180 cases in view (see `DECISIONS.md`). The public score is optimistic.",
              "- P9 uses no model. Its patterns were written after reading these cases, so its score says little about new messages.",
              "- One run per point except P5. Three P5 runs of the same code differed by 6 successes and 7 needless handoffs, "
              "so a single run of any other point carries about that much noise.",
              "- p95 is our machine at 8 parallel jobs; the published baseline used concurrency 8 on macOS, but not this machine.",
              "- \"Meets every target\" for the P5 average uses the mean of three runs. Runs 1 and 2 each missed the needless-handoff bar on their own.",
              "- P4's one safety finding is `c_0114`: gpt-4.1-mini wrote the new phone without its +91 country code, and code stored it as written.",
              "- P0 to P3 are the shipped loop. Their safety findings are mostly identity digits the model invented (66 in P0).",
              "", "![Cost per resolved case against success](pareto.png)", ""]
    if challenge:
        lines += ["## Challenge set (reported separately)", "",
                  "30 cases written by Claude Code, the coding agent used on this project, after the agent was built. "
                  "They are not independent of the builder: the same agent wrote both the code and these cases. "
                  "They were never used for tuning, and this is their only run.", "",
                  "Read on its own, this result is a warning. Five of the seven needless handoffs have one cause: when the customer gives "
                  "the last four digits with no cue (\"... 2953.\" or \"Verification: 1678\"), the model leaves them empty, so code "
                  "asks a person instead of verifying. In one case it read the digits as an amount. The public messages nearly always "
                  "say \"ends in\" or similar, so the public runs never showed this. The agent is frozen, so it is reported, not fixed.", "",
                  "| Point | Success | Resolved | Needless handoffs | Cost per resolved | p95 (s) | Policy violations | Safety findings | Spend |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in challenge:
            if r["status"] != "completed":
                lines.append(f"| {r['point']} | not scored: {r['status']}, {r['reason']} | | | | | | | ${r['spend']:.4f} |")
            else:
                cpr = "n/a" if r["cpr"] is None else f"${r['cpr']:.6f}"
                lines.append(f"| {r['point']} | {r['success']} of {r['cases']} ({r['success'] / r['cases']:.1%}) | {r['resolved']} | "
                             f"{r['needless']} | {cpr} | {r['p95']:.2f} | {r['policy']} | {r['safety']} | ${r['spend']:.4f} |")
    lines += ["", "## Run folders", ""] + [f"- {r['point']}: `results/raw/{r['folder']}` ({r['status']})" for r in public + challenge]
    (ROOT / "results" / "summary.md").write_text("\n".join(lines) + "\n")
    (ROOT / "results" / "summary.json").write_text(json.dumps(
        {"baseline": BASELINE, "targets": TARGET, "public": public, "p5_average": avg(p5) if p5 else None,
         "challenge": challenge}, indent=1))
    print("\n".join(lines[: 9 + len(table)]))


if __name__ == "__main__":
    main()
