"""The shipped HTTP surface with the lean agent behind it. `python -m lean.service`."""
from . import ROOT  # noqa: F401
from harbour import service as shipped

from . import agent

shipped.agent = agent  # same POST /case contract; only run_case changes

if __name__ == "__main__":
    shipped.main()
