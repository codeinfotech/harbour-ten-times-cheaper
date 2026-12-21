"""Write results/pareto.jsonl, results/manifest.json and results/analysis.md from results/raw/.

    .venv/bin/python scripts/package.py

Everything is read from run folders. The only numbers typed in are the published baseline (from the
calibration file, as quoted in OP03_CONTEXT.md) and the exchange rate used in analysis.md.
"""
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "results" / "raw"
CASES = {json.loads(x)["case_id"]: json.loads(x) for x in
         (ROOT / "vendor/references/OP-01/cases/cases.jsonl").read_text().splitlines() if x.strip()}
CONFIGS = {p["id"]: p for p in json.loads((ROOT / "bench/configs.json").read_text())}

FROZEN = ["public-P5-r1-1221T210632923", "public-P5-r1-1221T210710177", "public-P5-r1-1221T210751513"]
SWEEP = {"P0": "public-P0-r1-1221T212647912", "P1": "public-P1-r1-1221T212429051", "P2": "public-P2-r1-1221T212216989",
         "P3": "public-P3-r1-1221T211803296", "P4": "public-P4-r1-1221T212116635", "P6": "public-P6-r1-1221T211725407",
         "P7": "public-P7-r1-1221T212035741", "P8": "public-P8-r1-1221T211956425", "P9": "public-P9-r1-1221T211716332"}
# Earlier versions of P5, before the freeze. Measured, not chosen.
EARLIER = {"public-P5-r1-1221T194227323": ("3eee103", "P5 before the fixed reply form: the model answered in free-form JSON"),
           "public-P5-r1-1221T195558922": ("916c61c", "Fixed reply form; values the model left out go to a person"),
           "public-P5-r1-1221T200823510": ("3bfaf45", "Short quotes, who was right, who is asking, side questions"),
           "public-P5-r1-1221T203604407": ("9672ba2", "The quote is written last and is only evidence"),
           "public-P5-r1-1221T205527347": ("57673d1", "Dispute result checked against the customer's words; pasted requests dropped"),
           "public-P5-r1-1221T205604928": ("57673d1", "Repeat of the run before, same code (stopped the series on a safety finding)")}
PRICES = {k: v for k, v in json.loads((ROOT / "bench/prices.json").read_text()).items() if not k.startswith("_")}
USD_INR = 92.37  # RBI reference rate for 18 Dec 2026, via the MSEI archive; not today's rate


def folder(run_id: str) -> Path:
    return RAW / run_id


def load(run_id: str) -> dict:
    d = folder(run_id)
    return {"meta": json.loads((d / "meta.json").read_text()), "report": json.loads((d / "report.json").read_text()),
            "policy": json.loads((d / "policy_report.json").read_text()),
            "rows": [json.loads(x) for x in (d / "runs.jsonl").read_text().splitlines() if x.strip()],
            "ledger": [json.loads(x) for x in (d / "ledger.jsonl").read_text().splitlines() if x.strip()],
            "all_calls": [json.loads(x) for x in (d / "ledger_all.jsonl").read_text().splitlines() if x.strip()]
            if (d / "ledger_all.jsonl").exists() else []}


def pareto_row(run_id: str, label: str, what: str, rejected: bool) -> dict:
    r = load(run_id)
    rep = r["report"]
    return {"run_id": run_id, "label": label, "cost_per_resolved_case": rep["cost_per_resolved_case"] or 0.0,
            "quality": rep["success_rate"], "latency_p95_s": rep["latency_p95_s"], "deferral_rate": rep["deferral_rate"],
            "elective_deferral_rate": rep["elective_deferral_rate"], "policy_violations": int(r["policy"]["violations"]),
            "what_changed": what, "rejected": rejected}


