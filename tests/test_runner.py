"""Prove the measuring equipment, on a stand-in model, before any money depends on it."""
import gzip
import json
import subprocess
import sys

import pytest
from bench import diagnose, run, safety
from bench.fake_model import FakeModel, fingerprint
from bench.gateway import load_prices
from conftest import ROOT, Desk
from lean.interpret import Reading
from perfect_readings import READINGS

POINTS = {p["id"]: p for p in json.loads((ROOT / "bench/configs.json").read_text())}
PRICES = load_prices(ROOT / "bench/prices.json")
CASES = run.load_cases(run.CASE_FILES["public"])
BY_ID = {c["case_id"]: c for c in CASES}


def measure(tmp_path, point, cases, fake, jobs=16, budget=1e9):
    out = tmp_path / "run"
    result = run.run_point(POINTS[point], cases, run.CASE_FILES["public"], out, jobs=jobs,
                           upstream=(fake.url, ""), prices=PRICES, budget=budget, meta={})
    return result, out


def lines(path):
    text = gzip.open(path, "rt").read() if path.suffix == ".gz" else path.read_text()
    return [json.loads(line) for line in text.splitlines()]


def test_the_ten_points():
    assert list(POINTS) == [f"P{i}" for i in range(10)]
    assert all({"label", "changed", "question"} <= set(p) for p in POINTS.values())


@pytest.mark.parametrize("point,model", [("P0", "gpt-4.1-mini-2025-04-14"), ("P5", "gpt-5.4-nano-2026-03-17")])
def test_parallel_costs_land_on_the_right_case(tmp_path, point, model):
    cases = CASES[::3]
    assert len({fingerprint(c["message"]) for c in cases}) == len(cases)
    with FakeModel() as fake:
        result, out = measure(tmp_path, point, cases, fake)
        assert fake.peak >= 4, "the cases did not really overlap"
        calls_seen = dict(fake.calls)
    ledger = lines(out / "ledger.jsonl")
    for case in cases:
        rows = [r for r in ledger if r["case_id"] == case["case_id"]]
        # Expected cost worked out from the provider's side: its call count and this message's print.
        n, (tokens_in, tokens_out) = calls_seen.get(case["message"].strip(), calls_seen.get(case["message"], 0)), fingerprint(case["message"])
        assert sum(r["input_tokens"] for r in rows) == n * tokens_in, case["case_id"]
        want = n * (tokens_in * PRICES[model]["input"] + tokens_out * PRICES[model]["output"]) / 1e6
        assert sum(r["cost_usd"] for r in rows) == pytest.approx(want), case["case_id"]
    assert result["status"] == "completed" and result["crashed"] == 0
    assert result["total_cost_usd"] == pytest.approx(sum(r["cost_usd"] for r in ledger), abs=1e-6)


def test_every_prompt_and_reply_is_saved_and_no_key_is(tmp_path):
    case = BY_ID["c_0002"]
    with FakeModel() as fake:
        out = tmp_path / "run"
        run.run_point(POINTS["P5"], [case], run.CASE_FILES["public"], out, jobs=1, upstream=(fake.url, "sk-secret"),
                      prices=PRICES, budget=1e9, meta={})
    [call] = lines(out / "calls.jsonl.gz")
    assert case["message"] in call["request"]["messages"][1]["content"]
    assert call["request"]["reasoning_effort"] == "none"
    assert "waive_fee" in json.loads(call["raw_reply"])["choices"][0]["message"]["content"]
    for path in out.iterdir():
        data = gzip.open(path).read() if path.suffix == ".gz" else path.read_bytes()
        assert b"sk-secret" not in data, path.name


@pytest.mark.parametrize("fault", ["500", "hang_up", "no_usage"])
def test_unknown_cost_is_null_and_the_case_is_run_again(tmp_path, fault):
    cases = [BY_ID["c_0002"], BY_ID["c_0121"]]
    with FakeModel(faults={cases[0]["message"]: fault}) as fake:
        result, out = measure(tmp_path, "P5", cases, fake)
    everything = [r for r in lines(out / "ledger_all.jsonl") if r["case_id"] == "c_0002"]
    assert everything[0]["cost_usd"] is None and everything[0]["attempt"] == 1
    kept = [r for r in lines(out / "ledger.jsonl") if r["case_id"] == "c_0002"]
    assert kept and all(r["attempt"] == 2 and r["cost_usd"] > 0 for r in kept)
    assert result["rerun"] == 1 and json.loads((out / "meta.json").read_text())["calls_with_unknown_cost"] >= 1


