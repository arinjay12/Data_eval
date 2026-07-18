"""
Source-agnostic validators -- the actual "test scripts", one per data category.

Each validator takes a DataFrame that follows the canonical schema (see
schemas.py) and returns a list of CheckResult. It never knows or cares which
source produced the data.

Beyond plain sanity checks, each validator carries the *bias* checks that decide
whether the data is usable for research at all:

  * index_membership -> must contain removals, else it's a snapshot (survivorship bias)
  * universe         -> must contain dead names, else survivorship bias
  * fundamentals     -> filing_date must post-date period_end, else look-ahead bias
  * fno              -> must contain expired contracts, else no historical backtest

Severity:
  "error" -> the data fails our requirement for that category
  "warn"  -> suspicious / worth a look, not disqualifying
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

import schemas


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""
    severity: str = "error"  # "error" | "warn"

    def __str__(self) -> str:
        mark = "PASS" if self.passed else ("WARN" if self.severity == "warn" else "FAIL")
        return f"[{mark}] {self.name}" + (f" -- {self.detail}" if self.detail else "")


def _check(name: str, passed: bool, detail: str = "", severity: str = "error") -> CheckResult:
    return CheckResult(name=name, passed=passed, detail=detail, severity=severity)


def check_schema(df: pd.DataFrame, schema: schemas.Schema) -> list[CheckResult]:
    """Required columns present, and the frame isn't empty."""
    out: list[CheckResult] = []
    out.append(_check("non_empty", len(df) > 0, f"{len(df)} rows"))
    missing = [c for c in schema.required if c not in df.columns]
    out.append(
        _check(
            "required_columns",
            not missing,
            f"missing: {missing}" if missing else f"all {len(schema.required)} present",
        )
    )
    present_optional = [c for c in schema.optional if c in df.columns]
    out.append(
        _check(
            "optional_columns",
            True,
            f"present: {present_optional or 'none'}",
            severity="warn",
        )
    )
    return out


def _has_cols(df: pd.DataFrame, *cols: str) -> bool:
    return all(c in df.columns for c in cols)


# ---------------------------------------------------------------------------
# 1. OHLCV
# ---------------------------------------------------------------------------
def validate_ohlcv(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.OHLCV)
    if not _has_cols(df, "open", "high", "low", "close"):
        return out

    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    out.append(_check("no_null_ohlc", not df[["open", "high", "low", "close"]].isna().any().any()))
    out.append(_check("high_ge_low", bool((h >= l).all()), f"{int((h < l).sum())} violations"))
    out.append(
        _check(
            "high_is_max",
            bool((h >= o).all() and (h >= c).all()),
            f"{int(((h < o) | (h < c)).sum())} violations",
        )
    )
    out.append(
        _check(
            "low_is_min",
            bool((l <= o).all() and (l <= c).all()),
            f"{int(((l > o) | (l > c)).sum())} violations",
        )
    )
    out.append(_check("prices_positive", bool((c > 0).all()), f"{int((c <= 0).sum())} non-positive closes"))

    if "volume" in df.columns:
        out.append(_check("volume_non_negative", bool((df["volume"] >= 0).all())))

    if _has_cols(df, "symbol", "timestamp"):
        dupes = int(df.duplicated(subset=["symbol", "timestamp"]).sum())
        out.append(_check("no_duplicate_bars", dupes == 0, f"{dupes} duplicate (symbol, timestamp)"))
        ts = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
        out.append(_check("timestamps_parse", not ts.isna().any(), f"{int(ts.isna().sum())} unparseable"))
        # Sorted per symbol (a source returning shuffled bars is a red flag)
        sorted_ok = all(
            g.is_monotonic_increasing for _, g in ts.groupby(df["symbol"].values, sort=False)
        )
        out.append(_check("timestamps_sorted_per_symbol", sorted_ok, severity="warn"))
    return out