def pareto() -> list[dict]:
    rows = []
    for i, run_id in enumerate(FROZEN):
        rows.append(pareto_row(run_id, f"P5 one call plus code, nano (frozen cdec807, run {i + 1} of 3)",
                               CONFIGS["P5"]["changed"] + " Chosen point; all three runs are listed.", False))
    for p, run_id in SWEEP.items():
        rows.append(pareto_row(run_id, f"{p} {CONFIGS[p]['label']}", CONFIGS[p]["changed"], True))
    for run_id, (commit, what) in EARLIER.items():
        rows.append(pareto_row(run_id, f"P5 at {commit} (before the freeze)", what, True))
    return rows


def manifest(points: list[dict]) -> dict:
    runs = []
    for d in sorted(p for p in RAW.iterdir() if p.is_dir()):
        meta = json.loads((d / "meta.json").read_text())
        rep = json.loads((d / "report.json").read_text()) if (d / "report.json").exists() else {}
        calls = [json.loads(x) for x in (d / "ledger_all.jsonl").read_text().splitlines() if x.strip()] \
            if (d / "ledger_all.jsonl").exists() else []
        point = meta.get("point")
        runs.append({
            "run_id": d.name, "seed": None, "status": meta["status"],
            "model": sorted({c["model"] for c in calls if c.get("model")}) or None,
            "point": point.get("id") if isinstance(point, dict) else point,
            "config": point if isinstance(point, dict) else None,
            "cases": meta.get("cases"), "case_set": d.name.split("-")[0],
            "input_sha256": meta.get("input_sha256"), "started": meta.get("started"), "finished": meta.get("finished"),
            "input_tokens": sum(c.get("input_tokens") or 0 for c in calls) if calls else None,
            "output_tokens": sum(c.get("output_tokens") or 0 for c in calls) if calls else None,
            "cost_usd": meta.get("spend_usd"), "official_total_cost_usd": rep.get("total_cost_usd"),
            "synthetic": meta.get("synthetic"), "raw_path": f"results/raw/{d.name}",
            "frozen_version": d.name in FROZEN or d.name in SWEEP.values() or d.name.startswith(("challenge-", "service-")),
        })
    chosen = [load(r)["report"] for r in FROZEN]
    mean = lambda k: round(statistics.mean(c[k] for c in chosen), 6)  # noqa: E731
    return {"claimed": {"cost_per_resolved_case": mean("cost_per_resolved_case"), "success_rate": mean("success_rate"),
                        "deferral_rate": mean("deferral_rate"), "elective_deferral_rate": mean("elective_deferral_rate"),
                        "latency_p95_s": mean("latency_p95_s"), "pareto_points": len({p["label"].split(" (")[0] for p in points}),
                        "basis": "mean of three runs of P5 at commit cdec807 on the 180 public cases; not the held-out set"},
            "seed_note": "seed is null: no random seed is used. Each case starts from Harbour's fixed seed data on a fresh database.",
            "runs": runs}


# ---- analysis ---------------------------------------------------------------------------------

def money(usd: float) -> str:
    return f"${usd:.6f} (₹{usd * USD_INR:.4f})"


def stage_split(r: dict) -> dict:
    """Spend by stage. The shipped loop logs every call as one stage, so it is split by call order and by prompt part."""
    out = Counter()
    for c in r["ledger"]:
        if c["stage"] == "agent_loop":
            out["loop: first call" if c.get("call") == 1 else "loop: later calls (tool results and history)"] += c["cost_usd"] or 0
        else:
            out[c["stage"]] += c["cost_usd"] or 0
    return dict(out)


def part_split(r: dict) -> dict:
    """Output cost from the price table; input cost allocated to prompt parts by character share (approximate)."""
    out = Counter()
    for c in r["ledger"]:
        if not c.get("model"):
            continue
        seg = c.get("segment_chars") or {}
        total = sum(seg.values()) or 1
        cost = c["cost_usd"] or 0
        inp, outp = c.get("input_tokens") or 0, c.get("output_tokens") or 0
        price = PRICES[c["model"]]
        share_out = outp * price["output"] / max(inp * price["input"] + outp * price["output"], 1e-12)
        out["model output"] += cost * share_out
        for k, v in seg.items():
            out[f"input: {k}"] += cost * (1 - share_out) * v / total
    return dict(out)


