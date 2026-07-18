# Market Data Source Evaluation

Test scripts for each data category we need (per `India_Market_Data_Sources.xlsx`),
built to answer two questions per category:

1. **Can we actually get it** from a source we have access to?
2. **Is what we get good enough** for bias-free research?

## Design: why the tests don't depend on the source

Validation logic *is* source-agnostic; fetching *isn't*. So the source-dependence is
isolated into thin adapters:

```
  source  ->  adapter  ->  canonical schema  ->  validator  ->  verdict
             (per source)   (schemas.py)      (source-agnostic)
```

Adding a vendor = writing one adapter. The tests come for free.

| File | Purpose |
|---|---|
| `schemas.py` | Canonical column contract per category |
| `validators.py` | The test scripts — one validator per category, source-agnostic |
| `adapters.py` | The only source-specific code: fetch + normalise |
| `run_checks.py` | Runs every adapter through its validator, prints a report |
| `selftest.py` | Proves the validators work (clean data passes, broken data fails) |

## Run

```bash
python selftest.py                 # verify the validators themselves (29 cases)
python run_checks.py               # run all adapters against live sources
python run_checks.py --list        # show what's wired up

# with credentials
PROWESS_API_KEY=...  DHAN_ACCESS_TOKEN=...  python run_checks.py
```

Credentials come from env vars only — never hardcoded.

## The checks that actually matter

Beyond sanity checks (high >= low, bid <= ask, ISIN well-formed), each validator
carries the **bias check** that decides whether the data is usable at all:

| Category | Bias check | Why |
|---|---|---|
| `index_membership` | `is_point_in_time` — must contain removals | No removals = current snapshot = survivorship bias |
| `universe` | `has_dead_symbols` | All-ACTIVE universe = survivorship bias |
| `fundamentals` | `filing_after_period_end` + `filing_lag_realistic` | Filing date must post-date the quarter, with realistic lag — otherwise look-ahead bias (or a fake filing_date copied from period_end) |
| `fno` | `has_expired_contracts` | Live contracts only = can't backtest |
| `corporate_actions` | `has_structural_actions` + `adjustment_derivable` | Dividends alone can't adjust prices |
| `security_master` | `market_cap_is_history` | Snapshot ≠ history |

## Results (last run)

| Category | Source | Verdict |
|---|---|---|
| security_master | NSE `EQUITY_L.csv` | ✅ USABLE — 0 fail |
| ohlcv (daily) | NSE CM Bhavcopy | ✅ USABLE — 2,386 symbols, 0 fail |
| fno | NSE F&O Bhavcopy | ✅ USABLE — 49,797 expired-contract rows, OI + expiry + lot size all present |
| fundamentals (PIT) | CMIE Prowess — Board Meeting Dates | ✅ USABLE — 52 result meetings since 2013, filing lag 9–24d (median 14d) |
| index_membership | niftyindices CSV | ❌ NOT USABLE — snapshot only, no membership dates |
| ohlcv (1-min) | Dhan API | ⏳ UNAVAILABLE — needs `DHAN_ACCESS_TOKEN` |

### Prowess: how point-in-time fundamentals actually work

The **`Board Meetings Dates & Purpose`** report (`boardmeet`) is the key. Results become
public when the board approves them, so **the board meeting date is the true filing date**.

The report returns *two* dates and picking the wrong one silently reintroduces look-ahead bias:

| Column | Meaning | Use as filing_date? |
|---|---|---|
| Announcement date | When the company said a meeting *will* be held — precedes the results existing | ❌ No |
| **Board meeting date** | When results were approved / published | ✅ **Yes** |

Verified on Infosys: every filing_date lands after its period_end, lag 9–24 days
(median 14) — realistic, and Infosys is a known-fast reporter.

Ratio reports (e.g. `Profitability`) carry **no** filing date — only fiscal period ends —
so they cannot support PIT research on their own. `ProwessReportAdapter` deliberately
leaves `filing_date` as NaT for those rather than faking it with `period_end`, so the
validator reports the risk instead of hiding it.

`period_end` is currently *inferred* as the quarter closing just before the board meeting
(standard convention). For an exact period_end, join with `Interim Quarterly Performance`
on filing_date.

### What the run proved

- **NSE free data is genuinely good** for daily OHLCV, F&O (with OI/expiry/lot size,
  including expired contracts) and the ISIN security master. All validate clean.
- **niftyindices free CSV cannot do point-in-time membership** — it's a current
  constituent list with no start/end dates. The validator catches this automatically.
  PIT membership needs the PDF archives (parsing) or Prowess.
- **Two findings were my bugs, not bad data** (both fixed, worth knowing):
  - F&O showed 21,904 "high < close" violations — *all* had `volume == 0`. Untraded
    contracts legitimately report `OHLC = 0` with `close = settlement price`. OHLC
    sanity now only applies to contracts that actually traded (0 violations there).
  - `has_expired_contracts` failed because I fetched *today's* bhavcopy, which by
    definition holds only live contracts. The adapter now pulls a historical date
    (~120 days back), and expired contracts appear as expected.

## Open items

- **Point-in-time index membership (req #2)** — still unsolved by *both* the free sources
  *and* Prowess's report list. niftyindices' free CSV is a snapshot; the Prowess Report
  Viewer shows no index-membership report. Options: parse the niftyindices PDF archives
  (Apr-2013 onward), or check whether Prowess Query Builder exposes membership as a
  queryable field. **This is now the single biggest gap.**
- **Prowess `period_end`** — currently inferred as the quarter closing just before the
  board meeting. Export the `Interim Quarterly Performance` batch file to join exact
  period ends and attach real financial line items to each filing date.
- **Prowess coverage** — verified on one company (Infosys). Scale to a universe via the
  Batch API (`sendbatch`/`getbatch`) with a multi-company query, and re-check the filing-lag
  distribution across slower reporters (Infosys is unusually fast; expect longer lags).
- **Dhan**: set `DHAN_ACCESS_TOKEN` and reuse `tidetrader.brokers.dhan.DhanBroker.get_intraday_data()`,
  normalising to the `ohlcv` schema.
- **Survivorship-bias-free universe (req #3)**: no adapter yet. Built by accumulating NSE
  bhavcopy over time and logging delisting events — a symbol that stops appearing is
  the delisting signal. The `universe` validator is ready for it. Prowess also covers dead
  companies and may be the faster route.
- **Bid-ask (`quotes`)**: no free source exists. Validator is ready for TrueData/GDFL.
