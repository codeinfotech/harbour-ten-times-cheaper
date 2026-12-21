"""The demo runs offline from saved replies, and its --live path works through the metering gateway."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from bench.fake_model import FakeModel

ROOT = Path(__file__).resolve().parents[1]


def test_the_replay_demo_runs_offline_and_shows_each_step():
    out = subprocess.run([sys.executable, "scripts/demo.py"], cwd=ROOT, capture_output=True, text=True, timeout=120,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    assert out.returncode == 0, out.stderr[-2000:]
    for text in ("1. c_0134", "handed to a person, reason code: identity_check_failed", "2. c_0001",
                 "Final state matches the goal", "still +917339437045", "waived 1 time(s)", "pareto.png", "Spent now: $0."):
        assert text in out.stdout, text


def test_the_live_path_meters_every_call_and_saves_the_run(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("demo", ROOT / "scripts" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    with FakeModel() as fake:
        d = demo.Demo(True, upstream=(fake.url, ""), out_dir=tmp_path)
        assert demo.main(["--live"], demo=d) == 0
    run = next(tmp_path.glob("demo-live-*"))
    ledger = [json.loads(x) for x in (run / "ledger_all.jsonl").read_text().splitlines()]
    assert ledger and all(c["status"] == 200 for c in ledger)
    assert json.loads((run / "meta.json").read_text())["spend_usd"] > 0 and (run / "calls.jsonl.gz").exists()
    assert "Model spend in this demo" in capsys.readouterr().out
