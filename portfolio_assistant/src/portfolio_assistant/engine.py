"""Deterministic rebalancing calculations.

Every function here is pure: it takes a Portfolio plus a ``{ticker: price}``
mapping and returns plain dicts/lists that serialize to JSON.  There is no
file, network, or clock access.

Prices are never guessed.  A missing, non-numeric, non-finite, or non-positive
price raises ValueError before any calculations happen.
"""

from __future__ import annotations

import math
from typing import Any

from .models import Portfolio

# Anything smaller than this is treated as floating-point noise, not a trade.
ZERO_TOLERANCE = 1e-9


def _validated_prices(
    portfolio: Portfolio, prices: dict[str, float]
) -> dict[str, float]:
    """Normalize price keys and verify every held/targeted ticker has a price."""
    if not isinstance(prices, dict):
        raise ValueError("prices must be a dict of {ticker: price}")

    normalized: dict[str, float] = {}
    for key, value in prices.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"Price keys must be non-empty ticker strings; got {key!r}"
            )
        ticker = key.strip().upper()

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Price for {ticker} must be a number; got {value!r}")
        price = float(value)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(
                f"Price for {ticker} must be a positive number; got {value!r}"
            )

        if ticker in normalized and normalized[ticker] != price:
            raise ValueError(f"Conflicting prices supplied for {ticker}")
        normalized[ticker] = price

    required = {holding.ticker for holding in portfolio.holdings}
    required |= {target.ticker for target in portfolio.targets}
    missing = sorted(required - normalized.keys())
    if missing:
        raise ValueError(
            "Missing price(s) for: "
            + ", ".join(missing)
            + ". Every held or targeted ticker needs a price; no defaults are used."
        )

    return normalized


def _total_value(portfolio: Portfolio, prices: dict[str, float]) -> float:
    """Total market value of holdings plus cash."""
    total = portfolio.cash + sum(
        holding.shares * prices[holding.ticker] for holding in portfolio.holdings
    )
    if total <= 0:
        raise ValueError(
            "Total portfolio value must be greater than zero to compute weights; "
            f"got {total}"
        )
    return total


def compute_weights(
    portfolio: Portfolio, prices: dict[str, float]
) -> dict[str, Any]:
    """Return market value and weight for each holding, plus cash.

    Weights are fractions of total portfolio value (holdings + cash), so the
    holding weights plus the cash weight sum to 1.
    """
    validated = _validated_prices(portfolio, prices)
    total = _total_value(portfolio, validated)

    holdings: dict[str, dict[str, float]] = {}
    for holding in portfolio.holdings:
        market_value = holding.shares * validated[holding.ticker]
        holdings[holding.ticker] = {
            "market_value": market_value,
            "weight": market_value / total,
        }

    return {
        "total_value": total,
        "cash": {
            "market_value": portfolio.cash,
            "weight": portfolio.cash / total,
        },
        "holdings": holdings,
    }


def compute_drift(
    portfolio: Portfolio, prices: dict[str, float]
) -> list[dict[str, Any]]:
    """Return current weight, target weight, and drift for each ticker.

    The result includes the union of held tickers and targeted tickers, sorted
    by ticker.  A held ticker with no target has ``target_weight == 0`` and a
    target with no holding has ``current_weight == 0``.

    ``relative_drift`` is ``None`` when the target is zero, because dividing by
    zero is undefined (and infinity is not valid JSON).
    """
    weights = compute_weights(portfolio, prices)
    targets = {target.ticker: target.target_weight for target in portfolio.targets}
    tickers = sorted(set(weights["holdings"]) | set(targets))

    drift: list[dict[str, Any]] = []
    for ticker in tickers:
        current_weight = weights["holdings"].get(ticker, {}).get("weight", 0.0)
        target_weight = targets.get(ticker, 0.0)
        absolute_drift = current_weight - target_weight
        relative_drift = (
            None if target_weight == 0 else absolute_drift / target_weight
        )
        drift.append(
            {
                "ticker": ticker,
                "current_weight": current_weight,
                "target_weight": target_weight,
                "absolute_drift": absolute_drift,
                "relative_drift": relative_drift,
            }
        )

    return drift