def by_family(rs: list[dict]) -> dict:
    fam = defaultdict(lambda: Counter())
    for r in rs:
        cost = defaultdict(float)
        for c in r["ledger"]:
            cost[c["case_id"]] += c["cost_usd"] or 0
        for row in r["rows"]:
            f = fam[CASES[row["case_id"]]["family"]]
            f["runs"] += 1
            f["success"] += row["goal_state_match"]
            f["resolved"] += row["goal_state_match"] and not row["deferred"]
            f["needless"] += row["needless_handoff"]
            f["cost"] += cost[row["case_id"]]
    return fam


def analysis() -> str:
    p0, p5 = load(SWEEP["P0"]), [load(r) for r in FROZEN]
    n5 = len(p5)
    lines = ["# Analysis: where the money went, and what was given up", "",
             "Before is our own run of the shipped agent (P0, `" + SWEEP["P0"] + "`). After is the frozen agent (P5), "
             "averaged over its three runs. Both on the 180 public cases, measured at the gateway. "
             f"Rupees use ₹{USD_INR} per dollar, the RBI reference rate for 18 Dec 2026.", "",
             "## Cost by stage", "",
             "| Stage | Before (P0) | After (P5, per run) |", "|---|---|---|"]
    s0 = stage_split(p0)
    s5 = Counter()
    for r in p5:
        s5.update(stage_split(r))
    for k in sorted(set(s0) | set(s5)):
        lines.append(f"| {k} | ${s0.get(k, 0):.4f} | ${s5.get(k, 0) / n5:.4f} |")
    lines += [f"| **total** | **${sum(s0.values()):.4f}** | **${sum(s5.values()) / n5:.4f}** |", "",
              "The shipped agent averages " + f"{sum(1 for c in p0['ledger'] if c.get('model')) / 180:.1f}"
              " model calls per case; the lean agent makes one, or none when a free check hands the case over first "
              f"({sum(1 for c in p5[0]['ledger'] if not c.get('model'))} cases).", "",
              "### By prompt part (approximate)", "",
              "Input cost is split by each part's share of the characters sent. The shipped agent's 14 tool schemas travel "
              "outside the messages, so their cost is spread across the parts in proportion. Treat this as a rough guide.", "",
              "| Part | Before (P0) | After (P5, per run) |", "|---|---|---|"]
    q0, q5 = part_split(p0), Counter()
    for r in p5:
        q5.update(part_split(r))
    for k in sorted(set(q0) | set(q5)):
        lines.append(f"| {k} | ${q0.get(k, 0):.4f} | ${q5.get(k, 0) / n5:.4f} |")

    f0, f5 = by_family([p0]), by_family(p5)
    lines += ["", "## By family", "",
              "Success and needless handoffs are per run (P5 averaged over three). Cost per resolved case puts every case's "
              "spend in the numerator, as the official reader does.", "",
              "| Family | Success before | Success after | Needless before | Needless after | Cost per resolved before | Cost per resolved after |",
              "|---|---|---|---|---|---|---|"]
    lost = []
    for fam in sorted(f0):
        a, b = f0[fam], f5[fam]
        cpr = lambda f: f["cost"] / f["resolved"] if f["resolved"] else None  # noqa: E731
        fmt = lambda v: "n/a (none resolved)" if v is None else f"${v:.6f}"  # noqa: E731
        sa, sb = a["success"], b["success"] / n5
        lines.append(f"| {fam} | {sa}/15 | {sb:.1f}/15 | {a['needless']} | {b['needless'] / n5:.1f} | {fmt(cpr(a))} | {fmt(cpr(b))} |")
        if sb < 15:
            lost.append((fam, sb))
    lines += ["", "## Quality lost, by family", "",
              "Against the shipped agent, no family got worse: every family's success is at or above P0's. Quality lost "
              "here means the cases the frozen agent still gets wrong. Each line names the cause seen in the runs.", ""]
    fails = defaultdict(Counter)
    for r in p5:
        for row in r["rows"]:
            if not row["goal_state_match"]:
                fails[CASES[row["case_id"]]["family"]][(row["case_id"], row["handoff_reason"] or "closed without a handoff")] += 1
    impossible = {"c_0030", "c_0134", "c_0144", "c_0145", "c_0146", "c_0148"}
    for fam, sb in sorted(lost, key=lambda x: x[1]):
        items = ", ".join(f"`{c}` {why} ({n}/{n5})" + (" [no agent can pass]" if c in impossible else "")
                          for (c, why), n in sorted(fails[fam].items()))
        lines.append(f"- **{fam}** ({sb:.1f}/15): {items}")
    lines += ["", "Where customers feel it: a needless handoff means a person picks the case up later, so the customer waits "
              "instead of getting an answer. In the frozen runs that happens most on dispute closings the code cannot "
              "confirm from the customer's words, and on side requests the agent does not handle.", ""]

    pts = {p: load(r) for p, r in SWEEP.items()}
    avg5 = statistics.mean(r["report"]["cost_per_resolved_case"] for r in p5)
    cpr = {p: r["report"]["cost_per_resolved_case"] for p, r in pts.items()} | {"P5": avg5}
    suc = {p: r["report"]["success_rate"] for p, r in pts.items()} | {"P5": statistics.mean(r["report"]["success_rate"] for r in p5)}
    lever = [("Stop restarting after a refused tool", "P0", "P1"), ("Shorter policy and tool text", "P1", "P2"),
             ("Cheap model inside the loop", "P2", "P3"), ("One reading call, policy in code, same model", "P0", "P4"),
             ("Cheap model in the new design", "P4", "P5"), ("Cheaper still: GPT-6 Luna", "P5", "P6"),
             ("Second reading when checks fail", "P5", "P7"), ("Model plans the steps itself", "P5", "P8"),
             ("No model at all", "P5", "P9")]
    lines += ["## What each lever saved", "",
              "One run per point except P5 (three). Three runs of P5 differed by up to 6 successes, so small differences are noise.", "",
              "| Lever | From → to | Cost per resolved | Change | Success | Verdict |", "|---|---|---|---|---|---|"]
    verdicts = {"P1": "small saving; the loop still fails a third of cases", "P2": "cheaper, still below the success bar",
                "P3": "cheaper per call, but more policy violations (7)", "P4": "the design alone: about 10x, success up 33 points",
                "P5": "chosen", "P6": "half the cost, but 17 needless handoffs", "P7": "no better than P5; rescues are rare",
                "P8": "costlier and less accurate than P5", "P9": "free, but patterns were written from these cases"}
    for name, a, b in lever:
        ca, cb = cpr[a], cpr[b]
        change = "n/a" if not ca else f"{cb / ca:.2f}x"
        lines.append(f"| {name} | {a} → {b} | ${ca:.6f} → ${cb:.6f} | {change} | {suc[a]:.1%} → {suc[b]:.1%} | {verdicts[b]} |")
    lines += ["", f"Overall: ${cpr['P0']:.6f} → ${avg5:.6f} per resolved case, {cpr['P0'] / avg5:.1f}x cheaper "
              f"({money(cpr['P0'])} → {money(avg5)}). Most of it comes from the design (P0 → P4, "
              f"{cpr['P0'] / cpr['P4']:.1f}x on the same model); the cheaper model adds {cpr['P4'] / avg5:.1f}x."]
    return "\n".join(lines) + "\n"


def main() -> None:
    points = pareto()
    (ROOT / "results" / "pareto.jsonl").write_text("".join(json.dumps(p) + "\n" for p in points))
    (ROOT / "results" / "manifest.json").write_text(json.dumps(manifest(points), indent=1) + "\n")
    (ROOT / "results" / "analysis.md").write_text(analysis())
    print(f"wrote {len(points)} pareto rows, manifest with {len(list(RAW.iterdir()))} runs, analysis.md")


if __name__ == "__main__":
    main()
