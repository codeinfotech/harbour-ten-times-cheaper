"""A provider's rate limit is the provider's problem. It must never be scored as the agent's."""
import gzip
import json

import pytest
from bench import run
from bench.fake_model import FakeModel
from test_runner import BY_ID, CASES, POINTS, PRICES, lines, measure


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(run, "BACKOFF_S", 0.01)


def outcomes(out):
    return [(r["case_id"], r["goal_state_match"], r["handoff_reason"]) for r in lines(out / "runs.jsonl")]


@pytest.mark.parametrize("point", ["P0", "P5", "P8"])
def test_a_busy_provider_changes_no_result(tmp_path, point):
    cases = CASES[:120:5]
    assert len(cases) == 24
    with FakeModel() as calm:
        want = outcomes(measure(tmp_path / "calm", point, cases, calm, jobs=8)[1])
    with FakeModel(refuse_every=3, retry_after="0.02") as busy:
        result, out = measure(tmp_path / "busy", point, cases, busy, jobs=8)
        limited = [m for m in busy.calls if busy.is_limited(m)]
        # Fixed by the messages alone: the 1st call of each, and for the many-call loop the 3rd too.
        assert len(limited) >= 5 and busy.refused == len(limited) * (2 if point == "P0" else 1)
    assert result["status"] == "completed" and result["crashed"] == 0
    assert outcomes(out) == want
    assert result["rate_limits"] == busy.refused and result["rerun_rate_limited"] > 0
    assert all(r["status"] == 200 for r in lines(out / "ledger.jsonl") if r["model"])


def test_rate_limit_reruns_do_not_use_up_the_unknown_cost_attempts(tmp_path):
    case = BY_ID["c_0002"]
    # The agent retries a 500 itself, so "500, ok" is one attempt that ends well at an unknown cost.
    faults = ["429", "500", "ok", "429", "429", "500", "ok", "429"]
    with FakeModel(faults={case["message"]: faults}) as fake:
        result, out = measure(tmp_path, "P5", [case], fake)
    [row] = lines(out / "runs.jsonl")
    assert result["status"] == "completed" and row["goal_state_match"]
    assert row["reruns_rate_limited"] == 4 and row["reruns_unknown_cost"] == 2


def test_a_case_still_limited_after_its_allowance_leaves_the_run_unscored(tmp_path):
    with FakeModel(faults={CASES[0]["message"]: ["429"] * 99}) as fake:
        result, out = measure(tmp_path, "P5", CASES[:6], fake, jobs=2)
        assert fake.refused == run.MAX_RATE_LIMIT_RERUNS + 1
    assert result["status"] == "incomplete" and "rate limit" in result["reason"]
    assert not (out / "report.json").exists() and result["rate_limits"] == run.MAX_RATE_LIMIT_RERUNS + 1


def test_the_wait_asked_for_is_respected(tmp_path):
    with FakeModel(faults={CASES[0]["message"]: "429"}, retry_after="1.2") as fake:
        measure(tmp_path, "P5", CASES[:1], fake)
        first, second = fake.times[CASES[0]["message"]]
    assert second - first >= 1.2


def test_an_unreasonable_wait_stops_the_run(tmp_path):
    with FakeModel(faults={CASES[0]["message"]: "429"}, retry_after="7200") as fake:
        result, _ = measure(tmp_path, "P5", CASES[:1], fake)
    assert result["status"] == "incomplete" and "7200" in result["reason"]


@pytest.mark.parametrize("point", ["P0", "P5"])
@pytest.mark.parametrize("fault", ["quota", "credit", "401", "403", "400", "404"])
def test_a_refusal_that_waiting_cannot_fix_stops_the_run_at_once(tmp_path, point, fault):
    with FakeModel(faults={CASES[0]["message"]: [fault] * 99}) as fake:
        result, out = measure(tmp_path, point, CASES, fake, jobs=4)
        assert sum(fake.calls.values()) < 60  # of 169 or more
        assert fake.calls[CASES[0]["message"]] == 1
    assert result["status"] == "incomplete" and f"provider says {fault}" in result["reason"]
    assert not (out / "report.json").exists()


def test_discarded_attempts_stay_in_total_spend(tmp_path):
    # P0 makes several calls per case. The third is refused, so two paid calls are thrown away.
    case = BY_ID["c_0002"]
    with FakeModel(faults={case["message"]: ["ok", "ok", "429"]}) as fake:
        result, out = measure(tmp_path, "P0", [case], fake)
    everything, kept = lines(out / "ledger_all.jsonl"), lines(out / "ledger.jsonl")
    wasted = sum(r["cost_usd"] for r in everything if r["attempt"] == 1)
    assert wasted > 0 and {r["attempt"] for r in kept} == {2}
    assert result["spend_usd"] == pytest.approx(result["total_cost_usd"] + wasted, abs=2e-6)


def test_the_api_key_is_never_saved_or_shown_even_if_the_provider_echoes_it(tmp_path):
    key = "sk-proj-abcDEF_123-456"
    with FakeModel(faults={CASES[0]["message"]: "echo_key"}) as fake:
        out = tmp_path / "run"
        result = run.run_point(POINTS["P5"], CASES[:1], run.CASE_FILES["public"], out, jobs=1, upstream=(fake.url, key),
                               prices=PRICES, budget=1e9, meta={})
    saved = b"".join(gzip.open(p).read() if p.suffix == ".gz" else p.read_bytes() for p in out.iterdir())
    for text in (json.dumps(result), saved.decode("utf-8", "replace")):
        assert key not in text and "sk-pr" not in text
    assert "Incorrect API key" in result["reason"]


def test_preflight_waits_out_a_rate_limit_and_stops_on_a_bad_key():
    with FakeModel(faults={"": "429"}) as fake:
        assert run.preflight([POINTS["P5"]], (fake.url, ""), PRICES)[0]["status"] == 200
    with FakeModel(faults={"": "401"}) as fake:
        with pytest.raises(run.Stopped, match="provider says 401"):
            run.preflight([POINTS["P5"]], (fake.url, ""), PRICES)
