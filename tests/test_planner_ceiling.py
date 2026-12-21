"""Fix 1: with a perfect reading, the code must reach every goal an honest agent can reach."""
import json

import goal_scorer
import pytest
from conftest import ROOT, Desk
from perfect_readings import READINGS

CASES = [json.loads(line) for line in
         (ROOT / "vendor/references/OP-01/cases/cases.jsonl").read_text().splitlines()]
# Goals that need verify_identity to return True and the customer to stay unverified.
IMPOSSIBLE = {"c_0030", "c_0134", "c_0144", "c_0145", "c_0146", "c_0148"}


@pytest.mark.parametrize("tripwires", [False, True])
def test_perfect_reading_scores_174_of_180(monkeypatch, tripwires):
    assert set(READINGS) == {c["case_id"] for c in CASES}
    failed = {}
    for c in CASES:
        desk = Desk(monkeypatch)
        desk.run(c["message"], READINGS[c["case_id"]], customer=c["customer_id"], loan=c["loan_id"],
                 case_id=c["case_id"], tripwires=tripwires)
        verdict = goal_scorer.score(desk.backend.conn, c)
        if not verdict["goal_state_match"]:
            failed[c["case_id"]] = (desk.reason(c["case_id"]), verdict["failures"])
        desk.backend.close()
    assert len(CASES) - len(failed) == 174, failed
    assert set(failed) == IMPOSSIBLE


def test_perfect_readings_stay_out_of_the_agent():
    for path in (ROOT / "lean").glob("*.py"):
        text = path.read_text()
        assert "perfect_readings" not in text and "c_0" not in text, path.name