# ---------------------------------------------------------------------------
# 2. Corporate actions
# ---------------------------------------------------------------------------
def validate_corporate_actions(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.CORPORATE_ACTIONS)

    if "ex_date" in df.columns:
        ex = pd.to_datetime(df["ex_date"], errors="coerce")
        out.append(_check("ex_date_parses", not ex.isna().any(), f"{int(ex.isna().sum())} unparseable/null"))

    if "action_type" in df.columns:
        types = set(df["action_type"].astype(str).str.upper().unique())
        unknown = types - schemas.VALID_ACTION_TYPES
        out.append(
            _check(
                "action_types_known",
                not unknown,
                f"unrecognised: {sorted(unknown)}" if unknown else f"types: {sorted(types)}",
                severity="warn",
            )
        )
        # We need more than dividends to reconstruct adjusted prices.
        structural = {"SPLIT", "BONUS", "MERGER", "DEMERGER", "RIGHTS"} & types
        out.append(
            _check(
                "has_structural_actions",
                bool(structural),
                f"found: {sorted(structural)}" if structural else "only dividends? cannot adjust prices",
            )
        )

    # Either an explicit adjustment factor, or a ratio we can derive one from.
    has_factor = "adjustment_factor" in df.columns
    has_ratio = "ratio" in df.columns
    out.append(
        _check(
            "adjustment_derivable",
            has_factor or has_ratio,
            "adjustment_factor present" if has_factor else ("ratio present" if has_ratio else
                                                            "neither adjustment_factor nor ratio -- cannot adjust prices"),
        )
    )
    if has_factor:
        af = pd.to_numeric(df["adjustment_factor"], errors="coerce")
        out.append(_check("adjustment_factor_positive", bool((af.dropna() > 0).all())))
    return out


# ---------------------------------------------------------------------------
# 3. Point-in-time index membership
# ---------------------------------------------------------------------------
def validate_index_membership(df: pd.DataFrame, expected_size: dict[str, int] | None = None) -> list[CheckResult]:
    out = check_schema(df, schemas.INDEX_MEMBERSHIP)
    if not _has_cols(df, "index_name", "symbol", "start_date"):
        return out

    start = pd.to_datetime(df["start_date"], errors="coerce")
    out.append(_check("start_date_parses", not start.isna().any(), f"{int(start.isna().sum())} unparseable"))

    # THE point-in-time check: a current-constituents snapshot has no removals.
    if "end_date" in df.columns:
        end = pd.to_datetime(df["end_date"], errors="coerce")
        removals = int(end.notna().sum())
        out.append(
            _check(
                "is_point_in_time",
                removals > 0,
                f"{removals} removals recorded" if removals
                else "no end_date populated -- this is a CURRENT SNAPSHOT, not PIT (survivorship bias)",
            )
        )
        both = start.notna() & end.notna()
        out.append(
            _check(
                "start_before_end",
                bool((start[both] <= end[both]).all()),
                f"{int((start[both] > end[both]).sum())} rows end before they start",
            )
        )
    else:
        out.append(_check("is_point_in_time", False, "no end_date column -- snapshot only, cannot do PIT"))

    dupes = int(df.duplicated(subset=["index_name", "symbol", "start_date"]).sum())
    out.append(_check("no_duplicate_spans", dupes == 0, f"{dupes} duplicates"))

    # Constituent count at a given time should match the index name (NIFTY 50 -> 50).
    if expected_size:
        for index_name, size in expected_size.items():
            sub = df[df["index_name"] == index_name]
            if sub.empty:
                out.append(_check(f"size_{index_name}", False, "index not present in data", severity="warn"))
                continue
            end_sub = pd.to_datetime(sub["end_date"], errors="coerce") if "end_date" in sub.columns else pd.Series(pd.NaT, index=sub.index)
            current = int(end_sub.isna().sum())
            out.append(
                _check(
                    f"size_{index_name}",
                    current == size,
                    f"{current} current members (expected {size})",
                    severity="warn",
                )
            )
    return out


# ---------------------------------------------------------------------------
# 4. Survivorship-bias-free universe
# ---------------------------------------------------------------------------
def validate_universe(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.UNIVERSE)
    if "status" not in df.columns:
        return out

    statuses = df["status"].astype(str).str.upper()
    unknown = set(statuses.unique()) - schemas.VALID_STATUSES
    out.append(_check("statuses_known", not unknown, f"unrecognised: {sorted(unknown)}" if unknown else "", severity="warn"))

    dead = int((statuses != "ACTIVE").sum())
    out.append(
        _check(
            "has_dead_symbols",
            dead > 0,
            f"{dead} delisted/suspended/merged of {len(df)}"
            if dead
            else "ALL symbols are ACTIVE -- survivorship-biased universe",
        )
    )

    if "last_date" in df.columns:
        last = pd.to_datetime(df["last_date"], errors="coerce")
        dead_mask = statuses != "ACTIVE"
        if dead_mask.any():
            out.append(
                _check(
                    "dead_symbols_have_last_date",
                    bool(last[dead_mask].notna().all()),
                    f"{int(last[dead_mask].isna().sum())} dead symbols missing last_date",
                )
            )
    out.append(_check("no_duplicate_symbols", int(df["symbol"].duplicated().sum()) == 0))
    return out