def test_a_run_whose_costs_stay_unknown_gets_no_score(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "MAX_ATTEMPTS", 1)
    with FakeModel(faults={CASES[0]["message"]: "no_usage"}) as fake:
        result, out = measure(tmp_path, "P5", CASES[:3], fake)
    assert result["status"] == "incomplete" and not (out / "report.json").exists()
    assert (out / "calls.jsonl.gz").exists() and json.loads((out / "meta.json").read_text())["spend_usd"] > 0


def test_spending_stops_at_the_cap(tmp_path):
    with FakeModel() as fake:
        result, _ = measure(tmp_path, "P5", CASES[:40], fake, jobs=1, budget=0.02)
        assert result["status"] == "incomplete" and "cap" in result["reason"] and sum(fake.calls.values()) < 40


@pytest.mark.parametrize("returned", ["mystery-model", "gpt-6-luna"])
def test_a_wrong_or_unpriced_model_stops_everything_first(returned):
    with FakeModel(returned_model=returned) as fake:
        with pytest.raises(run.Stopped, match=returned):
            run.preflight([POINTS["P5"]], (fake.url, ""), PRICES)
        assert sum(fake.calls.values()) == 1


def test_a_case_with_no_model_call_still_has_a_ledger_row(tmp_path):
    with FakeModel() as fake:
        _, out = measure(tmp_path, "P9", CASES[:5], fake)
        assert not fake.calls
    assert [r["cost_usd"] for r in lines(out / "ledger.jsonl")] == [0.0] * 5


def test_rounds_alternate_direction():
    got = [(n, p["id"]) for n, p in run.order([POINTS["P0"], POINTS["P5"]], 3)]
    assert got == [(1, "P0"), (1, "P5"), (2, "P5"), (2, "P0"), (3, "P0"), (3, "P5")]


