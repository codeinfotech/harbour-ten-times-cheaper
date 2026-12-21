#!/usr/bin/env bash
# Reproduce the OP-03 results.
#
#   scripts/reproduce.sh --fake             every point on a stand-in model. No key, no network, no cost.
#                                           Proves the pipeline runs; the numbers mean nothing.
#   scripts/reproduce.sh --tests            our tests and Harbour's own unmodified tests (needs pytest)
#   scripts/reproduce.sh --report           rebuild results/summary.md, analysis.md, pareto.jsonl and
#                                           manifest.json from results/raw (pareto.png needs matplotlib)
#   scripts/reproduce.sh --point P5         print what one run of a point would cost, spend nothing
#   scripts/reproduce.sh --point P5 --yes   run it for real (needs LLM_API_KEY; spend cap in bench/run.py)
#
# Uses $PYTHON if set, else .venv/bin/python, else python3.11 or python3 (3.11 or newer).
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -n "${PYTHON:-}" ]]; then py="$PYTHON"
elif [[ -x .venv/bin/python ]]; then py=.venv/bin/python
elif command -v python3.11 >/dev/null; then py=python3.11
else py=python3; fi
[[ "$py" == */* ]] && py="$PWD/${py#./}"   # absolute, so it still works after a cd
"$py" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "needs Python 3.11 or newer: $py" >&2; exit 1; }

case "${1:-}" in
  --fake)
    shift
    exec env -u LLM_API_KEY -u LLM_BASE_URL "$py" -m bench.run --fake "$@" ;;
  --tests)
    "$py" -m pytest tests -q
    (cd vendor/references/OP-01 && "$py" -m pytest harbour/tests -q) ;;
  --report)
    "$py" scripts/summary.py >/dev/null
    "$py" scripts/package.py
    if python3 -c 'import matplotlib' 2>/dev/null; then python3 scripts/pareto.py; else echo "matplotlib not found: results/pareto.png left as it is"; fi ;;
  --point)
    [[ -n "${2:-}" ]] || { echo "usage: $0 --point P5 [--yes]" >&2; exit 1; }
    point="$2"; shift 2
    exec "$py" -m bench.run --points "$point" "$@" ;;
  *)
    sed -n '2,13p' "$0"; exit 1 ;;
esac
