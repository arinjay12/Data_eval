"""
Self-test for the validators.

Proves each validator actually works by feeding it two fixtures:
  * a CLEAN frame  -> the validator must report no errors
  * a BROKEN frame -> the validator must catch the specific defect

This is what makes the validators trustworthy before we point them at a real
source: a test that never fails on bad data is worthless.

Run:  python selftest.py
"""
from __future__ import annotations

import sys

import pandas as pd

import validators as V


def _res(results, name):
    for r in results:
        if r.name == name:
            return r
    raise AssertionError(f"check {name!r} not produced. Got: {[r.name for r in results]}")


def _no_errors(results) -> bool:
    return all(r.passed or r.severity == "warn" for r in results)


CASES: list[tuple[str, bool]] = []


def case(desc: str, ok: bool) -> None:
    CASES.append((desc, ok))
    print(("  ok   " if ok else "  FAIL ") + desc)


# ---------------------------------------------------------------- OHLCV
def test_ohlcv() -> None:
    print("\nOHLCV")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE"] * 3,
        "timestamp": pd.to_datetime(["2024-01-01 09:15", "2024-01-01 09:16", "2024-01-01 09:17"]),
        "open": [100.0, 101.0, 102.0],
        "high": [102.0, 103.0, 104.0],
        "low": [99.0, 100.5, 101.0],
        "close": [101.0, 102.0, 103.0],
        "volume": [1000, 1200, 900],
    })
    case("clean frame passes", _no_errors(V.validate_ohlcv(clean)))

    broken = clean.copy()
    broken.loc[1, "high"] = 50.0  # high below low
    r = V.validate_ohlcv(broken)
    case("catches high < low", not _res(r, "high_ge_low").passed)

    dupes = pd.concat([clean, clean.iloc[[0]]], ignore_index=True)
    case("catches duplicate bars", not _res(V.validate_ohlcv(dupes), "no_duplicate_bars").passed)

    neg = clean.copy()
    neg.loc[0, "volume"] = -5
    case("catches negative volume", not _res(V.validate_ohlcv(neg), "volume_non_negative").passed)


# ------------------------------------------------- corporate actions
def test_corporate_actions() -> None:
    print("\nCorporate actions")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE", "TCS"],
        "action_type": ["SPLIT", "DIVIDEND"],
        "ex_date": pd.to_datetime(["2024-03-01", "2024-05-10"]),
        "adjustment_factor": [0.5, 0.99],
    })
    case("clean frame passes", _no_errors(V.validate_corporate_actions(clean)))

    div_only = pd.DataFrame({
        "symbol": ["TCS"], "action_type": ["DIVIDEND"],
        "ex_date": pd.to_datetime(["2024-05-10"]), "adjustment_factor": [0.99],
    })
    case("catches dividends-only (no splits/bonuses)",
         not _res(V.validate_corporate_actions(div_only), "has_structural_actions").passed)

    no_factor = clean.drop(columns=["adjustment_factor"])
    case("catches missing adjustment factor/ratio",
         not _res(V.validate_corporate_actions(no_factor), "adjustment_derivable").passed)


# -------------------------------------------- PIT index membership
def test_index_membership() -> None:
    print("\nIndex membership")
    clean = pd.DataFrame({
        "index_name": ["NIFTY 50"] * 3,
        "symbol": ["RELIANCE", "TCS", "YESBANK"],
        "start_date": pd.to_datetime(["2010-01-01", "2010-01-01", "2010-01-01"]),
        "end_date": pd.to_datetime([None, None, "2020-03-19"]),  # a real removal
    })
    case("clean PIT frame passes", _no_errors(V.validate_index_membership(clean)))

    # A current-constituents snapshot: no removals -> survivorship bias.
    snapshot = clean.copy()
    snapshot["end_date"] = pd.NaT
    case("catches snapshot masquerading as PIT",
         not _res(V.validate_index_membership(snapshot), "is_point_in_time").passed)

    no_end_col = clean.drop(columns=["end_date"])
    case("catches missing end_date column",
         not _res(V.validate_index_membership(no_end_col), "is_point_in_time").passed)

    backwards = clean.copy()
    backwards.loc[2, "end_date"] = pd.Timestamp("2000-01-01")  # ends before it starts
    case("catches end before start",
         not _res(V.validate_index_membership(backwards), "start_before_end").passed)


# ------------------------------------------------------- universe
def test_universe() -> None:
    print("\nUniverse (survivorship)")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE", "YESBANK", "SATYAM"],
        "status": ["ACTIVE", "ACTIVE", "DELISTED"],
        "last_date": pd.to_datetime([None, None, "2013-06-01"]),
    })
    case("clean frame passes", _no_errors(V.validate_universe(clean)))

    survivors_only = pd.DataFrame({"symbol": ["RELIANCE", "TCS"], "status": ["ACTIVE", "ACTIVE"]})
    case("catches survivorship-biased universe",
         not _res(V.validate_universe(survivors_only), "has_dead_symbols").passed)

    missing_last = clean.copy()
    missing_last.loc[2, "last_date"] = pd.NaT
    case("catches dead symbol without last_date",
         not _res(V.validate_universe(missing_last), "dead_symbols_have_last_date").passed)


