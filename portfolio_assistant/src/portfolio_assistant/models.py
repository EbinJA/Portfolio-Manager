"""Portfolio input models and the JSON loader.

Numbers use ``float`` rather than ``Decimal`` on purpose: the inputs arrive as
JSON numbers, the outputs must serialize straight back to JSON, and this is a
planning tool where comparisons already use tolerances.  Exact cent-level
accounting would be a separate concern and would need ``Decimal`` at the
boundaries.  The tolerances used here are:

* ``1e-6`` for "target weights sum to 1.0"
* ``1e-9`` for "this trade/share amount is effectively zero" (see engine.py)
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WEIGHT_TOLERANCE = 1e-6


def _normalize_ticker(value: Any) -> str:
    """Return an uppercase, whitespace-trimmed ticker or raise ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"ticker must be a non-empty string; got {value!r}")
    return value.strip().upper()


def _as_float(value: Any, label: str) -> float:
    """Convert a JSON number to float, rejecting bools and non-finite values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number; got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite; got {value!r}")
    return number


@dataclass
class Holding:
    """A number of shares of one ticker."""

    ticker: str
    shares: float

    def __post_init__(self) -> None:
        self.ticker = _normalize_ticker(self.ticker)
        self.shares = _as_float(self.shares, f"shares for {self.ticker}")
        if self.shares < 0:
            raise ValueError(
                f"shares for {self.ticker} must be >= 0; got {self.shares}"
            )


@dataclass
class TargetAllocation:
    """The fraction of total portfolio value that one ticker should occupy."""

    ticker: str
    target_weight: float

    def __post_init__(self) -> None:
        self.ticker = _normalize_ticker(self.ticker)
        self.target_weight = _as_float(
            self.target_weight, f"target_weight for {self.ticker}"
        )
        if not 0.0 <= self.target_weight <= 1.0:
            raise ValueError(
                f"target_weight for {self.ticker} must be between 0 and 1; "
                f"got {self.target_weight}"
            )


@dataclass
class Portfolio:
    """Current holdings, target weights, and uninvested cash."""

    holdings: list[Holding]
    targets: list[TargetAllocation]
    cash: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.holdings, list):
            raise ValueError("holdings must be a list of Holding objects")
        if not isinstance(self.targets, list):
            raise ValueError("targets must be a list of TargetAllocation objects")
        if not all(isinstance(item, Holding) for item in self.holdings):
            raise ValueError("holdings must contain only Holding objects")
        if not all(isinstance(item, TargetAllocation) for item in self.targets):
            raise ValueError("targets must contain only TargetAllocation objects")

        seen_holdings: set[str] = set()
        for holding in self.holdings:
            if holding.ticker in seen_holdings:
                raise ValueError(f"Duplicate holding ticker: {holding.ticker}")
            seen_holdings.add(holding.ticker)

        seen_targets: set[str] = set()
        for target in self.targets:
            if target.ticker in seen_targets:
                raise ValueError(f"Duplicate target ticker: {target.ticker}")
            seen_targets.add(target.ticker)

        self.cash = _as_float(self.cash, "cash")
        if self.cash < 0:
            raise ValueError(f"cash must be >= 0; got {self.cash}")

        total_weight = sum(target.target_weight for target in self.targets)
        if abs(total_weight - 1.0) > WEIGHT_TOLERANCE:
            details = ", ".join(
                f"{target.ticker}={target.target_weight:g}"
                for target in self.targets
            )
            raise ValueError(
                "Target weights must sum to 1.0 "
                f"(tolerance {WEIGHT_TOLERANCE:g}); got {total_weight:.6f}. "
                f"Targets: {details or '(none)'}"
            )


def load_portfolio(path: str | Path) -> Portfolio:
    """Read a portfolio from a JSON file.

    Expected shape::

        {
          "cash": 2500.0,
          "holdings": [{"ticker": "VTI", "shares": 120}],
          "targets": [{"ticker": "VTI", "target_weight": 0.45}]
        }

    Tickers are normalized to uppercase.  Validation errors are re-raised as
    ValueError with the file path and the offending item included.
    """
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read portfolio file {file_path}: {exc}") from exc

    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{file_path} is not valid JSON: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"{file_path} must contain a JSON object at the top level")

    raw_holdings = raw.get("holdings")
    raw_targets = raw.get("targets")
    if not isinstance(raw_holdings, list):
        raise ValueError(f"{file_path}: 'holdings' must be a list")
    if not isinstance(raw_targets, list):
        raise ValueError(f"{file_path}: 'targets' must be a list")

    holdings: list[Holding] = []
    for index, item in enumerate(raw_holdings):
        if not isinstance(item, dict):
            raise ValueError(f"{file_path}: holdings[{index}] must be an object")
        if "ticker" not in item or "shares" not in item:
            raise ValueError(
                f"{file_path}: holdings[{index}] must have 'ticker' and 'shares'"
            )
        try:
            holdings.append(Holding(ticker=item["ticker"], shares=item["shares"]))
        except ValueError as exc:
            raise ValueError(f"{file_path}: holdings[{index}]: {exc}") from exc

    targets: list[TargetAllocation] = []
    for index, item in enumerate(raw_targets):
        if not isinstance(item, dict):
            raise ValueError(f"{file_path}: targets[{index}] must be an object")
        if "ticker" not in item or "target_weight" not in item:
            raise ValueError(
                f"{file_path}: targets[{index}] must have 'ticker' and 'target_weight'"
            )
        try:
            targets.append(
                TargetAllocation(
                    ticker=item["ticker"], target_weight=item["target_weight"]
                )
            )
        except ValueError as exc:
            raise ValueError(f"{file_path}: targets[{index}]: {exc}") from exc

    try:
        return Portfolio(
            holdings=holdings,
            targets=targets,
            cash=raw.get("cash", 0.0),
        )
    except ValueError as exc:
        raise ValueError(f"{file_path}: {exc}") from exc
