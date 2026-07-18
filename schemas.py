"""
Canonical schemas for each market-data category we need.

Every adapter must return a pandas DataFrame containing (at least) the REQUIRED
columns of its category, using these exact column names. Validators check only
against these definitions -- which is what keeps validation completely
source-agnostic: swap Prowess for NSE for TrueData and the tests don't change.

Categories mirror the 8 data requirements in India_Market_Data_Sources.xlsx.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Schema:
    """A canonical column contract for one data category."""

    name: str
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()
    description: str = ""


OHLCV = Schema(
    name="ohlcv",
    required=("symbol", "timestamp", "open", "high", "low", "close", "volume"),
    optional=("interval",),
    description="Price bars at any frequency (1-min through daily).",
)

CORPORATE_ACTIONS = Schema(
    name="corporate_actions",
    required=("symbol", "action_type", "ex_date"),
    optional=("ratio", "adjustment_factor", "record_date", "details"),
    description="Splits, bonuses, dividends, rights, mergers, demergers with ex-dates.",
)

INDEX_MEMBERSHIP = Schema(
    name="index_membership",
    required=("index_name", "symbol", "start_date"),
    optional=("end_date",),
    description=(
        "Point-in-time index membership. end_date is NaT/None while a symbol is "
        "still a member; a non-null end_date records a removal."
    ),
)

UNIVERSE = Schema(
    name="universe",
    required=("symbol", "status"),
    optional=("first_date", "last_date", "isin"),
    description=(
        "The full tradable universe including dead names. status is one of "
        "ACTIVE / DELISTED / SUSPENDED / MERGED."
    ),
)

FUNDAMENTALS = Schema(
    name="fundamentals",
    required=("symbol", "period_end", "filing_date"),
    optional=("revenue", "net_profit", "eps", "metric", "value"),
    description=(
        "Fundamentals carrying the actual announcement/filing date, not just the "
        "fiscal period end -- required to avoid look-ahead bias."
    ),
)

FNO = Schema(
    name="fno",
    required=(
        "symbol", "expiry", "timestamp",
        "open", "high", "low", "close",
        "open_interest", "lot_size",
    ),
    optional=("volume", "strike", "option_type", "instrument_type"),
    description="Single-stock & index futures/options with OI, expiry and lot size.",
)

QUOTES = Schema(
    name="quotes",
    required=("symbol", "timestamp", "bid", "ask"),
    optional=("bid_size", "ask_size"),
    description="Best bid/ask (Level-1) snapshots.",
)

SECURITY_MASTER = Schema(
    name="security_master",
    required=("symbol", "isin"),
    optional=("sector", "free_float", "market_cap", "as_of_date", "company_name"),
    description="ISIN, sector/industry, free-float and market-cap history.",
)

ALL: dict[str, Schema] = {
    s.name: s
    for s in (
        OHLCV,
        CORPORATE_ACTIONS,
        INDEX_MEMBERSHIP,
        UNIVERSE,
        FUNDAMENTALS,
        FNO,
        QUOTES,
        SECURITY_MASTER,
    )
}

VALID_ACTION_TYPES = {
    "DIVIDEND", "SPLIT", "BONUS", "RIGHTS", "MERGER", "DEMERGER", "BUYBACK",
}

VALID_STATUSES = {"ACTIVE", "DELISTED", "SUSPENDED", "MERGED"}
