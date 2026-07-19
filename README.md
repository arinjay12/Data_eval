# Market Data Source Evaluation

Test scripts that validate market-data feeds across eight data categories required for
Indian-equity research: OHLCV, corporate actions, index membership, survivorship-bias-free
universe, fundamentals with filing dates, F&O, bid-ask quotes, and security master.

Each category has a validator that answers two questions for any dataset:

1. Is the data structurally correct?
2. Is it free of the biases that would invalidate a backtest?

## Design

Validation is source-agnostic; only data fetching is source-specific. The two concerns are
separated so validators are written once and reused across every source:

```
  source  ->  adapter  ->  canonical schema  ->  validator  ->  verdict
             (per source)   (schemas.py)      (source-agnostic)
```

Adding a new source requires only one adapter; the validators do not change.

| File | Purpose |
|---|---|
| `schemas.py` | Canonical column contract for each category |
| `validators.py` | One validator per category (the test scripts), source-agnostic |
| `adapters.py` | Source-specific fetch and normalisation |
| `run_checks.py` | Runs each adapter through its validator and prints a report |
| `selftest.py` | Verifies the validators against clean and deliberately broken fixtures |

## Requirements

```bash
pip install -r requirements.txt   # pandas, requests
```

Python 3.10+.

## Usage

```bash
python selftest.py                 # verify the validators (29 fixture cases)
python run_checks.py               # run all adapters against their sources
python run_checks.py --list        # list configured adapters

# sources requiring credentials
PROWESS_API_KEY=...  DHAN_ACCESS_TOKEN=...  python run_checks.py
```

Credentials are read from environment variables only.

Data already held as a CSV or DataFrame can be validated directly, without an adapter:

```python
import pandas as pd
import validators as V

df = pd.read_csv("my_data.csv")   # columns renamed to the schema (see schemas.py)
for result in V.validate_corporate_actions(df):
    print(result)
```

## Validation checks

Alongside structural checks (high ≥ low, bid ≤ ask, ISIN format, positive prices), each
validator applies the bias check that determines research-usability for its category:

| Category | Key check | Requirement |
|---|---|---|
| `ohlcv` | OHLC consistency, no duplicate bars, sorted timestamps | Clean price series |
| `corporate_actions` | `has_structural_actions`, `adjustment_derivable` | Splits/bonuses and an adjustment factor, not dividends alone |
| `index_membership` | `is_point_in_time` | Membership history must record removals, not a current snapshot |
| `universe` | `has_dead_symbols` | Universe must include delisted/suspended/merged names |
| `fundamentals` | `filing_after_period_end`, `filing_lag_realistic` | Filing date must post-date the fiscal period with a realistic lag |
| `fno` | `has_expired_contracts`, OI present | Historical (expired) contracts, open interest, expiry, lot size |
| `quotes` | `bid_le_ask`, spread sanity | Non-crossed best bid/ask |
| `security_master` | `isin_well_formed`, `market_cap_is_history` | Valid ISIN; market cap as history, not a snapshot |

## Configured adapters and results

| Category | Source | Result |
|---|---|---|
| security_master | NSE `EQUITY_L.csv` | Usable — 0 failures |
| ohlcv (daily) | NSE CM Bhavcopy | Usable — 2,386 symbols, 0 failures |
| fno | NSE F&O Bhavcopy | Usable — open interest, expiry, lot size and expired contracts present |
| fundamentals | CMIE Prowess (board meeting dates) | Usable — filing dates post-date fiscal periods with realistic lag |
| index_membership | niftyindices CSV | Not usable — current snapshot only, no membership dates |
| ohlcv (1-min) | Dhan API | Requires `DHAN_ACCESS_TOKEN` |

Notes:

- NSE bhavcopy archives provide clean daily OHLCV, F&O (with open interest, expiry and lot
  size, including expired contracts) and an ISIN security master.
- The free niftyindices constituent CSV is a current snapshot without membership dates and
  therefore fails the point-in-time check.
- Prowess fundamentals require the filing/announcement date to be sourced from the board
  meeting report; ratio-only reports carry fiscal period ends without filing dates, and the
  adapter leaves `filing_date` unset for those so the validator flags the gap rather than
  masking it.

## Open items

- Point-in-time index membership is not covered by any configured free source; options are
  parsing the niftyindices PDF archives or an institutional feed.
- Survivorship-bias-free universe has no adapter yet; it can be built by accumulating NSE
  bhavcopy over time and recording delisting events. The `universe` validator is ready.
- Bid-ask quote history has no free source; the `quotes` validator is ready for a paid feed.
- Dhan intraday OHLCV requires a token and a security-id mapping.