# ---------------------------------------------------------------------------
# 5. Fundamentals with filing dates
# ---------------------------------------------------------------------------
def validate_fundamentals(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.FUNDAMENTALS)
    if not _has_cols(df, "period_end", "filing_date"):
        return out

    period_end = pd.to_datetime(df["period_end"], errors="coerce")
    filing = pd.to_datetime(df["filing_date"], errors="coerce")

    out.append(_check("filing_date_present", not filing.isna().any(), f"{int(filing.isna().sum())} null filing dates"))
    out.append(_check("period_end_parses", not period_end.isna().any()))

    both = period_end.notna() & filing.notna()
    if both.any():
        # THE look-ahead check: you cannot know results before they're announced.
        bad = int((filing[both] < period_end[both]).sum())
        out.append(
            _check(
                "filing_after_period_end",
                bad == 0,
                f"{bad} rows filed BEFORE period end -- look-ahead bias / filing_date is fake",
            )
        )
        lag = (filing[both] - period_end[both]).dt.days
        # A source that just copies period_end into filing_date shows zero lag.
        out.append(
            _check(
                "filing_lag_realistic",
                bool(lag.median() > 0),
                f"median lag {lag.median():.0f}d, min {lag.min():.0f}d, max {lag.max():.0f}d"
                + (" -- zero lag suggests filing_date == period_end (not real)" if lag.median() <= 0 else ""),
            )
        )
        out.append(
            _check(
                "filing_lag_sane_upper",
                bool(lag.max() < 400),
                f"max lag {lag.max():.0f}d",
                severity="warn",
            )
        )
    return out


# ---------------------------------------------------------------------------
# 6. F&O
# ---------------------------------------------------------------------------
def validate_fno(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.FNO)

    # An untraded contract legitimately reports OHLC = 0 with close = settlement
    # price (NSE convention), so OHLC sanity only applies to contracts that
    # actually traded. Applying it to the full frame produces false failures.
    if "volume" in df.columns:
        vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
        traded = df[vol > 0]
        out.append(
            _check(
                "untraded_share",
                True,
                f"{float((vol == 0).mean() * 100):.1f}% of rows untraded "
                f"(OHLC=0, close=settlement) -- excluded from OHLC checks",
                severity="warn",
            )
        )
    else:
        traded = df
    if len(traded):
        out.extend(r for r in validate_ohlcv(traded) if r.name in {"high_ge_low", "high_is_max", "low_is_min"})

    if "open_interest" in df.columns:
        oi = pd.to_numeric(df["open_interest"], errors="coerce")
        out.append(_check("oi_non_negative", bool((oi.dropna() >= 0).all())))
        oi_any = bool((oi.fillna(0) > 0).any())
        out.append(
            _check(
                "oi_not_all_zero",
                oi_any,
                f"{int((oi.fillna(0) > 0).sum())} rows with OI > 0" if oi_any else "all OI is zero/missing",
            )
        )

    if "lot_size" in df.columns:
        ls = pd.to_numeric(df["lot_size"], errors="coerce")
        out.append(_check("lot_size_positive", bool((ls.dropna() > 0).all())))

    if _has_cols(df, "expiry", "timestamp"):
        exp = pd.to_datetime(df["expiry"], errors="coerce")
        ts = pd.to_datetime(df["timestamp"], errors="coerce")
        out.append(_check("expiry_parses", not exp.isna().any()))
        both = exp.notna() & ts.notna()
        out.append(
            _check(
                "bar_not_after_expiry",
                bool((ts[both].dt.normalize() <= exp[both].dt.normalize()).all()),
                f"{int((ts[both].dt.normalize() > exp[both].dt.normalize()).sum())} bars dated after contract expiry",
            )
        )
        # Historical F&O must include contracts that have already expired.
        expired = int((exp < pd.Timestamp.now().normalize()).sum())
        out.append(
            _check(
                "has_expired_contracts",
                expired > 0,
                f"{expired} rows on expired contracts"
                if expired
                else "only live contracts -- cannot backtest F&O historically",
            )
        )
    return out


