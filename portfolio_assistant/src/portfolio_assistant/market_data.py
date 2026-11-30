"""Latest market prices through yfinance.

The only function that touches the network is ``_fetch_ticker``.  Tests mock
that function, so the test suite never calls yfinance.

A ticker either gets a real price with a source and timestamp, or an explicit
error entry.  This module never substitutes a default price.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Any

CACHE_TTL_SECONDS = 60

# ticker -> (monotonic timestamp when cached, result entry)
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_cache() -> None:
    """Remove all cached prices (useful in tests and after a manual refresh)."""
    _cache.clear()


def _to_utc_iso(value: Any) -> str:
    """Convert a pandas/yfinance timestamp to an ISO 8601 UTC string."""
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    if not isinstance(value, datetime):
        raise ValueError(f"Could not read a timestamp from yfinance: {value!r}")
    if value.tzinfo is None:
        # yfinance normally returns an exchange-timezone-aware index.  If it
        # does not, treating the timestamp as UTC is the least surprising
        # choice, but the output is still explicit rather than hidden.
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _fetch_ticker(ticker: str) -> dict[str, Any]:
    """Fetch one ticker from yfinance.

    This is deliberately the only network call in the module so tests can
    replace it with a fake function.
    """
    import yfinance as yf

    ticker_object = yf.Ticker(ticker)
    history = ticker_object.history(period="5d", interval="1d", auto_adjust=False)
    if history.empty:
        raise ValueError("yfinance returned no price history")

    close = history.iloc[-1].get("Close")
    if close is None:
        raise ValueError("yfinance returned a row without a Close price")
    price = float(close)
    if not math.isfinite(price) or price <= 0:
        raise ValueError(f"yfinance returned an invalid Close price: {close!r}")

    try:
        currency = ticker_object.fast_info.get("currency")
    except Exception:
        # Currency metadata is optional.  Do not fail a valid price because
        # the metadata endpoint is unavailable; report currency as null.
        currency = None

    return {
        "price": price,
        "currency": currency if isinstance(currency, str) and currency else None,
        "as_of": _to_utc_iso(history.index[-1]),
    }


def get_prices(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Return the latest daily close for each ticker.

    Result shape::

        {
          "VTI": {
            "price": 250.0,
            "currency": "USD",
            "source": "yfinance",
            "as_of": "2026-11-28T05:00:00Z"
          },
          "BAD": {
            "error": "ValueError: yfinance returned no price history",
            "source": "yfinance",
            "as_of": None
          }
        }

    Tickers are stripped, uppercased, and deduplicated.  Results are cached for
    60 seconds, including error entries, so a bad ticker does not hammer the
    API.  ``as_of`` is the timestamp of the last daily bar, not the request
    time.
    """
    if not isinstance(tickers, list):
        raise ValueError("tickers must be a list of ticker strings")

    results: dict[str, dict[str, Any]] = {}

    for raw_ticker in tickers:
        if not isinstance(raw_ticker, str):
            results[str(raw_ticker)] = {
                "error": "Ticker must be a string",
                "source": "yfinance",
                "as_of": None,
            }
            continue

        ticker = raw_ticker.strip().upper()
        if not ticker:
            results[raw_ticker] = {
                "error": "Ticker is empty",
                "source": "yfinance",
                "as_of": None,
            }
            continue

        if ticker in results:
            continue

        cached = _cache.get(ticker)
        if cached is not None and time.monotonic() - cached[0] < CACHE_TTL_SECONDS:
            results[ticker] = cached[1]
            continue

        try:
            data = _fetch_ticker(ticker)
            price = data.get("price")
            if isinstance(price, bool) or not isinstance(price, (int, float)):
                raise ValueError(f"yfinance returned a non-numeric price: {price!r}")
            price = float(price)
            if not math.isfinite(price) or price <= 0:
                raise ValueError(f"yfinance returned an invalid price: {price!r}")

            as_of = data.get("as_of")
            if not isinstance(as_of, str) or not as_of:
                raise ValueError("yfinance returned no as_of timestamp")

            currency = data.get("currency")
            entry = {
                "price": price,
                "currency": currency if isinstance(currency, str) and currency else None,
                "source": "yfinance",
                "as_of": as_of,
            }
        except Exception as exc:
            entry = {
                "error": f"{type(exc).__name__}: {exc}",
                "source": "yfinance",
                "as_of": None,
            }

        _cache[ticker] = (time.monotonic(), entry)
        results[ticker] = entry

    return results
