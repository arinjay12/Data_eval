"""
Thin per-source adapters.

Each adapter does exactly two things:
  1. fetch raw data from one source
  2. normalise it into the canonical schema (see schemas.py)

That's the ONLY source-specific code in this project -- everything downstream
(the validators) is source-agnostic. To evaluate a new vendor, write one adapter;
the tests come for free.

Credentials are read from environment variables, never hardcoded:
    PROWESS_API_KEY   - CMIE Prowess
    DHAN_ACCESS_TOKEN - Dhan broker API
"""
from __future__ import annotations

import io
import os
import zipfile
from datetime import date, timedelta

import pandas as pd
import requests


class AdapterUnavailable(RuntimeError):
    """Raised when an adapter cannot run (missing credentials, blocked, etc.)."""


NSE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


class Adapter:
    """Base adapter. Subclasses set `name`, `category` and implement fetch()."""

    name: str = "base"
    category: str = ""
    source_note: str = ""

    def fetch(self) -> pd.DataFrame:  # pragma: no cover - interface
        raise NotImplementedError


def _nse_session() -> requests.Session:
    """NSE blocks bare requests; prime a session for cookies first."""
    s = requests.Session()
    s.headers.update(NSE_HEADERS)
    try:
        s.get("https://www.nseindia.com", timeout=20)
    except requests.RequestException:
        pass
    return s


def _recent_trading_days(n: int = 10, days_back: int = 1) -> list[date]:
    """
    Weekdays going backwards from `days_back` days ago, most recent first.
    (Skips weekends; holidays are handled by just trying the next candidate.)
    """
    out, d = [], date.today() - timedelta(days=days_back)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def _download_bhavcopy(session: requests.Session, url: str) -> pd.DataFrame | None:
    try:
        r = session.get(url, timeout=45)
    except requests.RequestException as e:
        raise AdapterUnavailable(f"network error: {e}") from e
    if r.status_code != 200 or not r.content[:2] == b"PK":
        return None
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        with z.open(z.namelist()[0]) as f:
            return pd.read_csv(f)


# ---------------------------------------------------------------------------
# NSE -- security master (ISIN)
# ---------------------------------------------------------------------------
class NSEEquityListAdapter(Adapter):
    name = "NSE EQUITY_L.csv"
    category = "security_master"
    source_note = "Free. Symbol/ISIN/series/listing date. No sector, free-float or mcap."

    URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"

    def fetch(self) -> pd.DataFrame:
        s = _nse_session()
        try:
            r = s.get(self.URL, timeout=45)
        except requests.RequestException as e:
            raise AdapterUnavailable(f"network error: {e}") from e
        if r.status_code != 200:
            raise AdapterUnavailable(f"HTTP {r.status_code} (NSE may be blocking this IP)")
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = [c.strip() for c in df.columns]
        return pd.DataFrame({
            "symbol": df["SYMBOL"].astype(str).str.strip(),
            "isin": df[" ISIN NUMBER"].astype(str).str.strip()
            if " ISIN NUMBER" in df.columns else df["ISIN NUMBER"].astype(str).str.strip(),
            "company_name": df[" NAME OF COMPANY"].astype(str).str.strip()
            if " NAME OF COMPANY" in df.columns else df["NAME OF COMPANY"],
        })


# ---------------------------------------------------------------------------
# NSE -- daily OHLCV (cash market bhavcopy)
# ---------------------------------------------------------------------------
class NSEBhavcopyOHLCVAdapter(Adapter):
    name = "NSE CM Bhavcopy"
    category = "ohlcv"
    source_note = "Free. Daily EOD OHLCV for every listed symbol (incl. names later delisted)."

    URL = ("https://nsearchives.nseindia.com/content/cm/"
           "BhavCopy_NSE_CM_0_0_0_{d}_F_0000.csv.zip")

    def fetch(self) -> pd.DataFrame:
        s = _nse_session()
        for d in _recent_trading_days():
            raw = _download_bhavcopy(s, self.URL.format(d=d.strftime("%Y%m%d")))
            if raw is None:
                continue
            raw = raw[raw["SctySrs"].astype(str).str.strip() == "EQ"]
            return pd.DataFrame({
                "symbol": raw["TckrSymb"].astype(str).str.strip(),
                "timestamp": pd.to_datetime(raw["TradDt"]),
                "open": pd.to_numeric(raw["OpnPric"], errors="coerce"),
                "high": pd.to_numeric(raw["HghPric"], errors="coerce"),
                "low": pd.to_numeric(raw["LwPric"], errors="coerce"),
                "close": pd.to_numeric(raw["ClsPric"], errors="coerce"),
                "volume": pd.to_numeric(raw["TtlTradgVol"], errors="coerce").fillna(0),
                "interval": "1d",
            }).dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
        raise AdapterUnavailable("no bhavcopy found in the last 10 weekdays (holidays? IP blocked?)")


