"""Read-only SEC EDGAR access.

SEC requires a descriptive ``User-Agent`` header.  Set ``SEC_USER_AGENT`` to
something like ``"Your Name your@email.com"`` before calling any SEC function.
Requests are throttled below SEC's 10 requests/second limit.

The module never fabricates a value.  Missing companies, missing filings, and
missing XBRL concepts are reported explicitly.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

import requests

logger = logging.getLogger(__name__)

SEC_USER_AGENT_ENV = "SEC_USER_AGENT"
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
ARCHIVES_URL = (
    "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_nodash}/{document}"
)

DEFAULT_CONCEPTS = [
    "Revenues",
    "NetIncomeLoss",
    "Assets",
    "Liabilities",
    "StockholdersEquity",
]

# Keep the server below SEC's 10 requests/second ceiling.  0.11s gives a small
# safety margin.
_MIN_REQUEST_INTERVAL = 0.11
MAX_FACTS_PER_CONCEPT = 4

_ticker_cik_cache: dict[str, str] | None = None
_last_request_at = 0.0
# MCP may run synchronous tools concurrently.  Serialize SEC requests so the
# throttle is a real limit and not a best-effort sleep.
_request_lock = threading.Lock()


def clear_cache() -> None:
    """Clear the in-memory ticker-to-CIK map (useful in tests)."""
    global _ticker_cik_cache, _last_request_at
    with _request_lock:
        _ticker_cik_cache = None
        _last_request_at = 0.0


def _normalize_ticker(ticker: str) -> str:
    if not isinstance(ticker, str) or not ticker.strip():
        raise ValueError("ticker must be a non-empty string")
    return ticker.strip().upper()


def _user_agent() -> str:
    value = os.environ.get(SEC_USER_AGENT_ENV, "").strip()
    if not value:
        raise RuntimeError(
            "SEC_USER_AGENT is not set. SEC requires a descriptive User-Agent "
            'such as "Your Name your@email.com". Set it before calling SEC tools:\n'
            '  PowerShell: $env:SEC_USER_AGENT = "Jane Doe jane@example.com"\n'
            '  macOS/Linux: export SEC_USER_AGENT="Jane Doe jane@example.com"'
        )
    return value


def _throttle() -> None:
    """Sleep if needed so SEC calls stay under 10 requests/second."""
    global _last_request_at
    now = time.monotonic()
    wait = _MIN_REQUEST_INTERVAL - (now - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def _sec_get_json(url: str) -> dict[str, Any]:
    """Make one SEC request and return its JSON object.

    This is the only network function in the module.  Tests replace it with a
    fake so no test touches the real SEC.
    """
    headers = {
        "User-Agent": _user_agent(),
        "Accept": "application/json",
    }
    with _request_lock:
        _throttle()
        logger.debug("SEC request: %s", url)
        response = requests.get(url, headers=headers, timeout=20)
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"SEC returned a non-object JSON response for {url}")
    return data


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _load_ticker_cik_map() -> dict[str, str]:
    global _ticker_cik_cache
    if _ticker_cik_cache is None:
        data = _sec_get_json(COMPANY_TICKERS_URL)
        mapping: dict[str, str] = {}
        for item in data.values():
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker", "")).strip().upper()
            cik = item.get("cik_str")
            if ticker and cik is not None:
                mapping[ticker] = str(cik).zfill(10)
        _ticker_cik_cache = mapping
    return _ticker_cik_cache


def ticker_to_cik(ticker: str) -> str:
    """Return the zero-padded 10-digit CIK for a ticker.

    The SEC's company_tickers.json file does not contain every fund/ETF, so a
    missing ticker raises ValueError with a clear explanation.
    """
    normalized = _normalize_ticker(ticker)
    mapping = _load_ticker_cik_map()
    try:
        return mapping[normalized]
    except KeyError:
        raise ValueError(
            f"No CIK found for {normalized} in SEC company_tickers.json. "
            "Many ETFs/funds are not listed there."
        ) from None


def _recent_value(recent: dict[str, Any], key: str, index: int) -> Any:
    values = recent.get(key, [])
    if isinstance(values, list) and index < len(values):
        return values[index]
    return None


def get_filings(ticker: str, form_type: str = "10-K", limit: int = 5) -> dict[str, Any]:
    """Return recent SEC filings of one form type.

    Each filing contains form, filing_date, report_date, accession_number, and
    primary_document_url.  If a company has no matching filings (common for
    ETFs/funds, which do not file 10-Ks), the list is empty and ``message``
    explains why.
    """
    normalized = _normalize_ticker(ticker)

    if not isinstance(form_type, str) or not form_type.strip():
        raise ValueError("form_type must be a non-empty string")
    form_type = form_type.strip().upper()

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")

    as_of = _utc_now_iso()

    try:
        cik = ticker_to_cik(normalized)
    except ValueError as exc:
        return {
            "ticker": normalized,
            "cik": None,
            "form_type": form_type,
            "filings": [],
            "message": (
                f"Not applicable for ETFs/funds: no CIK found for {normalized}. "
                "Many ETFs/funds do not file 10-Ks. If this is an operating "
                f"company, verify the ticker. Details: {exc}"
            ),
            "source": "SEC EDGAR",
            "as_of": as_of,
        }

    data = _sec_get_json(SUBMISSIONS_URL.format(cik=cik))
    filings_section = data.get("filings", {})
    recent = (
        filings_section.get("recent", {})
        if isinstance(filings_section, dict)
        else {}
    )
    if not isinstance(recent, dict):
        recent = {}

    forms = recent.get("form", [])
    if not isinstance(forms, list):
        forms = []

    filings: list[dict[str, Any]] = []
    for index, form in enumerate(forms):
        if str(form).upper() != form_type:
            continue

        accession = _recent_value(recent, "accessionNumber", index)
        primary_document = _recent_value(recent, "primaryDocument", index)
        filing_date = _recent_value(recent, "filingDate", index)
        report_date = _recent_value(recent, "reportDate", index)

        url = None
        if accession:
            accession_nodash = str(accession).replace("-", "")
            if primary_document:
                url = ARCHIVES_URL.format(
                    cik_int=int(cik),
                    accession_nodash=accession_nodash,
                    document=primary_document,
                )
            else:
                url = (
                    f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                    f"{accession_nodash}/"
                )

        filings.append(
            {
                "form": form,
                "filing_date": filing_date,
                "report_date": report_date,
                "accession_number": accession,
                "primary_document_url": url,
            }
        )
        if len(filings) >= limit:
            break

    result: dict[str, Any] = {
        "ticker": normalized,
        "cik": cik,
        "form_type": form_type,
        "filings": filings,
        "source": "SEC EDGAR",
        "as_of": as_of,
    }
    if not filings:
        result["message"] = (
            f"No {form_type} filings found for {normalized}. "
            "Not applicable for ETFs/funds: ETFs/funds generally file "
            "N-CSR/NPORT-P, not 10-Ks. If this is an operating company, it may "
            "file a different form."
        )
    return result


def _extract_concept(us_gaap: dict[str, Any], concept: str) -> dict[str, Any]:
    """Extract up to MAX_FACTS_PER_CONCEPT recent values for one concept."""
    node = us_gaap.get(concept)
    if not isinstance(node, dict):
        return {"status": "not available", "values": []}

    units = node.get("units", {})
    if not isinstance(units, dict):
        return {"status": "not available", "values": []}

    # The same figure is often filed more than once (original 10-K, then the
    # same value in later filings).  Deduplicate identical rows.
    rows_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    for unit, entries in units.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            value = entry.get("val")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            row = {
                "concept": concept,
                "value": value,
                "unit": unit,
                "period_end": entry.get("end"),
                "fiscal_period": entry.get("fp"),
                "form": entry.get("form"),
                "filed": entry.get("filed"),
            }
            key = (
                value,
                unit,
                row["period_end"],
                row["fiscal_period"],
                row["form"],
                row["filed"],
            )
            rows_by_key.setdefault(key, row)

    rows = list(rows_by_key.values())
    # Newest reporting period first.  Companies sometimes stop using a tag, so
    # the newest row can be years old; callers can see that in period_end.
    rows.sort(
        key=lambda row: (
            str(row.get("period_end") or ""),
            str(row.get("filed") or ""),
        ),
        reverse=True,
    )
    if not rows:
        return {"status": "not available", "values": []}
    return {
        "status": "available",
        "latest_period_end": rows[0].get("period_end"),
        "latest_filed": rows[0].get("filed"),
        "values": rows[:MAX_FACTS_PER_CONCEPT],
    }


def get_company_facts(
    ticker: str, concepts: list[str] | None = None
) -> dict[str, Any]:
    """Return recent SEC XBRL company facts for the requested concepts.

    The default concepts are Revenues, NetIncomeLoss, Assets, Liabilities, and
    StockholdersEquity.  Companies use different tags, so a concept that is
    absent is reported as "not available" rather than guessed.  Each concept
    includes at most the four most recently filed values.
    """
    normalized = _normalize_ticker(ticker)

    if concepts is None:
        concepts = list(DEFAULT_CONCEPTS)
    if not isinstance(concepts, list) or not concepts:
        raise ValueError("concepts must be a non-empty list of concept names")

    cleaned: list[str] = []
    for concept in concepts:
        if not isinstance(concept, str) or not concept.strip():
            raise ValueError("Each concept must be a non-empty string")
        name = concept.strip()
        if name not in cleaned:
            cleaned.append(name)

    as_of = _utc_now_iso()

    try:
        cik = ticker_to_cik(normalized)
    except ValueError as exc:
        return {
            "ticker": normalized,
            "cik": None,
            "concepts": {
                name: {"status": "not available", "values": []} for name in cleaned
            },
            "message": (
                f"Not applicable for ETFs/funds: no CIK found for {normalized}. "
                "Many ETFs/funds do not report company facts. If this is an "
                f"operating company, verify the ticker. Details: {exc}"
            ),
            "source": "SEC EDGAR",
            "as_of": as_of,
        }

    data = _sec_get_json(COMPANY_FACTS_URL.format(cik=cik))
    facts_root = data.get("facts", {})
    if not isinstance(facts_root, dict):
        facts_root = {}
    us_gaap = facts_root.get("us-gaap", {})
    if not isinstance(us_gaap, dict):
        us_gaap = {}

    results = {name: _extract_concept(us_gaap, name) for name in cleaned}

    result: dict[str, Any] = {
        "ticker": normalized,
        "cik": cik,
        "concepts": results,
        "source": "SEC EDGAR",
        "as_of": as_of,
    }
    if not any(item["status"] == "available" for item in results.values()):
        result["message"] = (
            "No us-gaap XBRL facts found. Not applicable for ETFs/funds: "
            "ETFs/funds generally do not report the requested operating-company "
            "concepts."
        )
    return result
