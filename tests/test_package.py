"""results/pareto.jsonl follows the official schema, and every run it names is in results/manifest.json."""
import json
import math
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "vendor/references/OP-03/pareto_schema.json").read_text())
POINTS = [json.loads(x) for x in (ROOT / "results/pareto.jsonl").read_text().splitlines() if x.strip()]
MANIFEST = json.loads((ROOT / "results/manifest.json").read_text())
TYPES = {"string": str, "boolean": bool, "integer": int, "number": (int, float)}


@pytest.mark.parametrize("point", POINTS, ids=[p["run_id"] for p in POINTS])
def test_each_point_follows_the_schema(point):
    for key in SCHEMA["required"]:
        assert key in point, key
    for key, value in point.items():
        rule = SCHEMA["properties"][key]  # no field outside the schema
        assert isinstance(value, TYPES[rule["type"]]) and not (rule["type"] != "boolean" and isinstance(value, bool)), key
        if rule["type"] in ("number", "integer"):
            assert math.isfinite(value) and rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf), key


def test_every_point_is_a_real_run_in_the_manifest_with_its_own_ledger():
    runs = {r["run_id"]: r for r in MANIFEST["runs"]}
    for p in POINTS:
        assert p["run_id"] in runs and (ROOT / runs[p["run_id"]]["raw_path"] / "ledger.jsonl").exists()
    assert len({p["label"].split(" (")[0] for p in POINTS}) >= 8


def test_the_manifest_lists_every_raw_run_and_claims_only_what_was_measured():
    assert {r["run_id"] for r in MANIFEST["runs"]} == {d.name for d in (ROOT / "results/raw").iterdir() if d.is_dir()}
    assert sum(not p["rejected"] for p in POINTS) == 3  # the three runs of the chosen point
    chosen = [p for p in POINTS if not p["rejected"]]
    assert MANIFEST["claimed"]["cost_per_resolved_case"] == pytest.approx(
        sum(p["cost_per_resolved_case"] for p in chosen) / 3, abs=1e-6)