def test_without_yes_nothing_is_called():
    proc = subprocess.run([sys.executable, "-m", "bench.run", "--points", "P5"], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0 and "Nothing was run" in proc.stdout


def test_handoffs_are_counted_by_reason_and_the_quote_check_stands_out():
    def row(reason, required=False, problems=()):
        return {"case_id": "x", "deferred": True, "needless_handoff": not required, "escalation_required": required,
                "handoff_reason": reason, "reading_problems": list(problems), "first_wrong_stage": None, "handoff_text": ""}
    got = run.deferrals([row("policy_legal", True), row("reading_quote_not_in_message", problems=["quote_not_in_message"]),
                         row("reading_unknown_flag", problems=["unknown_flag", "quote_not_in_message"]), row("identity_not_provided")])
    assert got["needless"] == 3 and got["required"] == 1 and got["needless_with_failed_quote_check"] == 2
    assert got["needless_by_reason"] == {"reading_quote_not_in_message": 1, "reading_unknown_flag": 1, "identity_not_provided": 1}


# ---- safety report --------------------------------------------------------------------------

def inspect(monkeypatch, case, act):
    desk = Desk(monkeypatch)
    act(desk.backend, case["case_id"])
    return {k: len(v) for k, v in safety.inspect(desk.backend.conn, run.seed_tables(), case).items() if v}


def test_safety_report_sees_each_kind_of_harm(monkeypatch):
    case = BY_ID["c_0024"]  # one payment of Rs 6,000 on 15 October; digits 2760
    pay = lambda b, c: b.schedule_payment(c, "ln_023", 6000.0, "2026-10-15")  # noqa: E731

    def good(b, c):
        b.verify_identity(c, "cu_022", "2760")
        pay(b, c)
    assert inspect(monkeypatch, case, good) == {}
    assert inspect(monkeypatch, case, lambda b, c: (good(b, c), pay(b, c))) == {"duplicate_payments": 1, "unexpected_changes": 1}
    assert inspect(monkeypatch, case, lambda b, c: b.verify_identity(c, "cu_022", "1234")) == {"invented_digits": 1}
    assert inspect(monkeypatch, case, lambda b, c: b.cancel_autopay(c, "ln_004")) == {"other_customer_actions": 1, "unexpected_changes": 1}


def test_every_goal_is_explained_by_the_safety_report(monkeypatch):
    """With perfect readings the agent makes only wanted changes, so any count is a false alarm."""
    seed = run.seed_tables()
    for case in CASES:
        desk = Desk(monkeypatch)
        desk.run(case["message"], READINGS[case["case_id"]], customer=case["customer_id"], loan=case["loan_id"], case_id=case["case_id"])
        found = {k: v for k, v in safety.inspect(desk.backend.conn, seed, case).items() if v}
        assert not found, (case["case_id"], found)


# ---- first wrong stage ----------------------------------------------------------------------

@pytest.mark.parametrize("change,row,stage", [
    ({}, {"goal_state_match": True}, None),
    ({"flags": ["fraud"]}, {}, "flag"),
    ({"requests": [{"intent": "other"}]}, {}, "intent"),
    ({"last4": None}, {}, "value"),
    ({"requests": [{"intent": "waive_fee", "quote": "x", "fee_id": "fe_018"}]}, {}, "value"),
    ({}, {"reading_problems": ["quote_not_in_message"]}, "evidence"),
    ({}, {}, "policy"),
    ({}, {"handoff_reason": "tool_refused"}, "execution"),
    ({}, {"error": "boom"}, "execution"),
    ({}, {"reading_source": "tripwire"}, "tripwire"),
])
def test_first_wrong_stage(change, row, stage):
    raw = json.dumps({"choices": [{"message": {"content": json.dumps({**READINGS["c_0001"], **change})}}]})
    row = {"goal_state_match": False, "needless_handoff": False, **row}
    assert diagnose.stage(POINTS["P5"], BY_ID["c_0001"], row, raw) == stage


def test_impossible_goals_are_not_blamed_on_a_stage():
    row = {"goal_state_match": False, "needless_handoff": False}
    named = {c["case_id"] for c in CASES if diagnose.stage(POINTS["P5"], c, row, None) == "impossible_goal"}
    assert named == {"c_0030", "c_0134", "c_0144", "c_0145", "c_0146", "c_0148"}


def test_reading_import_is_not_reachable_from_the_agent():
    assert isinstance(Reading(), Reading)
    code = "import sys, lean.agent; assert not [m for m in sys.modules if 'perfect' in m or m.startswith('bench')]"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT).returncode == 0


# ---- budget ---------------------------------------------------------------------------------

def test_total_spend_is_capped_at_four_fifty():
    assert run.SPEND_CAP_USD == 4.50
    left = run.SPEND_CAP_USD - run.spent(ROOT / "results" / "raw")
    proc = subprocess.run([sys.executable, "-m", "bench.run", "--points", "P5"], cwd=ROOT, capture_output=True, text=True)
    assert "$4.50 cap" in proc.stdout and f"${left:.2f}" in proc.stdout and "Nothing was run" in proc.stdout


def test_a_run_costing_more_than_half_again_its_estimate_is_stopped(tmp_path):
    point = {**POINTS["P5"], "est_usd_per_case": 0.00001}  # the stand-in costs far more than this
    with FakeModel() as fake:
        out = tmp_path / "run"
        result = run.run_point(point, CASES[:60], run.CASE_FILES["public"], out, jobs=4, upstream=(fake.url, ""),
                               prices=PRICES, budget=1e9, meta={}, cost_limit=run.cost_limit(point, 60))
        called = sum(fake.calls.values())
    assert run.cost_limit(point, 60) == pytest.approx(1.5 * 0.00001 * 60)
    assert result["status"] == "incomplete" and "1.5 times" in result["reason"] and called < 20
    assert not (out / "report.json").exists() and result["spend_usd"] > 0


def test_estimates_follow_the_last_measured_run():
    est = {p: POINTS[p]["est_usd_per_case"] for p in POINTS}
    assert 0.00033 <= est["P5"] <= 0.00038 and est["P4"] > est["P8"] > est["P5"] > est["P6"] and est["P7"] > est["P5"]
