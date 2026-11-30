# Portfolio Rebalancing Assistant

A beginner-friendly Python project that combines:

- a deterministic portfolio rebalancing engine,
- latest market prices from yfinance,
- read-only SEC EDGAR filings and XBRL company facts,
- an MCP server that exposes everything as tools for an LLM client.

The LLM does not calculate weights or trades. It calls the tools, and each tool
returns data with a `source` and `as_of` timestamp. Missing data is reported
explicitly instead of being filled in.

This is **not financial advice**.

## Architecture

```text
yfinance ──────────> market_data.py ──────────────┐
                                                   ├──> engine.py ──┐
portfolio.json ───> models.py ─────────────────────┘                 │
                                                                     ├──> server.py ──> MCP client / LLM
SEC EDGAR ────────> sec.py ──────────────────────────────────────────┘   (stdio)
```

- `models.py` loads and validates the portfolio JSON.
- `engine.py` contains pure rebalancing math. It does no I/O.
- `market_data.py` fetches prices and reports one result per ticker.
- `sec.py` fetches filings and company facts.
- `server.py` wraps the modules as MCP tools. It does not contain financial
  math of its own.

## Project structure

```text
portfolio_assistant/
├── src/portfolio_assistant/
│   ├── __init__.py
│   ├── models.py
│   ├── engine.py
│   ├── market_data.py
│   ├── sec.py
│   └── server.py
├── tests/
│   ├── test_engine.py
│   ├── test_market_data.py
│   ├── test_sec.py
│   └── test_server.py
├── prompts/system_prompt.md
├── examples/portfolio.json
├── opencode.json
├── pyproject.toml
└── README.md
```

| File | What it does |
| --- | --- |
| `src/portfolio_assistant/__init__.py` | Marks the package and re-exports the model and engine helpers. It does not import the network modules, so the engine works without them. |
| `models.py` | Dataclasses for holdings, targets, and the portfolio, plus `load_portfolio()` which reads and validates the JSON file. |
| `engine.py` | Pure math: weights, drift, the rebalance check, and the trade plan. No file or network access. |
| `market_data.py` | yfinance price lookup with one result per ticker, explicit errors, and a 60-second cache. |
| `sec.py` | SEC EDGAR ticker map, recent filings, XBRL facts, and request throttling. |
| `server.py` | The MCP stdio server with the six tools. Logs to stderr, never stdout. |
| `tests/test_engine.py` | Model validation and engine math tests. |
| `tests/test_market_data.py` | Price success, empty data, bad tickers, cache, and invalid input, with the network mocked. |
| `tests/test_sec.py` | Ticker map, filings, facts, missing concepts, ETFs, and missing `SEC_USER_AGENT`, all mocked. |
| `tests/test_server.py` | Each MCP tool's output shape and its error path. |
| `prompts/system_prompt.md` | Rules for the LLM client: use tools only, quote `source` and `as_of`, state missing data plainly. |
| `examples/portfolio.json` | The default example portfolio used when no path is given. |
| `opencode.json` | Registers the MCP server for OpenCode started in this directory. |
| `../opencode.json` | The same registration for OpenCode started at the repository root. |
| `pyproject.toml` | Package metadata, dependencies, pytest settings, and the `portfolio-assistant-server` console script. |
| `.gitignore` | Keeps the virtual environment, caches, and build output out of git. |

## Setup

Requirements:

- Python 3.11 or newer
- Node.js only if you want to use the MCP Inspector
- A free SEC EDGAR User-Agent string (your name and email)

### Windows PowerShell

```powershell
cd "C:\Users\premv\portfolio rebalancer\portfolio_assistant"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

If PowerShell blocks activation, use the interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### macOS / Linux

```bash
cd portfolio_assistant
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

## Environment variables

### `SEC_USER_AGENT` (required for SEC tools)

SEC requires a descriptive `User-Agent` header. Use your name and email:

```powershell
$env:SEC_USER_AGENT = "Jane Doe jane@example.com"
```

```bash
export SEC_USER_AGENT="Jane Doe jane@example.com"
```

Without it, SEC tools return an error explaining how to set it. Market-data and
portfolio tools do not need this variable.

### `PORTFOLIO_PATH` (optional)

Overrides the default portfolio file for the portfolio tools:

```powershell
$env:PORTFOLIO_PATH = "examples/portfolio.json"
```

Resolution order:

1. `portfolio_path` argument to the tool
2. `PORTFOLIO_PATH`
3. `examples/portfolio.json`

Relative paths resolve from the `portfolio_assistant` project directory.

## Portfolio format

`examples/portfolio.json`:

