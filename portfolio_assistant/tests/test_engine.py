"""Tests for the deterministic rebalancing engine.

Each test starts with the arithmetic written out by hand so the expected
numbers can be checked without running the code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from portfolio_assistant.engine import (
    compute_drift,
    compute_weights,
    needs_rebalance,
    rebalance_plan,
)
from portfolio_assistant.models import (
    Holding,
    Portfolio,
    TargetAllocation,
    load_portfolio,
)


def make_portfolio(
    holdings: dict[str, float],
    targets: dict[str, float],
    cash: float = 0.0,
) -> Portfolio:
    """Small helper so tests read like the hand calculations."""
    return Portfolio(
        holdings=[Holding(ticker, shares) for ticker, shares in holdings.items()],
        targets=[
            TargetAllocation(ticker, weight) for ticker, weight in targets.items()
        ],
        cash=cash,
    )


def apply_plan(portfolio: Portfolio, plan: dict) -> Portfolio:
    """Apply a plan's trades and return the resulting portfolio."""
    shares = {holding.ticker: holding.shares for holding in portfolio.holdings}
    cash = portfolio.cash

    for trade in plan["trades"]:
        ticker = trade["ticker"]
        if trade["action"] == "BUY":
            shares[ticker] = shares.get(ticker, 0.0) + trade["shares"]
            cash -= trade["estimated_value"]
        else:
            shares[ticker] -= trade["shares"]
            cash += trade["estimated_value"]

    holdings = [
        Holding(ticker, quantity)
        for ticker, quantity in shares.items()
        if quantity > 0
    ]
    cash = 0.0 if abs(cash) < 1e-9 else cash
    return Portfolio(holdings=holdings, targets=portfolio.targets, cash=cash)


# Hand calculation:
#   VTI: 10 * $100 = $1,000
#   BND:  5 * $100 = $  500
#   cash:            $  500
#   total:           $2,000
#   VTI weight = 1000 / 2000 = 0.50
#   BND weight =  500 / 2000 = 0.25
#   cash weight = 500 / 2000 = 0.25
#   0.50 + 0.25 + 0.25 = 1.00
def test_weights_sum_to_one_including_cash() -> None:
    portfolio = make_portfolio(
        {"VTI": 10, "BND": 5},
        {"VTI": 0.5, "BND": 0.5},
        cash=500,
    )
    weights = compute_weights(portfolio, {"VTI": 100, "BND": 100})

    assert weights["total_value"] == pytest.approx(2000)
    assert weights["holdings"]["VTI"]["weight"] == pytest.approx(0.50)
    assert weights["holdings"]["BND"]["weight"] == pytest.approx(0.25)
    assert weights["cash"]["weight"] == pytest.approx(0.25)

    total_weight = (
        sum(item["weight"] for item in weights["holdings"].values())
        + weights["cash"]["weight"]
    )
    assert total_weight == pytest.approx(1.0)


# Hand calculation:
#   VTI: 10 * $100 = $1,000  -> 0.50
#   BND: 10 * $100 = $1,000  -> 0.50
#   cash:            $    0
#   total:           $2,000
#   targets are 0.50 / 0.50, so both drifts are zero and no trades are needed.
def test_portfolio_already_at_target_has_no_drift_or_trades() -> None:
    portfolio = make_portfolio(
        {"VTI": 10, "BND": 10},
        {"VTI": 0.5, "BND": 0.5},
    )
    prices = {"VTI": 100, "BND": 100}

    drift = compute_drift(portfolio, prices)
    assert all(item["absolute_drift"] == pytest.approx(0.0) for item in drift)
    assert needs_rebalance(portfolio, prices) is False

    plan = rebalance_plan(portfolio, prices)
    assert plan["trades"] == []
    assert plan["leftover_cash"] == pytest.approx(0.0)


# Hand calculation:
#   VTI: 14 * $100 = $1,400
#   BND:  4 * $100 = $  400
#   cash:            $  200
#   total:           $2,000
#   current weights: VTI 0.70, BND 0.20, cash 0.10
#   target values:   VTI 0.60 * 2000 = $1,200 -> 12 shares (sell 2)
#                    BND 0.40 * 2000 = $  800 ->  8 shares (buy 4)
#   sell proceeds:   2 * $100 = $200
#   cash available:  $200 + $200 = $400
#   buy cost:        4 * $100 = $400
#   final: VTI 12 shares = $1,200 (0.60), BND 8 shares = $800 (0.40), cash $0
def test_plan_brings_every_weight_to_its_target() -> None:
    portfolio = make_portfolio(
        {"VTI": 14, "BND": 4},
        {"VTI": 0.6, "BND": 0.4},
        cash=200,
    )
    prices = {"VTI": 100, "BND": 100}

    plan = rebalance_plan(portfolio, prices)
    trades = {trade["ticker"]: trade for trade in plan["trades"]}

    assert trades["VTI"]["action"] == "SELL"
    assert trades["VTI"]["shares"] == pytest.approx(2)
    assert trades["BND"]["action"] == "BUY"
    assert trades["BND"]["shares"] == pytest.approx(4)
    assert plan["leftover_cash"] == pytest.approx(0.0)

    rebalanced = apply_plan(portfolio, plan)
    weights = compute_weights(rebalanced, prices)
    assert weights["holdings"]["VTI"]["weight"] == pytest.approx(0.60)
    assert weights["holdings"]["BND"]["weight"] == pytest.approx(0.40)
    assert weights["cash"]["weight"] == pytest.approx(0.0)