# ---------------------------------------------------------------------------
# NSE -- F&O bhavcopy (OI, expiry, lot size)
# ---------------------------------------------------------------------------
class NSEFnoBhavcopyAdapter(Adapter):
    name = "NSE F&O Bhavcopy"
    category = "fno"
    source_note = ("Free. Daily F&O EOD with open interest, expiry and lot size. "
                   "Fetches a historical date so already-expired contracts appear.")

    URL = ("https://nsearchives.nseindia.com/content/fo/"
           "BhavCopy_NSE_FO_0_0_0_{d}_F_0000.csv.zip")

    def __init__(self, days_back: int = 120) -> None:
        # Today's file only contains contracts that are live today, so it can
        # never demonstrate expired-contract history. Pull an older date instead:
        # its contracts have since expired, which is exactly what a backtest needs.
        self.days_back = days_back

    def fetch(self) -> pd.DataFrame:
        s = _nse_session()
        for d in _recent_trading_days(days_back=self.days_back):
            raw = _download_bhavcopy(s, self.URL.format(d=d.strftime("%Y%m%d")))
            if raw is None:
                continue
            return pd.DataFrame({
                "symbol": raw["TckrSymb"].astype(str).str.strip(),
                "expiry": pd.to_datetime(raw["XpryDt"], errors="coerce"),
                "timestamp": pd.to_datetime(raw["TradDt"], errors="coerce"),
                "open": pd.to_numeric(raw["OpnPric"], errors="coerce"),
                "high": pd.to_numeric(raw["HghPric"], errors="coerce"),
                "low": pd.to_numeric(raw["LwPric"], errors="coerce"),
                "close": pd.to_numeric(raw["ClsPric"], errors="coerce"),
                "open_interest": pd.to_numeric(raw["OpnIntrst"], errors="coerce").fillna(0),
                "lot_size": pd.to_numeric(raw["NewBrdLotQty"], errors="coerce"),
                "volume": pd.to_numeric(raw["TtlTradgVol"], errors="coerce").fillna(0),
                "strike": pd.to_numeric(raw["StrkPric"], errors="coerce"),
                "option_type": raw["OptnTp"].astype(str).str.strip(),
                "instrument_type": raw["FinInstrmTp"].astype(str).str.strip(),
            }).dropna(subset=["open", "high", "low", "close", "expiry"]).reset_index(drop=True)
        raise AdapterUnavailable("no F&O bhavcopy found in the last 10 weekdays")


# ---------------------------------------------------------------------------
# niftyindices -- index membership (CURRENT SNAPSHOT ONLY)
# ---------------------------------------------------------------------------
class NiftyIndicesConstituentsAdapter(Adapter):
    name = "niftyindices constituents CSV"
    category = "index_membership"
    source_note = ("Free, but CURRENT constituents only -- no start/end dates. "
                   "Expected to fail the point-in-time check; PIT needs the PDF archives.")

    URL = "https://niftyindices.com/IndexConstituent/ind_nifty50list.csv"

    def fetch(self) -> pd.DataFrame:
        try:
            r = requests.get(self.URL, headers=NSE_HEADERS, timeout=45)
        except requests.RequestException as e:
            raise AdapterUnavailable(f"network error: {e}") from e
        if r.status_code != 200:
            raise AdapterUnavailable(f"HTTP {r.status_code}")
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = [c.strip() for c in df.columns]
        return pd.DataFrame({
            "index_name": "NIFTY 50",
            "symbol": df["Symbol"].astype(str).str.strip(),
            # The source carries no membership dates -- we must not invent them.
            "start_date": pd.NaT,
            "end_date": pd.NaT,
        })


