"""The real entry point (python -m lean.service, POST /case) gives what bench/run.py measures."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_service_matches_the_runner_on_the_stand_in_model():
    proc = subprocess.run([sys.executable, "scripts/service_check.py"], cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0 and proc.stdout.rstrip().endswith("SAME"), proc.stdout[-2000:] + proc.stderr[-2000:]