# --------------------------------------------------- fundamentals
def test_fundamentals() -> None:
    print("\nFundamentals (look-ahead)")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE", "TCS"],
        "period_end": pd.to_datetime(["2024-03-31", "2024-03-31"]),
        "filing_date": pd.to_datetime(["2024-04-22", "2024-04-12"]),  # announced after quarter end
    })
    case("clean frame passes", _no_errors(V.validate_fundamentals(clean)))

    lookahead = clean.copy()
    lookahead.loc[0, "filing_date"] = pd.Timestamp("2024-03-01")  # filed before period end (!)
    case("catches filing before period end (look-ahead)",
         not _res(V.validate_fundamentals(lookahead), "filing_after_period_end").passed)

    fake = pd.DataFrame({  # filing_date is just a copy of period_end
        "symbol": ["RELIANCE"], "period_end": pd.to_datetime(["2024-03-31"]),
        "filing_date": pd.to_datetime(["2024-03-31"]),
    })
    case("catches fake filing_date (zero lag)",
         not _res(V.validate_fundamentals(fake), "filing_lag_realistic").passed)


# ----------------------------------------------------------- F&O
def test_fno() -> None:
    print("\nF&O")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE", "RELIANCE"],
        "expiry": pd.to_datetime(["2024-01-25", "2024-02-29"]),
        "timestamp": pd.to_datetime(["2024-01-02", "2024-01-02"]),
        "open": [2500.0, 2510.0], "high": [2520.0, 2530.0],
        "low": [2490.0, 2500.0], "close": [2510.0, 2520.0],
        "open_interest": [10000, 5000], "lot_size": [250, 250],
    })
    case("clean frame passes", _no_errors(V.validate_fno(clean)))

    future_only = clean.copy()
    future_only["expiry"] = pd.Timestamp.now().normalize() + pd.Timedelta(days=30)
    future_only["timestamp"] = pd.Timestamp.now().normalize()
    case("catches live-contracts-only (no history)",
         not _res(V.validate_fno(future_only), "has_expired_contracts").passed)

    after_exp = clean.copy()
    after_exp.loc[0, "timestamp"] = pd.Timestamp("2024-02-01")  # bar dated after expiry
    case("catches bar after expiry",
         not _res(V.validate_fno(after_exp), "bar_not_after_expiry").passed)

    zero_oi = clean.copy()
    zero_oi["open_interest"] = 0
    case("catches all-zero open interest",
         not _res(V.validate_fno(zero_oi), "oi_not_all_zero").passed)


# -------------------------------------------------------- quotes
def test_quotes() -> None:
    print("\nBid-ask quotes")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE"] * 2,
        "timestamp": pd.to_datetime(["2024-01-01 09:15:00", "2024-01-01 09:15:01"]),
        "bid": [2499.5, 2499.6], "ask": [2500.0, 2500.1],
    })
    case("clean frame passes", _no_errors(V.validate_quotes(clean)))

    crossed = clean.copy()
    crossed.loc[0, "bid"] = 2600.0  # bid above ask
    case("catches crossed quote", not _res(V.validate_quotes(crossed), "bid_le_ask").passed)

    neg = clean.copy()
    neg.loc[0, "bid"] = -1.0
    case("catches non-positive bid", not _res(V.validate_quotes(neg), "bid_positive").passed)


# ------------------------------------------------ security master
def test_security_master() -> None:
    print("\nSecurity master")
    clean = pd.DataFrame({
        "symbol": ["RELIANCE", "TCS"],
        "isin": ["INE002A01018", "INE467B01029"],
        "sector": ["Energy", "IT"],
        "free_float": [49.1, 27.9],
    })
    case("clean frame passes", _no_errors(V.validate_security_master(clean)))

    bad_isin = clean.copy()
    bad_isin.loc[0, "isin"] = "NOTANISIN"
    case("catches malformed ISIN",
         not _res(V.validate_security_master(bad_isin), "isin_well_formed").passed)

    dupe_isin = clean.copy()
    dupe_isin.loc[1, "isin"] = "INE002A01018"
    case("catches duplicate ISIN",
         not _res(V.validate_security_master(dupe_isin), "isin_unique").passed)

    bad_ff = clean.copy()
    bad_ff.loc[0, "free_float"] = 150.0  # >100%
    case("catches free_float out of range",
         not _res(V.validate_security_master(bad_ff), "free_float_in_range").passed)

    snap = clean.assign(market_cap=[1e12, 5e11])
    case("flags market cap snapshot (no history)",
         not _res(V.validate_security_master(snap), "market_cap_is_history").passed)


def main() -> int:
    print("=" * 62)
    print("VALIDATOR SELF-TEST -- clean data must pass, broken data must fail")
    print("=" * 62)
    for fn in (test_ohlcv, test_corporate_actions, test_index_membership,
               test_universe, test_fundamentals, test_fno, test_quotes,
               test_security_master):
        fn()

    failed = [d for d, ok in CASES if not ok]
    print("\n" + "=" * 62)
    print(f"{len(CASES) - len(failed)}/{len(CASES)} self-test cases passed")
    if failed:
        print("\nFailures:")
        for d in failed:
            print("  -", d)
        return 1
    print("All validators behave correctly on both clean and broken data.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