# ---------------------------------------------------------------------------
# 7. Bid-ask quotes
# ---------------------------------------------------------------------------
def validate_quotes(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.QUOTES)
    if not _has_cols(df, "bid", "ask"):
        return out

    bid = pd.to_numeric(df["bid"], errors="coerce")
    ask = pd.to_numeric(df["ask"], errors="coerce")
    out.append(_check("no_null_quotes", not (bid.isna() | ask.isna()).any()))
    out.append(_check("bid_positive", bool((bid.dropna() > 0).all())))
    out.append(_check("ask_positive", bool((ask.dropna() > 0).all())))

    both = bid.notna() & ask.notna()
    crossed = int((bid[both] > ask[both]).sum())
    out.append(_check("bid_le_ask", crossed == 0, f"{crossed} crossed quotes"))

    if both.any():
        mid = (bid[both] + ask[both]) / 2
        spread_pct = ((ask[both] - bid[both]) / mid * 100)
        out.append(
            _check(
                "spread_reasonable",
                bool((spread_pct < 10).all()),
                f"median {spread_pct.median():.3f}%, max {spread_pct.max():.2f}%",
                severity="warn",
            )
        )
    if _has_cols(df, "symbol", "timestamp"):
        ts = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
        out.append(_check("timestamps_parse", not ts.isna().any()))
    return out


# ---------------------------------------------------------------------------
# 8. Security master
# ---------------------------------------------------------------------------
def validate_security_master(df: pd.DataFrame) -> list[CheckResult]:
    out = check_schema(df, schemas.SECURITY_MASTER)

    if "isin" in df.columns:
        isin = df["isin"].astype(str).str.strip().str.upper()
        well_formed = isin.str.match(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
        out.append(
            _check(
                "isin_well_formed",
                bool(well_formed.all()),
                f"{int((~well_formed).sum())} malformed of {len(isin)}",
            )
        )
        indian = isin.str.startswith("IN")
        out.append(_check("isin_indian", bool(indian.all()), f"{int((~indian).sum())} non-IN ISINs", severity="warn"))
        out.append(_check("isin_unique", int(isin.duplicated().sum()) == 0, f"{int(isin.duplicated().sum())} duplicates"))

    for col, lo, hi in (("free_float", 0.0, 100.0), ("market_cap", 0.0, float("inf"))):
        if col in df.columns:
            v = pd.to_numeric(df[col], errors="coerce")
            coverage = float(v.notna().mean() * 100)
            out.append(_check(f"{col}_coverage", coverage > 0, f"{coverage:.1f}% of rows populated", severity="warn"))
            in_range = v.dropna().between(lo, hi)
            out.append(_check(f"{col}_in_range", bool(in_range.all()), f"{int((~in_range).sum())} out of [{lo}, {hi}]"))

    if "sector" in df.columns:
        coverage = float(df["sector"].notna().mean() * 100)
        out.append(_check("sector_coverage", coverage > 0, f"{coverage:.1f}% populated"))

    # Market-cap *history* means many dates per symbol, not one snapshot.
    if _has_cols(df, "market_cap", "as_of_date", "symbol"):
        per_symbol_dates = df.groupby("symbol")["as_of_date"].nunique()
        out.append(
            _check(
                "market_cap_is_history",
                bool((per_symbol_dates > 1).any()),
                f"max {int(per_symbol_dates.max())} dates/symbol"
                if len(per_symbol_dates)
                else "" ,
            )
        )
    elif "market_cap" in df.columns:
        out.append(_check("market_cap_is_history", False, "no as_of_date column -- snapshot only, no history", severity="warn"))
    return out


VALIDATORS = {
    "ohlcv": validate_ohlcv,
    "corporate_actions": validate_corporate_actions,
    "index_membership": validate_index_membership,
    "universe": validate_universe,
    "fundamentals": validate_fundamentals,
    "fno": validate_fno,
    "quotes": validate_quotes,
    "security_master": validate_security_master,
}


def summarise(results: list[CheckResult]) -> tuple[int, int, int]:
    """Return (passed, failed, warnings)."""
    passed = sum(1 for r in results if r.passed)
    failed = sum(1 for r in results if not r.passed and r.severity == "error")
    warned = sum(1 for r in results if not r.passed and r.severity == "warn")
    return passed, failed, warned
