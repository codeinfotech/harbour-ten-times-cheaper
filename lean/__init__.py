"""Lean Harbour: one cheap model call to interpret, deterministic code to decide."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_OP01 = ROOT / "vendor" / "references" / "OP-01"
if str(_OP01) not in sys.path:  # the vendored, unmodified `harbour` package
    sys.path.insert(0, str(_OP01))
