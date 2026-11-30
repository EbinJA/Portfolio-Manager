"""Tests for the MCP tool functions.  No test makes a real network request."""

from __future__ import annotations

import json

import pytest

from portfolio_assistant import server

PRICE_ENTRIES = {
    "VTI": {
        "price": 100.0,
        "currency": "USD",
        "source": "yfinance",
        "as_of": "2026-11-28T21:00:00Z",
    },
    "BND": {
        "price": 100.0,
        "currency": "USD",
        "source": "yfinance",
        "as_of": "2026-11-28T21:00:00Z",
    },
}


def fake_prices(tickers: list[str]) -> dict:
    normalized = [str(ticker).strip().upper() for ticker in tickers]
    return {ticker: dict(PRICE_ENTRIES[ticker]) for ticker in normalized}


@pytest.fixture
def portfolio_file(tmp_path):
    path = tmp_path / "portfolio.json"
    path.write_text(
        json.dumps(
            {
                "cash": 200.0,
                "holdings": [
                    {"ticker": "VTI", "shares": 14},
                    {"ticker": "BND", "shares": 4},
                ],
                "targets": [
                    {"ticker": "VTI", "target_weight": 0.6},
                    {"ticker": "BND", "target_weight": 0.4},
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_analyze_portfolio_success(monkeypatch, portfolio_file) -> None:
    monkeypatch.setattr(server.market_data, "get_prices", fake_prices)

    result = server.analyze_portfolio(str(portfolio_file))

    assert result["source"] == "yfinance"
    assert result["as_of"] == "2026-11-28T21:00:00Z"
    assert result["weights"]["total_value"] == pytest.approx(2000)
    assert result["weights"]["holdings"]["VTI"]["weight"] == pytest.approx(0.70)
    assert result["weights"]["holdings"]["BND"]["weight"] == pytest.approx(0.20)
    assert result["weights"]["cash"]["weight"] == pytest.approx(0.10)


def test_check_drift_success(monkeypatch, portfolio_file) -> None:
    monkeypatch.setattr(server.market_data, "get_prices", fake_prices)

    result = server.check_drift(str(portfolio_file), abs_threshold=0.05)

    assert result["source"] == "yfinance"
    assert result["needs_rebalance"] is True
    assert result["abs_threshold"] == 0.05
    assert {item["ticker"] for item in result["drift"]} == {"VTI", "BND"}


def test_rebalance_plan_success(monkeypatch, portfolio_file) -> None:
    monkeypatch.setattr(server.market_data, "get_prices", fake_prices)

    result = server.rebalance_plan(str(portfolio_file))

    assert result["source"] == "yfinance"
    assert len(result["plan"]["trades"]) == 2
    assert result["plan"]["leftover_cash"] == pytest.approx(0.0)


def test_get_prices_tool_success(monkeypatch) -> None:
    monkeypatch.setattr(server.market_data, "get_prices", fake_prices)

    result = server.get_prices(["vti", "bnd"])

    assert result["source"] == "yfinance"
    assert result["as_of"] == "2026-11-28T21:00:00Z"
    assert result["prices"]["VTI"]["price"] == pytest.approx(100.0)
    assert result["prices"]["BND"]["price"] == pytest.approx(100.0)


def test_get_prices_tool_all_failed_returns_error(monkeypatch) -> None:
    monkeypatch.setattr(
        server.market_data,
        "get_prices",
        lambda tickers: {
            "BAD": {"error": "no data", "source": "yfinance", "as_of": None}
        },
    )

    result = server.get_prices(["BAD"])

    assert "error" in result
    assert result["source"] == "yfinance"
    assert result["prices"]["BAD"]["error"] == "no data"


def test_get_prices_tool_empty_list_returns_error() -> None:
    result = server.get_prices([])

    assert "error" in result
    assert result["source"] == "yfinance"


@pytest.mark.parametrize(
    "tool",
    [server.analyze_portfolio, server.check_drift, server.rebalance_plan],
)
def test_portfolio_tools_missing_file_return_error(tool, tmp_path) -> None:
    result = tool(str(tmp_path / "missing.json"))

    assert "error" in result
    assert result["source"] == "local file"
    assert result["as_of"].endswith("Z")


def test_portfolio_tool_price_failure_returns_error(
    monkeypatch, portfolio_file
) -> None:
    monkeypatch.setattr(
        server.market_data,
        "get_prices",
        lambda tickers: {
            "VTI": {"error": "boom", "source": "yfinance", "as_of": None},
            "BND": dict(PRICE_ENTRIES["BND"]),
        },
    )

    result = server.analyze_portfolio(str(portfolio_file))

    assert "error" in result
    assert "VTI" in result["error"]


def test_get_filings_tool_success(monkeypatch) -> None:
    monkeypatch.setattr(
        server.sec,
        "get_filings",
        lambda ticker, form_type="10-K", limit=5: {
            "ticker": ticker,
            "cik": "0000320193",
            "form_type": form_type,
            "filings": [{"form": "10-K"}],
            "source": "SEC EDGAR",
            "as_of": "2026-11-30T00:00:00Z",
        },
    )

    result = server.get_filings("AAPL", limit=1)

    assert result["source"] == "SEC EDGAR"
    assert result["ticker"] == "AAPL"
    assert result["filings"] == [{"form": "10-K"}]


def test_get_company_facts_tool_success(monkeypatch) -> None:
    monkeypatch.setattr(
        server.sec,
        "get_company_facts",
        lambda ticker, concepts=None: {
            "ticker": ticker,
            "cik": "0000320193",
            "concepts": {
                "Revenues": {"status": "available", "values": []},
            },
            "source": "SEC EDGAR",
            "as_of": "2026-11-30T00:00:00Z",
        },
    )

    result = server.get_company_facts("AAPL")

    assert result["source"] == "SEC EDGAR"
    assert result["ticker"] == "AAPL"
    assert result["concepts"]["Revenues"]["status"] == "available"


def test_sec_tools_return_error_instead_of_raising(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("SEC_USER_AGENT is not set")

    monkeypatch.setattr(server.sec, "get_filings", boom)
    monkeypatch.setattr(server.sec, "get_company_facts", boom)

    results = [
        server.get_filings("AAPL"),
        server.get_company_facts("AAPL"),
    ]
    for result in results:
        assert "error" in result
        assert result["source"] == "SEC EDGAR"
        assert result["as_of"].endswith("Z")


def test_resolve_portfolio_path_default(monkeypatch) -> None:
    monkeypatch.delenv("PORTFOLIO_PATH", raising=False)

    expected = server._PROJECT_ROOT / "examples" / "portfolio.json"
    assert server._resolve_portfolio_path(None) == expected


def test_resolve_portfolio_path_env(monkeypatch) -> None:
    monkeypatch.setenv("PORTFOLIO_PATH", "examples/portfolio.json")

    expected = server._PROJECT_ROOT / "examples" / "portfolio.json"
    assert server._resolve_portfolio_path(None) == expected


def test_resolve_portfolio_path_argument(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PORTFOLIO_PATH", "ignored.json")
    absolute = tmp_path / "custom.json"

    assert server._resolve_portfolio_path(str(absolute)) == absolute


def test_portfolio_tool_does_not_write_stdout(
    monkeypatch, portfolio_file, capsys
) -> None:
    monkeypatch.setattr(server.market_data, "get_prices", fake_prices)

    server.analyze_portfolio(str(portfolio_file))
    captured = capsys.readouterr()

    assert captured.out == ""
