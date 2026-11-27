"""
Synthetic stand-in for YahooData: same methods, no network.
Used by `run_all.py --fake` and the tests to check the pipeline and the page.
The numbers are random and mean nothing.
"""
import zlib

import numpy as np
import pandas as pd

from screeners.base import today_ny

START = {"SPY": "1993-01-29", "QQQ": "1999-03-10", "GDX": "2006-05-22",
         "GLD": "2004-11-18", "DX-Y.NYB": "1990-01-02", "UUP": "2007-03-01"}
LEVEL = {"SPY": 600, "QQQ": 520, "GDX": 75, "GLD": 380, "DX-Y.NYB": 99, "UUP": 27}
VOL = {"SPY": 0.18, "QQQ": 0.24, "GDX": 0.38, "GLD": 0.16, "DX-Y.NYB": 0.08, "UUP": 0.08}


class FakeData:
    def __init__(self, seed=1):
        self.seed = seed

    def history(self, symbol):
        rng = np.random.default_rng(zlib.crc32(symbol.encode()) + self.seed)  # stable per symbol
        idx = pd.bdate_range(START.get(symbol, "2000-01-03"), today_ny())
        n = len(idx)
        # regime-switching drift so that every SMA200 cell gets observations
        regime = np.repeat(rng.choice([-1, 1], size=n // 150 + 1, p=[0.35, 0.65]), 150)[:n]
        mu = np.where(regime > 0, 0.12, -0.15) / 252
        vol = VOL.get(symbol, 0.2) * np.where(regime > 0, 1.0, 1.6) / np.sqrt(252)
        r = mu + vol * rng.standard_normal(n)
        px = np.exp(np.cumsum(r))
        px = px / px[-1] * LEVEL.get(symbol, 100)
        adj = pd.Series(px, idx)
        return pd.DataFrame({"close": adj * 1.0, "adj_close": adj})

    def expiries(self, symbol):
        t = pd.Timestamp(today_ny())
        fridays = pd.date_range(t + pd.Timedelta(days=7), periods=10, freq="W-FRI")
        return [d.strftime("%Y-%m-%d") for d in fridays]

    def puts(self, symbol, expiry):
        spot = self.history(symbol)["close"].iloc[-1]
        step = 1.0 if spot < 200 else 5.0
        strikes = np.arange(round(spot * 0.6 / step) * step, spot * 1.05, step)
        iv = 0.22 + 0.4 * np.clip((spot - strikes) / spot, 0, None)   # put skew
        dte = (pd.Timestamp(expiry) - pd.Timestamp(today_ny())).days
        mid = np.maximum(spot - strikes, 0) + spot * iv * np.sqrt(dte / 365) * 0.4 \
            * np.exp(-((strikes / spot - 1) / (iv * np.sqrt(dte / 365))) ** 2)
        return pd.DataFrame({"strike": strikes, "bid": (mid * 0.97).round(2),
                             "ask": (mid * 1.03 + 0.01).round(2), "impliedVolatility": iv})