# Hand calculation:
#   total value is $10,000 in both cases, targets are 0.50 / 0.50.
#   Just below: VTI 54 * $100 = $5,400 -> 0.54, drift +0.04 (below 0.05).
#   Just above: VTI 56 * $100 = $5,600 -> 0.56, drift +0.06 (above 0.05).
def test_threshold_is_strictly_greater_than() -> None:
    below = make_portfolio(
        {"VTI": 54, "BND": 46},
        {"VTI": 0.5, "BND": 0.5},
    )
    above = make_portfolio(
        {"VTI": 56, "BND": 44},
        {"VTI": 0.5, "BND": 0.5},
    )
    prices = {"VTI": 100, "BND": 100}

    assert needs_rebalance(below, prices, abs_threshold=0.05) is False
    assert needs_rebalance(above, prices, abs_threshold=0.05) is True


# Hand calculation:
#   cash = $1,000, targets VTI 0.50 / BND 0.50, total value = $1,000.
#   target values are $500 each.
#   VTI at $30: 500 / 30 = 16.666... -> 16 whole shares = $480
#   BND at $20: 500 / 20 = 25         -> 25 whole shares = $500
#   total spent = $980, leftover cash = $1,000 - $980 = $20.
def test_whole_share_mode_reports_leftover_cash() -> None:
    portfolio = make_portfolio({}, {"VTI": 0.5, "BND": 0.5}, cash=1000)
    prices = {"VTI": 30, "BND": 20}

    plan = rebalance_plan(portfolio, prices, allow_fractional=False)
    trades = {trade["ticker"]: trade for trade in plan["trades"]}

    assert trades["VTI"]["shares"] == 16
    assert trades["BND"]["shares"] == 25
    assert sum(trade["estimated_value"] for trade in plan["trades"]) == pytest.approx(
        980
    )
    assert plan["leftover_cash"] == pytest.approx(20)


# Hand calculation:
#   VTI: 10 * $100 = $1,000
#   OLD:  5 * $100 = $  500
#   cash:            $    0
#   total:           $1,500
#   target VTI = 1.00, so target VTI value = $1,500 -> 15 shares (buy 5).
#   OLD has no target, so target weight 0 -> sell all 5 shares ($500).
#   The $500 from OLD funds the $500 VTI purchase; cash ends at $0.
def test_holding_without_a_target_is_fully_sold() -> None:
    portfolio = make_portfolio({"VTI": 10, "OLD": 5}, {"VTI": 1.0})
    prices = {"VTI": 100, "OLD": 100}

    plan = rebalance_plan(portfolio, prices)
    trades = {trade["ticker"]: trade for trade in plan["trades"]}

    assert trades["OLD"]["action"] == "SELL"
    assert trades["OLD"]["shares"] == pytest.approx(5)
    assert trades["VTI"]["action"] == "BUY"
    assert trades["VTI"]["shares"] == pytest.approx(5)

    rebalanced = apply_plan(portfolio, plan)
    assert all(holding.ticker != "OLD" for holding in rebalanced.holdings)
    assert compute_weights(rebalanced, prices)["holdings"]["VTI"]["weight"] == (
        pytest.approx(1.0)
    )


# Hand calculation:
#   cash = $1,000, no holdings, targets VTI 0.60 / BND 0.40.
#   total value = $1,000.
#   VTI target value = 0.60 * 1000 = $600 -> 6 shares at $100.
#   BND target value = 0.40 * 1000 = $400 -> 4 shares at $100.
#   total spent = $1,000, leftover cash = $0.
def test_target_without_a_holding_is_bought() -> None:
    portfolio = make_portfolio({}, {"VTI": 0.6, "BND": 0.4}, cash=1000)
    prices = {"VTI": 100, "BND": 100}

    plan = rebalance_plan(portfolio, prices)
    trades = {trade["ticker"]: trade for trade in plan["trades"]}

    assert trades["VTI"]["action"] == "BUY"
    assert trades["VTI"]["shares"] == pytest.approx(6)
    assert trades["BND"]["action"] == "BUY"
    assert trades["BND"]["shares"] == pytest.approx(4)
    assert plan["leftover_cash"] == pytest.approx(0.0)


