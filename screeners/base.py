"""
Shared building blocks for all screeners.

Every screener module exposes ONE function:

    run(params: dict, data: DataProvider, prev: dict | None) -> dict

and returns a dict in the common result format below. The dashboard only
knows these building blocks, so a new screener never needs front-end work.

    {
      "data_as_of":  "2026-11-27",           # date of the last price bar
      "provisional": true,                   # last bar is intraday, not a close
      "verdict":  {"level": "ok|caution|no|info", "text": "..."},
      "metrics":  [{"label", "value", "fmt", "hint"}],       # key figures
      "charts":   [{"title", "x": [dates], "series": [...]}],
      "tables":   [{"title", "columns": [{"key","label","fmt"}], "rows": [{...}],
                    "note", "open"}],
      "notes":    ["free text", ...],
      "cache":    {...}   # optional, private to the screener (passed back as prev)
    }

The runner (run_all.py) adds id, title, group, generated_at and error.
"""
import math
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

NY = ZoneInfo("America/New_York")


def now_ny() -> datetime:
    return datetime.now(NY)


def today_ny() -> date:
    """Use New York's date, not the server's: GitHub runners run on UTC."""
    return now_ny().date()


def is_provisional(last_bar: pd.Timestamp) -> bool:
    """True if the last bar is today's and the US session hasn't closed yet."""
    now = now_ny()
    return last_bar.date() == now.date() and now.weekday() < 5 and now.hour < 16


# ============================================================ data access ====
class YahooData:
    """Thin, cached wrapper around yfinance.

    One instance is shared by all screeners in a run, so a symbol used twice
    (e.g. DXY for both GDX and GLD) is downloaded only once. Every call is
    retried, because Yahoo occasionally throttles cloud IP addresses.
    """

    def __init__(self, retries: int = 3, pause: float = 5.0):
        import yfinance as yf          # imported here so tests can run without it
        self._yf = yf
        self.retries, self.pause = retries, pause
        self._hist, self._tickers, self._chains = {}, {}, {}

    def _retry(self, fn, what):
        last = None
        for attempt in range(self.retries):
            try:
                return fn()
            except Exception as e:      # network errors, empty frames, JSON errors
                last = e
                time.sleep(self.pause * (attempt + 1))
        raise RuntimeError(f"{what} failed after {self.retries} tries: {last}")

    def _ticker(self, symbol):
        if symbol not in self._tickers:
            self._tickers[symbol] = self._yf.Ticker(symbol)
        return self._tickers[symbol]

    def history(self, symbol: str) -> pd.DataFrame:
        """Full daily history. Columns: close (raw), adj_close (dividend/split
        adjusted). During US market hours the last row is today's partial bar."""
        if symbol not in self._hist:
            def get():
                h = self._ticker(symbol).history(period="max", auto_adjust=False)
                if h.empty:
                    raise RuntimeError(f"Yahoo returned no data for {symbol}")
                return h
            h = self._retry(get, f"history({symbol})")
            self._hist[symbol] = clean_history(h)
        return self._hist[symbol]

    def expiries(self, symbol: str) -> list[str]:
        return list(self._retry(lambda: self._ticker(symbol).options,
                                f"options({symbol})"))

    def puts(self, symbol: str, expiry: str) -> pd.DataFrame:
        key = (symbol, expiry)
        if key not in self._chains:
            self._chains[key] = self._retry(
                lambda: self._ticker(symbol).option_chain(expiry).puts,
                f"option_chain({symbol}, {expiry})")
        return self._chains[key]


def clean_history(h: pd.DataFrame) -> pd.DataFrame:
    """yfinance frame -> close / adj_close with a plain (tz-naive) date index."""
    df = pd.DataFrame({
        "close": h["Close"],
        # Indices like DXY have no dividends; fall back to Close
        "adj_close": h["Adj Close"] if "Adj Close" in h else h["Close"],
    })
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)    # keep the exchange's local date
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")]   # Yahoo sometimes doubles today's bar
    return df.dropna().sort_index()


# ======================================================== result helpers ====
def metric(label, value, fmt="num2", hint=None):
    """fmt: num0/num1/num2, pct0/pct1/pct2 (value is a fraction), int, text, date."""
    return {"label": label, "value": value, "fmt": fmt, "hint": hint}


def col(key, label, fmt="num1"):
    return {"key": key, "label": label, "fmt": fmt}


def table(title, columns, rows, note=None, open_=False):
    return {"title": title, "columns": columns, "rows": rows, "note": note, "open": open_}


def line_chart(title, s: dict[str, pd.Series], last_n=None, dashed=(), refs=None):
    """s = {series name: pd.Series indexed by date}. All series are aligned on
    the union of their dates. refs = [{"label", "value"}] for horizontal lines."""
    df = pd.DataFrame(s)
    if last_n:
        df = df.iloc[-last_n:]
    return {
        "title": title,
        "x": [d.strftime("%Y-%m-%d") for d in df.index],
        "series": [{"name": n, "values": df[n].round(4).tolist(), "dashed": n in dashed}
                   for n in df.columns],
        "refs": refs or [],
    }


def to_jsonable(obj):
    """Recursively convert numpy / pandas types; NaN and inf become null."""
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(obj, (pd.Timestamp, datetime, date)):
        return obj.isoformat()
    return obj
