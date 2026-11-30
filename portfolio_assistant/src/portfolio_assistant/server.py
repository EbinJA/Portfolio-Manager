"""MCP stdio server for the portfolio assistant.

Run with::

    python -m portfolio_assistant.server

This module never writes to stdout.  stdout belongs to the MCP stdio protocol;
diagnostics go to stderr through the logging module.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import engine, market_data, sec
from .models import Portfolio, load_portfolio

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_PORTFOLIO = "examples/portfolio.json"

mcp = MCPServer(
    "portfolio-assistant",
    instructions=(
        "Use these tools for portfolio weights, drift, rebalance suggestions, "
        "market prices, and SEC EDGAR filings or XBRL facts. Quote each tool's "
        "source and as_of. Do not calculate financial figures yourself, and do "
        "not estimate missing values."
    ),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _error(message: str, source: str, as_of: str | None = None) -> dict[str, Any]:
    """Build the standard error response used by every tool."""
    return {
        "error": message,
        "source": source,
        "as_of": as_of or _utc_now_iso(),
    }


def _resolve_portfolio_path(portfolio_path: str | None) -> Path:
    """Resolve an explicit path, then PORTFOLIO_PATH, then the example file."""
    raw = portfolio_path or os.environ.get("PORTFOLIO_PATH") or _DEFAULT_PORTFOLIO
    raw = str(raw).strip() or _DEFAULT_PORTFOLIO
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    return path


def _latest_as_of(prices: dict[str, dict[str, Any]]) -> str | None:
    timestamps = [
        entry["as_of"]
        for entry in prices.values()
        if isinstance(entry.get("as_of"), str)
    ]
    return max(timestamps) if timestamps else None


def _load_portfolio_and_prices(
    portfolio_path: str | None,
) -> tuple[
    Portfolio | None,
    dict[str, float] | None,
    dict[str, dict[str, Any]] | None,
    dict[str, Any] | None,
]:
    """Load the portfolio and fetch a usable price for every ticker.

    Returns (portfolio, price_map, price_entries, error).  On success ``error``
    is None.  On failure the first three values may be partial, but callers
    should return the error immediately.
    """
    path = _resolve_portfolio_path(portfolio_path)

    try:
        portfolio = load_portfolio(path)
    except Exception as exc:
        return None, None, None, _error(
            f"Could not load portfolio {path}: {exc}", "local file"
        )

    tickers = sorted(
        {holding.ticker for holding in portfolio.holdings}
        | {target.ticker for target in portfolio.targets}
    )

    try:
        price_entries = market_data.get_prices(tickers)
    except Exception as exc:
        return None, None, None, _error(f"Could not fetch prices: {exc}", "yfinance")

    failures = {
        ticker: entry["error"]
        for ticker, entry in price_entries.items()
        if "error" in entry
    }
    if failures:
        details = "; ".join(
            f"{ticker}: {message}" for ticker, message in failures.items()
        )
        return (
            None,
            None,
            price_entries,
            _error(
                f"Missing usable prices for {', '.join(failures)}. {details}",
                "yfinance",
                _latest_as_of(price_entries),
            ),
        )

    price_map = {
        ticker: float(entry["price"]) for ticker, entry in price_entries.items()
    }
    return portfolio, price_map, price_entries, None


@mcp.tool()
def get_prices(tickers: list[str]) -> dict[str, Any]:
    """Get the latest daily close price for each ticker.

    Returns a flat mapping of ticker to either a success record with price,
    currency, source, and as_of, or an explicit error record.  The top level
    also carries source and as_of.  Prices are never guessed or defaulted.
    """
    if not isinstance(tickers, list) or not tickers:
        return _error("tickers must be a non-empty list of ticker strings.", "yfinance")

    try:
        prices = market_data.get_prices(tickers)
    except Exception as exc:
        return _error(f"Could not fetch prices: {exc}", "yfinance")

    failed = [ticker for ticker, entry in prices.items() if "error" in entry]
    result: dict[str, Any] = {
        "source": "yfinance",
        "as_of": _latest_as_of(prices),
        "prices": prices,
    }
    if failed and len(failed) == len(prices):
        result["error"] = "No usable prices returned: " + "; ".join(
            f"{ticker}: {prices[ticker]['error']}" for ticker in failed
        )
    return result


@mcp.tool()
def analyze_portfolio(portfolio_path: str | None = None) -> dict[str, Any]:
    """Analyze a portfolio's current market values, weights, and cash weight.

    portfolio_path defaults to the PORTFOLIO_PATH environment variable, then
    examples/portfolio.json.  Prices come from yfinance.  The result includes
    source and as_of.
    """
    portfolio, price_map, price_entries, error = _load_portfolio_and_prices(
        portfolio_path
    )
    if error is not None:
        return error
    if portfolio is None or price_map is None or price_entries is None:
        return _error("Internal error: portfolio inputs were not loaded.", "internal")

    try:
        weights = engine.compute_weights(portfolio, price_map)
    except Exception as exc:
        return _error(
            f"Could not analyze portfolio: {exc}",
            "yfinance",
            _latest_as_of(price_entries),
        )

    return {
        "portfolio_path": str(_resolve_portfolio_path(portfolio_path)),
        "source": "yfinance",
        "as_of": _latest_as_of(price_entries),
        "prices": price_entries,
        "weights": weights,
    }


@mcp.tool()
def check_drift(
    portfolio_path: str | None = None,
    abs_threshold: float = 0.05,
) -> dict[str, Any]:
    """Compare current weights with target weights and report drift.

    Returns whether any ticker's absolute drift is strictly greater than
    abs_threshold, plus the full per-ticker drift list.  Prices come from
    yfinance, and the result includes source and as_of.
    """
    portfolio, price_map, price_entries, error = _load_portfolio_and_prices(
        portfolio_path
    )
    if error is not None:
        return error
    if portfolio is None or price_map is None or price_entries is None:
        return _error("Internal error: portfolio inputs were not loaded.", "internal")

    try:
        drift = engine.compute_drift(portfolio, price_map)
        needs = engine.needs_rebalance(
            portfolio, price_map, abs_threshold=abs_threshold
        )
    except Exception as exc:
        return _error(
            f"Could not check drift: {exc}",
            "yfinance",
            _latest_as_of(price_entries),
        )

    return {
        "portfolio_path": str(_resolve_portfolio_path(portfolio_path)),
        "source": "yfinance",
        "as_of": _latest_as_of(price_entries),
        "abs_threshold": abs_threshold,
        "needs_rebalance": needs,
        "drift": drift,
        "prices": price_entries,
    }


@mcp.tool()
def rebalance_plan(
    portfolio_path: str | None = None,
    allow_fractional: bool = True,
) -> dict[str, Any]:
    """Suggest trades that move the portfolio back to its target weights.

    Target values use total portfolio value including cash.  With
    allow_fractional=False, trades use whole shares and leftover cash is
    reported.  These are suggestions, not instructions or financial advice.
    """
    portfolio, price_map, price_entries, error = _load_portfolio_and_prices(
        portfolio_path
    )
    if error is not None:
        return error
    if portfolio is None or price_map is None or price_entries is None:
        return _error("Internal error: portfolio inputs were not loaded.", "internal")

    try:
        plan = engine.rebalance_plan(
            portfolio, price_map, allow_fractional=allow_fractional
        )
    except Exception as exc:
        return _error(
            f"Could not build rebalance plan: {exc}",
            "yfinance",
            _latest_as_of(price_entries),
        )

    return {
        "portfolio_path": str(_resolve_portfolio_path(portfolio_path)),
        "source": "yfinance",
        "as_of": _latest_as_of(price_entries),
        "prices": price_entries,
        "plan": plan,
    }


@mcp.tool()
def get_filings(
    ticker: str,
    form_type: str = "10-K",
    limit: int = 5,
) -> dict[str, Any]:
    """Get recent SEC EDGAR filings for a company or fund.

    Returns form, filing_date, report_date, accession_number, and
    primary_document_url for each filing.  ETFs/funds generally have no 10-K;
    in that case filings is empty and a message explains why.
    """
    try:
        return sec.get_filings(ticker, form_type=form_type, limit=limit)
    except Exception as exc:
        return _error(f"Could not retrieve SEC filings: {exc}", "SEC EDGAR")


@mcp.tool()
def get_company_facts(
    ticker: str,
    concepts: list[str] | None = None,
) -> dict[str, Any]:
    """Get recent SEC XBRL company facts for the requested concepts.

    Defaults to Revenues, NetIncomeLoss, Assets, Liabilities, and
    StockholdersEquity.  Missing concepts are marked "not available" and are
    never fabricated.  ETFs/funds may have no applicable facts.
    """
    try:
        return sec.get_company_facts(ticker, concepts=concepts)
    except Exception as exc:
        return _error(f"Could not retrieve SEC company facts: {exc}", "SEC EDGAR")


def main() -> None:
    """Start the MCP server over stdio.  Logs go to stderr, never stdout."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    logger.info("Starting portfolio-assistant MCP server over stdio")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