```json
{
  "cash": 2500.0,
  "holdings": [
    { "ticker": "VTI", "shares": 120 },
    { "ticker": "VXUS", "shares": 180 },
    { "ticker": "BND", "shares": 150 },
    { "ticker": "VNQ", "shares": 40 }
  ],
  "targets": [
    { "ticker": "VTI", "target_weight": 0.45 },
    { "ticker": "VXUS", "target_weight": 0.25 },
    { "ticker": "BND", "target_weight": 0.25 },
    { "ticker": "VNQ", "target_weight": 0.05 }
  ]
}
```

Validation rules:

- Tickers are trimmed and uppercased.
- Target weights must sum to `1.0` within `1e-6`.
- Holdings and targets cannot contain duplicate tickers.
- Shares, cash, and target weights must be non-negative; weights must be at most
  `1.0`.
- A holding with no target is treated as target weight `0` and is sold.
- A target with no holding is treated as `0` shares and is bought.

Because target weights sum to `1.0` and total value includes cash, cash has an
implicit target of zero. A plan generally invests available cash, subject to
whole-share rounding.

## Modules

### `market_data.py`

`get_prices(tickers)` returns the latest daily close for each ticker:

```python
{
    "VTI": {
        "price": 250.0,
        "currency": "USD",
        "source": "yfinance",
        "as_of": "2026-11-28T05:00:00Z",
    },
    "BAD": {
        "error": "ValueError: yfinance returned no price history",
        "source": "yfinance",
        "as_of": None,
    },
}
```

- `as_of` is the timestamp of the last daily bar, converted to UTC, not the
  request time.
- Prices and error entries are cached for 60 seconds.
- A failed ticker, empty ticker, or non-positive price gets an explicit error
  entry. Prices are never defaulted.
- Currency may be `null` if yfinance does not provide it. The price itself is
  still real.

### `sec.py`

- `ticker_to_cik(ticker)` reads
  `https://www.sec.gov/files/company_tickers.json` and caches the mapping in
  memory.
- `get_filings(ticker, form_type="10-K", limit=5)` reads the submissions JSON
  and returns `form`, `filing_date`, `report_date`, `accession_number`, and
  `primary_document_url`.
- `get_company_facts(ticker, concepts=None)` reads the XBRL companyfacts JSON.
  The default concepts are `Revenues`, `NetIncomeLoss`, `Assets`,
  `Liabilities`, and `StockholdersEquity`.
- Missing concepts are marked `"not available"` with an empty `values` list.
  Values are never fabricated.
- Each concept returns at most the four most recent reporting periods. Rows are
  deduplicated and sorted by `period_end`, newest first. The result also
  includes `latest_period_end` and `latest_filed`, so an old concept is obvious.
- Companies sometimes stop using an XBRL tag. For example, Apple's recent
  filings no longer use the plain `Revenues` tag, so that concept returns
  values from 2018 while `Assets` returns the latest period. The dates make
  this visible rather than hiding it.
- Requests are throttled to roughly nine per second, below SEC's ten-per-second
  limit.
- Many ETFs/funds (for example VTI and BND) have no CIK in the SEC ticker file
  or no 10-K. In that case the result has an empty `filings` list and a message
  containing “Not applicable for ETFs/funds” instead of an exception.

### `server.py`

The MCP server uses the official Python SDK's `MCPServer` class (the current
name for what was previously called `FastMCP`) over stdio.

Tools:

| Tool | Purpose |
| --- | --- |
| `get_prices` | Latest price per ticker |
| `analyze_portfolio` | Market values, weights, cash weight |
| `check_drift` | Current vs target drift and threshold check |
| `rebalance_plan` | Suggested trades |
| `get_filings` | Recent SEC filings |
| `get_company_facts` | Recent SEC XBRL facts |

Every successful result includes `source` and `as_of`. Every tool catches
failures and returns:

```json
{
  "error": "<clear message>",
  "source": "<source>",
  "as_of": "<timestamp or null>"
}
```

Portfolio tools fetch prices for every held and targeted ticker, then call the
existing engine. If any required price is missing, the tool returns an error
instead of calculating with a guessed price.

Example `analyze_portfolio` result:

```json
{
  "portfolio_path": "C:\\path\\to\\portfolio_assistant\\examples\\portfolio.json",
  "source": "yfinance",
  "as_of": "2026-11-28T21:00:00Z",
  "prices": {
    "VTI": {
      "price": 250.0,
      "currency": "USD",
      "source": "yfinance",
      "as_of": "2026-11-28T21:00:00Z"
    }
  },
  "weights": {
    "total_value": 57500.0,
    "cash": { "market_value": 2500.0, "weight": 0.0434 },
    "holdings": {
      "VTI": { "market_value": 30000.0, "weight": 0.5217 }
    }
  }
}
```

## Running tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

The market-data, SEC, and MCP tests mock all network calls. Running the tests
does not require `SEC_USER_AGENT` or an internet connection.