# ---------------------------------------------------------------------------
# CMIE Prowess -- fundamentals w/ filing dates (needs a batch file)
# ---------------------------------------------------------------------------
class ProwessReportAdapter(Adapter):
    name = "CMIE Prowess (Report API)"
    category = "fundamentals"
    source_note = "Paid/institutional. Needs PROWESS_API_KEY + a batch file exported from Prowess web UI."

    URL = "https://prowess.cmie.com/api/getreport"

    def __init__(self, batchfile: str | None = None, company: str = "196667") -> None:
        self.batchfile = batchfile
        self.company = company

    def fetch(self) -> pd.DataFrame:
        key = os.getenv("PROWESS_API_KEY")
        if not key:
            raise AdapterUnavailable("PROWESS_API_KEY not set in environment")
        if not self.batchfile or not os.path.exists(self.batchfile):
            raise AdapterUnavailable(
                "no batch file. Export one from Prowess web UI (Report Viewer -> API icon), "
                "then pass batchfile=<path>"
            )
        with open(self.batchfile, "rb") as fh:
            r = requests.post(
                self.URL,
                data={"apikey": key, "company": self.company, "format": "json"},
                files={"batchfile": fh},
                timeout=90,
            )
        if r.status_code != 200:
            raise AdapterUnavailable(f"HTTP {r.status_code}")
        payload = r.json()
        if payload.get("meta", {}).get("errno") not in (0, "0"):
            raise AdapterUnavailable(f"Prowess error: {payload.get('meta', {}).get('errmsg', payload)}")
        return self._normalise(payload)

    @staticmethod
    def _normalise(payload: dict) -> pd.DataFrame:
        """
        Prowess reports come back pivoted: head[0] holds fiscal period columns
        ("Mar 2017" ...), each data row is a metric. Unpivot to long form
        (symbol, period_end, metric, value).

        NOTE: pre-defined *ratio* reports carry no announcement/filing date -- only
        the fiscal period end. filing_date is therefore left NaT rather than faked,
        so the fundamentals validator can correctly report the look-ahead risk.
        """
        meta = payload["meta"]
        periods = payload["head"][0][1:]  # first cell is the row-label column
        rows = []
        for row in payload["data"]:
            metric = str(row[0]).strip()
            if not metric or metric == "-" or all(str(v).strip() == "" for v in row[1:]):
                continue  # section header / spacer row
            for period, value in zip(periods, row[1:]):
                if str(value).strip() == "":
                    continue
                rows.append({
                    "symbol": meta.get("coname"),
                    "period_end": pd.to_datetime(period, format="%b %Y", errors="coerce")
                    + pd.offsets.MonthEnd(0),
                    "filing_date": pd.NaT,  # not provided by this report
                    "metric": metric,
                    "value": pd.to_numeric(value, errors="coerce"),
                })
        return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# CMIE Prowess -- board meeting dates => the real filing_date (Task: req #4)
# ---------------------------------------------------------------------------
class ProwessBoardMeetingAdapter(ProwessReportAdapter):
    """
    Prowess 'Board Meetings Dates & Purpose' -> point-in-time filing dates.

    This is what makes bias-free fundamentals possible: results become public when
    the board approves them, so the *board meeting date* is the date the market
    learned the numbers.

    Two dates are returned by the report and picking the wrong one silently
    reintroduces look-ahead bias:
      * "Announcement date"  = when the company said a meeting WILL be held
                               (precedes the results existing) -- NOT the filing date
      * "Board meeting date" = when results were approved/published -- THIS one

    period_end is INFERRED as the quarter that closed immediately before the board
    meeting, which is the standard convention. For an exact period_end, join with
    the 'Interim Quarterly Performance' report on filing_date.
    """

    name = "CMIE Prowess (Board Meeting Dates)"
    category = "fundamentals"
    source_note = "Institutional. Board meeting date = true filing date; enables the look-ahead check."

    @staticmethod
    def _normalise(payload: dict) -> pd.DataFrame:
        import re

        meta = payload["meta"]
        rows = []
        for ann, bm, purpose in ((r[0], r[1], str(r[2])) for r in payload["data"]):
            # Long rows append the full board-meeting circular; keep the summary.
            short = re.split(r"\s+(?:A meeting|Inter alia|inter alia)", purpose.strip())[0].strip()
            if "result" not in short.lower():
                continue  # dividend-only / buyback meetings declare no results
            rows.append({
                "symbol": meta.get("coname"),
                "filing_date": pd.to_datetime(bm.strip(), format="%d %b %Y", errors="coerce"),
                "announcement_date": pd.to_datetime(ann.strip(), format="%d %b %Y", errors="coerce"),
                "purpose": short,
            })
        df = pd.DataFrame(rows)
        if df.empty:
            return df
        # Results approved at a board meeting pertain to the quarter just closed.
        df["period_end"] = df["filing_date"] - pd.offsets.QuarterEnd(startingMonth=3)
        return df[["symbol", "period_end", "filing_date", "announcement_date", "purpose"]] \
            .sort_values("period_end").reset_index(drop=True)


# ---------------------------------------------------------------------------
# Dhan -- intraday OHLCV (needs token)
# ---------------------------------------------------------------------------
class DhanIntradayAdapter(Adapter):
    name = "Dhan API (intraday)"
    category = "ohlcv"
    source_note = "Free with account. 1-min OHLCV, active instruments only (no delisted names)."

    def fetch(self) -> pd.DataFrame:
        if not os.getenv("DHAN_ACCESS_TOKEN"):
            raise AdapterUnavailable("DHAN_ACCESS_TOKEN not set in environment")
        raise AdapterUnavailable(
            "token present but security_id mapping not wired here -- reuse "
            "tidetrader.brokers.dhan.DhanBroker.get_intraday_data() and normalise to the ohlcv schema"
        )


_DOWNLOADS = os.path.join(os.path.expanduser("~"), "Downloads")

ADAPTERS: list[Adapter] = [
    NSEEquityListAdapter(),
    NSEBhavcopyOHLCVAdapter(),
    NSEFnoBhavcopyAdapter(),
    NiftyIndicesConstituentsAdapter(),
    ProwessBoardMeetingAdapter(
        batchfile=os.path.join(_DOWNLOADS, "Board_Meeting_Dates_Purpose.json"),
        company="Infosys Ltd.",
    ),
    DhanIntradayAdapter(),
]