def needs_rebalance(
    portfolio: Portfolio,
    prices: dict[str, float],
    abs_threshold: float = 0.05,
) -> bool:
    """True when any ticker's absolute drift strictly exceeds the threshold."""
    if isinstance(abs_threshold, bool) or not isinstance(
        abs_threshold, (int, float)
    ):
        raise ValueError(
            f"abs_threshold must be a number; got {abs_threshold!r}"
        )
    threshold = float(abs_threshold)
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError(
            f"abs_threshold must be a finite number >= 0; got {abs_threshold!r}"
        )

    return any(
        abs(item["absolute_drift"]) > threshold
        for item in compute_drift(portfolio, prices)
    )


def _floor_shares(value: float) -> int:
    """Floor a share quantity, tolerating tiny floating-point shortfalls."""
    if value <= 0:
        return 0
    return math.floor(value + ZERO_TOLERANCE)


def _max_affordable_shares(cash: float, price: float) -> int:
    """Largest whole number of shares whose cost does not exceed cash."""
    if cash <= 0:
        return 0
    shares = math.floor((cash + ZERO_TOLERANCE) / price)
    while shares > 0 and shares * price > cash:
        shares -= 1
    return shares


def _trade(ticker: str, action: str, shares: float, price: float) -> dict[str, Any]:
    """Build one JSON-friendly trade record."""
    return {
        "ticker": ticker,
        "action": action,
        "shares": shares,
        "estimated_value": shares * price,
        "price": price,
    }


def rebalance_plan(
    portfolio: Portfolio,
    prices: dict[str, float],
    allow_fractional: bool = True,
) -> dict[str, Any]:
    """Build the trades needed to move every ticker to its target weight.

    Target values are based on total portfolio value (holdings + cash).  Sells
    are listed before buys so the plan can be executed in order.  Buys are
    capped by cash on hand plus sell proceeds, so the plan never spends money
    that is not available.

    With ``allow_fractional=False``, share quantities are floored to whole
    shares and any cash that cannot buy another whole share is reported as
    ``leftover_cash``.

    Returns a dict with ``trades``, ``total_value``, ``starting_cash``,
    ``leftover_cash``, and ``allow_fractional``.
    """
    if not isinstance(allow_fractional, bool):
        raise ValueError("allow_fractional must be True or False")

    validated = _validated_prices(portfolio, prices)
    total = _total_value(portfolio, validated)

    targets = {target.ticker: target.target_weight for target in portfolio.targets}
    current_shares = {
        holding.ticker: holding.shares for holding in portfolio.holdings
    }
    tickers = sorted(set(current_shares) | set(targets))

    sell_candidates: list[tuple[str, float, float]] = []
    buy_candidates: list[tuple[str, float, float]] = []
    for ticker in tickers:
        price = validated[ticker]
        target_shares = targets.get(ticker, 0.0) * total / price
        delta = target_shares - current_shares.get(ticker, 0.0)
        if delta > ZERO_TOLERANCE:
            buy_candidates.append((ticker, delta, price))
        elif delta < -ZERO_TOLERANCE:
            sell_candidates.append((ticker, -delta, price))

    trades: list[dict[str, Any]] = []

    if allow_fractional:
        for ticker, shares, price in sell_candidates:
            trades.append(_trade(ticker, "SELL", shares, price))

        available_cash = portfolio.cash + sum(
            trade["estimated_value"] for trade in trades
        )

        for ticker, shares, price in buy_candidates:
            cost = shares * price
            if cost > available_cash:
                # This should only happen from floating-point round-off because
                # target weights sum to 1.0.  Reduce the buy rather than ever
                # spending more cash than exists.
                shares = available_cash / price
                cost = shares * price
            if shares > ZERO_TOLERANCE:
                trades.append(_trade(ticker, "BUY", shares, price))
                available_cash -= cost
    else:
        for ticker, shares, price in sell_candidates:
            whole_shares = _floor_shares(shares)
            if whole_shares > 0:
                trades.append(_trade(ticker, "SELL", float(whole_shares), price))

        available_cash = portfolio.cash + sum(
            trade["estimated_value"] for trade in trades
        )

        for ticker, shares, price in buy_candidates:
            whole_shares = _floor_shares(shares)
            whole_shares = min(
                whole_shares, _max_affordable_shares(available_cash, price)
            )
            if whole_shares > 0:
                trade = _trade(ticker, "BUY", float(whole_shares), price)
                trades.append(trade)
                available_cash -= trade["estimated_value"]

    return {
        "trades": trades,
        "total_value": total,
        "starting_cash": portfolio.cash,
        "leftover_cash": max(0.0, available_cash),
        "allow_fractional": allow_fractional,
    }
