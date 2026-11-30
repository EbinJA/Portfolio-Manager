"""Portfolio rebalancing assistant.

``models`` and ``engine`` are pure and dependency-free.  ``market_data``,
``sec``, and ``server`` need the optional network dependencies declared in
``pyproject.toml``; they are imported on demand so the engine keeps working
without them.
"""

from .engine import compute_drift, compute_weights, needs_rebalance, rebalance_plan
from .models import Holding, Portfolio, TargetAllocation, load_portfolio

__all__ = [
    "Holding",
    "Portfolio",
    "TargetAllocation",
    "load_portfolio",
    "compute_weights",
    "compute_drift",
    "needs_rebalance",
    "rebalance_plan",
]