## Running the MCP server

Activate the virtual environment, set the SEC variable, then run:

```powershell
$env:SEC_USER_AGENT = "Your Name your@email.com"
python -m portfolio_assistant.server
```

Or use the installed console script:

```powershell
.\.venv\Scripts\portfolio-assistant-server.exe
```

The process speaks MCP over **stdin/stdout** and waits for a client. It is not
an HTTP server. Do not add `print()` calls to server code: stdout is reserved
for the protocol. Logs go to stderr.

## Testing with the MCP Inspector

The MCP Inspector is a browser UI for listing and calling tools.

```powershell
$env:SEC_USER_AGENT = "Your Name your@email.com"
npx @modelcontextprotocol/inspector .\.venv\Scripts\python.exe -m portfolio_assistant.server
```

On macOS/Linux, use `.venv/bin/python` instead. Node.js is required for `npx`.
The Inspector opens a local page where you can connect to the stdio server,
list the six tools, and call them with JSON arguments.

## Connecting from OpenCode

The server is registered in `opencode.json`. There are two copies on purpose:

- `..\opencode.json` (repository root) is what OpenCode loads when you start it
  from `portfolio rebalancer`. It sets `"cwd": "portfolio_assistant"`.
- `opencode.json` (this directory) is the same registration for when you start
  OpenCode inside `portfolio_assistant`.

Repository-root version:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "portfolio-assistant": {
        "type": "local",
        "command": [".venv/Scripts/python.exe", "-m", "portfolio_assistant.server"],
        "cwd": "portfolio_assistant",
        "environment": {
          "SEC_USER_AGENT": "{env:SEC_USER_AGENT}",
          "PORTFOLIO_PATH": "{env:PORTFOLIO_PATH}"
        }
      }
    }
  }
}
```

Notes:

- `command` is relative to `cwd`, not to the file. That is why the root version
  uses `.venv/Scripts/python.exe` with `"cwd": "portfolio_assistant"` rather
  than a longer path.
- `command` points at the project venv, so the server works without activating
  the environment first. On macOS/Linux, use `.venv/bin/python`.
- `{env:NAME}` is replaced with the value from the environment OpenCode itself
  inherited. Setting the variable in a new shell is not enough if the OpenCode
  background service is already running. Either start OpenCode from a fresh
  terminal, or run `opencode service restart` after setting it.

Start OpenCode from either directory:

```powershell
cd "C:\Users\premv\portfolio rebalancer"
$env:SEC_USER_AGENT = "Your Name your@email.com"
$env:PORTFOLIO_PATH = "examples/portfolio.json"
opencode
```

Check the connection with `/mcps` inside OpenCode or:

```powershell
opencode mcp list
```

You should see `✓ portfolio-assistant connected`.

OpenCode namespaces MCP tools by server. With the default Code Mode setting,
the six tools are available inside the `execute` tool as
`tools["portfolio-assistant"].get_prices`, `tools["portfolio-assistant"]
.analyze_portfolio`, and so on. Config changes apply live without restarting
OpenCode.

If SEC tools return `SEC_USER_AGENT is not set`, the background service did not
inherit the variable. Set it in the terminal that starts OpenCode, then restart
the service.

Use `prompts/system_prompt.md` as the system prompt for the chat model that will
call these tools.

## Example questions

- "What are my current portfolio weights and cash weight?"
- "Is my portfolio more than 5% away from its targets?"
- "Show me a suggested rebalance plan using whole shares."
- "What were Apple's last five 10-K filing dates?"
- "Show Apple's most recent Revenues, NetIncomeLoss, Assets, Liabilities, and
  StockholdersEquity from SEC XBRL, with source and as_of."
- "Why does VTI have no 10-K filings?"

## Limitations / next steps

- yfinance is an unofficial data source. It can be delayed, rate-limited,
  changed, or unavailable. The server reports failures rather than filling in
  prices.
- SEC filings currently use the `filings.recent` block from the submissions
  JSON. Older filings listed in `filings.files` are not paginated yet.
- SEC company facts use only the `us-gaap` taxonomy. Some companies use
  different tags, so a requested concept may be `"not available"`.
- Each concept returns at most four values. There is no pagination or historical
  charting.
- Many ETFs/funds have no CIK or no 10-K. The SEC tools explain this instead of
  treating it as a crash.
- Caches are in memory only. The market-price cache lasts 60 seconds; the SEC
  ticker map lasts until the process restarts.
- The MCP server is local stdio only. There is no authentication, database, or
  persistent storage.
- Out of scope for now: a verifier, an eval harness, and an optimizer
  (mean-variance or risk parity). The project stops at prices, analysis,
  suggested trades, and SEC data.
- This is not financial advice. Rebalance plans are suggestions for review.