# Hand calculation:
#   The portfolio holds VTI and targets VTI, so VTI needs a price.
#   Passing only a BND price must raise instead of assuming any VTI value.
def test_missing_price_raises_clear_error() -> None:
    portfolio = make_portfolio({"VTI": 10}, {"VTI": 1.0})

    with pytest.raises(ValueError, match="Missing price.*VTI"):
        compute_weights(portfolio, {"BND": 100})

    with pytest.raises(ValueError, match="Missing price.*VTI"):
        rebalance_plan(portfolio, {})


# Hand calculation:
#   A zero price would make every market value zero, so it is rejected rather
#   than silently treated as "free".
def test_zero_price_raises_clear_error() -> None:
    portfolio = make_portfolio({"VTI": 10}, {"VTI": 1.0})

    with pytest.raises(ValueError, match="positive number"):
        compute_weights(portfolio, {"VTI": 0})


# Hand calculation:
#   Each case below violates exactly one rule:
#   - 0.90 target weights do not sum to 1.00
#   - "VTI" and "vti" normalize to the same holding ticker
#   - "VTI" and "vti" normalize to the same target ticker
#   - -1 shares is negative
#   - -1 cash is negative
#   - 1.50 target weight is outside 0..1
def test_invalid_input_raises_value_error() -> None:
    with pytest.raises(ValueError, match="sum to 1.0"):
        Portfolio(
            holdings=[],
            targets=[TargetAllocation("VTI", 0.9)],
        )

    with pytest.raises(ValueError, match="Duplicate holding"):
        Portfolio(
            holdings=[Holding("VTI", 1), Holding("vti", 2)],
            targets=[TargetAllocation("VTI", 1.0)],
        )

    with pytest.raises(ValueError, match="Duplicate target"):
        Portfolio(
            holdings=[],
            targets=[
                TargetAllocation("VTI", 0.5),
                TargetAllocation("vti", 0.5),
            ],
        )

    with pytest.raises(ValueError, match="must be >= 0"):
        Holding("VTI", -1)

    with pytest.raises(ValueError, match="cash must be >= 0"):
        Portfolio(
            holdings=[],
            targets=[TargetAllocation("VTI", 1.0)],
            cash=-1,
        )

    with pytest.raises(ValueError, match="between 0 and 1"):
        TargetAllocation("VTI", 1.5)


# Hand calculation:
#   total = OLD $500 + cash $500 = $1,000.
#   OLD weight = 0.50, target = 0, absolute drift = +0.50.
#   Relative drift is undefined for a zero target, so it is None (JSON null).
#   VTI weight = 0, target = 1.00, absolute drift = -1.00,
#   relative drift = -1.00 / 1.00 = -1.00.
def test_relative_drift_is_none_for_zero_target() -> None:
    portfolio = make_portfolio({"OLD": 5}, {"VTI": 1.0}, cash=500)
    prices = {"OLD": 100, "VTI": 100}

    drift = {item["ticker"]: item for item in compute_drift(portfolio, prices)}

    assert drift["OLD"]["target_weight"] == 0.0
    assert drift["OLD"]["relative_drift"] is None
    assert drift["VTI"]["relative_drift"] == pytest.approx(-1.0)


# Hand calculation:
#   The JSON file has lowercase/mixed-case tickers, which must become uppercase.
#   cash = $100, one holding of 1 share, one target of weight 1.00.
def test_load_portfolio_normalizes_tickers(tmp_path: Path) -> None:
    path = tmp_path / "portfolio.json"
    path.write_text(
        json.dumps(
            {
                "cash": 100,
                "holdings": [{"ticker": "vti", "shares": 1}],
                "targets": [{"ticker": "Vti", "target_weight": 1.0}],
            }
        ),
        encoding="utf-8",
    )

    portfolio = load_portfolio(path)

    assert portfolio.holdings[0].ticker == "VTI"
    assert portfolio.targets[0].ticker == "VTI"
    assert portfolio.cash == 100


# Hand calculation:
#   A JSON target of 0.90 does not sum to 1.00, so the loader must raise.
def test_load_portfolio_rejects_bad_weights(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(
        json.dumps(
            {
                "holdings": [],
                "targets": [{"ticker": "VTI", "target_weight": 0.9}],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="sum to 1.0"):
        load_portfolio(path)


# Hand calculation:
#   The example file has four ETFs with target weights
#   0.45 + 0.25 + 0.25 + 0.05 = 1.00 and $2,500 of cash.
def test_example_portfolio_loads() -> None:
    path = Path(__file__).resolve().parents[1] / "examples" / "portfolio.json"
    portfolio = load_portfolio(path)

    assert len(portfolio.holdings) == 4
    assert len(portfolio.targets) == 4
    assert portfolio.cash == pytest.approx(2500)
    assert sum(target.target_weight for target in portfolio.targets) == pytest.approx(
        1.0
    )
