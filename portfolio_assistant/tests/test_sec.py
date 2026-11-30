"""Tests for sec.py.  All SEC responses are mocked; no real network is used."""

from __future__ import annotations

import pytest

from portfolio_assistant import sec

COMPANY_TICKERS = {
    "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    "1": {"cik_str": 884394, "ticker": "SPY", "title": "SPDR S&P 500 ETF TRUST"},
}

SUBMISSIONS = {
    "filings": {
        "recent": {
            "form": ["10-K", "10-Q", "10-K"],
            "filingDate": ["2023-11-03", "2024-02-02", "2022-10-28"],
            "reportDate": ["2023-09-30", "2023-12-30", "2022-09-24"],
            "accessionNumber": [
                "0000320193-23-000106",
                "0000320193-24-000006",
                "0000320193-22-000108",
            ],
            "primaryDocument": [
                "aapl-20230930.htm",
                "aapl-20231230.htm",
                "aapl-20220924.htm",
            ],
        }
    }
}

ETF_SUBMISSIONS = {
    "filings": {
        "recent": {
            "form": ["NPORT-P", "N-CSR"],
            "filingDate": ["2024-02-01", "2023-12-01"],
            "reportDate": ["2023-12-31", "2023-09-30"],
            "accessionNumber": ["0000884394-24-000001", "0000884394-23-000002"],
            "primaryDocument": ["primary.htm", "ncsr.htm"],
        }
    }
}

COMPANY_FACTS = {
    "facts": {
        "us-gaap": {
            "Revenues": {
                "units": {
                    "USD": [
                        {
                            "val": 383285000000,
                            "end": "2023-09-30",
                            "fp": "FY",
                            "form": "10-K",
                            "filed": "2023-11-03",
                        },
                        {
                            "val": 394328000000,
                            "end": "2022-09-24",
                            "fp": "FY",
                            "form": "10-K",
                            "filed": "2022-10-28",
                        },
                    ]
                }
            },
            "NetIncomeLoss": {
                "units": {
                    "USD": [
                        {
                            "val": 96995000000,
                            "end": "2023-09-30",
                            "fp": "FY",
                            "form": "10-K",
                            "filed": "2023-11-03",
                        }
                    ]
                }
            },
        }
    }
}


@pytest.fixture(autouse=True)
def reset_sec(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Test User test@example.com")
    sec.clear_cache()
    yield
    sec.clear_cache()


def fake_sec_get(url: str) -> dict:
    if url == sec.COMPANY_TICKERS_URL:
        return COMPANY_TICKERS
    if "submissions" in url:
        return SUBMISSIONS
    if "companyfacts" in url:
        return COMPANY_FACTS
    raise AssertionError(f"Unexpected URL: {url}")


def test_ticker_to_cik_success_and_cache(monkeypatch) -> None:
    calls: list[str] = []

    def counting_get(url: str) -> dict:
        calls.append(url)
        return fake_sec_get(url)

    monkeypatch.setattr(sec, "_sec_get_json", counting_get)

    assert sec.ticker_to_cik("aapl") == "0000320193"
    assert sec.ticker_to_cik("SPY") == "0000884394"
    assert len(calls) == 1  # company_tickers.json was fetched once


def test_ticker_to_cik_unknown_ticker(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    with pytest.raises(ValueError, match="No CIK"):
        sec.ticker_to_cik("VTI")


def test_get_filings_success(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    result = sec.get_filings("AAPL", limit=2)

    assert result["ticker"] == "AAPL"
    assert result["cik"] == "0000320193"
    assert result["form_type"] == "10-K"
    assert len(result["filings"]) == 2
    assert result["filings"][0] == {
        "form": "10-K",
        "filing_date": "2023-11-03",
        "report_date": "2023-09-30",
        "accession_number": "0000320193-23-000106",
        "primary_document_url": (
            "https://www.sec.gov/Archives/edgar/data/320193/"
            "000032019323000106/aapl-20230930.htm"
        ),
    }
    assert result["source"] == "SEC EDGAR"
    assert result["as_of"].endswith("Z")


def test_get_filings_etf_with_no_10k_returns_message(monkeypatch) -> None:
    def fake_etf_get(url: str) -> dict:
        if url == sec.COMPANY_TICKERS_URL:
            return COMPANY_TICKERS
        if "submissions" in url:
            return ETF_SUBMISSIONS
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(sec, "_sec_get_json", fake_etf_get)

    result = sec.get_filings("SPY", form_type="10-K")

    assert result["filings"] == []
    assert "Not applicable for ETFs/funds" in result["message"]


def test_get_filings_unknown_ticker_returns_etf_message(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    result = sec.get_filings("VTI")

    assert result["cik"] is None
    assert result["filings"] == []
    assert "Not applicable for ETFs/funds" in result["message"]


def test_get_filings_invalid_limit(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    with pytest.raises(ValueError, match="limit"):
        sec.get_filings("AAPL", limit=0)


def test_get_company_facts_success_and_missing_concept(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    result = sec.get_company_facts("AAPL", concepts=["Revenues", "Assets"])

    assert result["ticker"] == "AAPL"
    assert result["cik"] == "0000320193"

    revenues = result["concepts"]["Revenues"]
    assert revenues["status"] == "available"
    first = revenues["values"][0]
    assert first == {
        "concept": "Revenues",
        "value": 383285000000,
        "unit": "USD",
        "period_end": "2023-09-30",
        "fiscal_period": "FY",
        "form": "10-K",
        "filed": "2023-11-03",
    }

    assets = result["concepts"]["Assets"]
    assert assets["status"] == "not available"
    assert assets["values"] == []
    assert result["source"] == "SEC EDGAR"
    assert result["as_of"].endswith("Z")


def test_get_company_facts_default_concepts(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    result = sec.get_company_facts("AAPL")

    assert set(result["concepts"]) == set(sec.DEFAULT_CONCEPTS)


def test_get_company_facts_etf_with_no_cik(monkeypatch) -> None:
    monkeypatch.setattr(sec, "_sec_get_json", fake_sec_get)

    result = sec.get_company_facts("VTI")

    assert result["cik"] is None
    assert "Not applicable for ETFs/funds" in result["message"]
    assert all(
        item["status"] == "not available" for item in result["concepts"].values()
    )


def test_get_company_facts_etf_with_no_us_gaap_facts(monkeypatch) -> None:
    def fake_empty_facts(url: str) -> dict:
        if url == sec.COMPANY_TICKERS_URL:
            return COMPANY_TICKERS
        if "companyfacts" in url:
            return {"facts": {"us-gaap": {}}}
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(sec, "_sec_get_json", fake_empty_facts)

    result = sec.get_company_facts("SPY")

    assert all(
        item["status"] == "not available" for item in result["concepts"].values()
    )
    assert "Not applicable for ETFs/funds" in result["message"]


def test_missing_user_agent_raises_clear_error(monkeypatch) -> None:
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)

    with pytest.raises(RuntimeError, match="SEC_USER_AGENT"):
        sec._sec_get_json("https://www.sec.gov/test")


def test_sec_get_json_sends_user_agent(monkeypatch) -> None:
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"ok": True}

    def fake_get(url: str, headers: dict, timeout: int) -> FakeResponse:
        captured["url"] = url
        captured["headers"] = headers
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(sec.requests, "get", fake_get)
    monkeypatch.setattr(sec, "_throttle", lambda: None)

    result = sec._sec_get_json("https://www.sec.gov/test")

    assert result == {"ok": True}
    assert captured["headers"]["User-Agent"] == "Test User test@example.com"
