"""Tests for market_data.  No test makes a real network request."""

from __future__ import annotations

import pytest

from portfolio_assistant import market_data


@pytest.fixture(autouse=True)
def clear_price_cache():
    market_data.clear_cache()
    yield
    market_data.clear_cache()


def test_get_prices_success_normalizes_and_deduplicates(monkeypatch) -> None:
    calls: list[str] = []

    def fake_fetch(ticker: str) -> dict:
        calls.append(ticker)
        return {
            "price": 123.45,
            "currency": "USD",
            "as_of": "2026-11-28T21:00:00Z",
        }

    monkeypatch.setattr(market_data, "_fetch_ticker", fake_fetch)

    result = market_data.get_prices(["vti", "VTI", " bnd "])

    assert set(result) == {"VTI", "BND"}
    assert result["VTI"] == {
        "price": 123.45,
        "currency": "USD",
        "source": "yfinance",
        "as_of": "2026-11-28T21:00:00Z",
    }
    assert result["BND"]["price"] == pytest.approx(123.45)
    assert calls == ["VTI", "BND"]


def test_get_prices_empty_data_returns_explicit_error(monkeypatch) -> None:
    def fake_fetch(ticker: str) -> dict:
        raise ValueError("yfinance returned no price history")

    monkeypatch.setattr(market_data, "_fetch_ticker", fake_fetch)

    result = market_data.get_prices(["BAD"])

    assert "error" in result["BAD"]
    assert "no price history" in result["BAD"]["error"]
    assert result["BAD"]["source"] == "yfinance"
    assert result["BAD"]["as_of"] is None


def test_get_prices_non_positive_price_returns_error(monkeypatch) -> None:
    monkeypatch.setattr(
        market_data,
        "_fetch_ticker",
        lambda ticker: {
            "price": 0,
            "currency": "USD",
            "as_of": "2026-11-28T21:00:00Z",
        },
    )

    result = market_data.get_prices(["ZERO"])

    assert "error" in result["ZERO"]
    assert "invalid price" in result["ZERO"]["error"].lower()
    assert result["ZERO"]["as_of"] is None


def test_get_prices_missing_as_of_returns_error(monkeypatch) -> None:
    monkeypatch.setattr(
        market_data,
        "_fetch_ticker",
        lambda ticker: {"price": 100.0, "currency": "USD"},
    )

    result = market_data.get_prices(["NODATE"])

    assert "error" in result["NODATE"]
    assert "as_of" in result["NODATE"]["error"]


def test_get_prices_empty_ticker_returns_error() -> None:
    result = market_data.get_prices([""])

    assert "error" in result[""]
    assert "empty" in result[""]["error"].lower()


def test_get_prices_non_string_ticker_returns_error() -> None:
    result = market_data.get_prices([None])  # type: ignore[list-item]

    assert "error" in result["None"]
    assert "string" in result["None"]["error"].lower()


def test_get_prices_uses_60_second_cache(monkeypatch) -> None:
    calls: list[str] = []

    def fake_fetch(ticker: str) -> dict:
        calls.append(ticker)
        return {
            "price": 100.0,
            "currency": "USD",
            "as_of": "2026-11-28T21:00:00Z",
        }

    monkeypatch.setattr(market_data, "_fetch_ticker", fake_fetch)

    first = market_data.get_prices(["VTI"])
    second = market_data.get_prices(["VTI"])

    assert calls == ["VTI"]
    assert first == second
