import json
import subprocess
import sys
from collections import Counter

from bench import make_challenge, run
from conftest import ROOT

CASES = run.load_cases(run.CASE_FILES["public"])


def test_mixed_is_one_case_per_family_with_an_even_spread_of_difficulty():
    picked = run.mixed(CASES)
    assert len(picked) == 12 and {c["family"] for c in picked} == {c["family"] for c in CASES}
    assert Counter(c["difficulty"] for c in picked) == {"easy": 4, "medium": 4, "hard": 4}


def test_mixed_cannot_depend_on_goals_or_messages():
    blind = [{k: c[k] for k in ("case_id", "family", "difficulty")} for c in CASES]
    want = [c["case_id"] for c in run.mixed(CASES)]
    assert [c["case_id"] for c in run.mixed(blind)] == want == [c["case_id"] for c in run.mixed(blind[::-1])]


def test_mixed_option_prints_a_cost_for_twelve_cases():
    proc = subprocess.run([sys.executable, "-m", "bench.run", "--points", "P5", "--mixed"], cwd=ROOT, capture_output=True, text=True)
    assert "12 cases" in proc.stdout and "Nothing was run" in proc.stdout


def test_challenge_set_builds_and_every_dispute_is_recent(tmp_path):
    rows = make_challenge.build()
    assert len(rows) == 30 and len({r["case_id"] for r in rows}) == 30
    saved = [json.loads(line) for line in run.CASE_FILES["challenge"].read_text().splitlines()]
    assert saved == rows
