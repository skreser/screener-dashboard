"""
Dollar-filtered put-selling screener (checklist v2), one ETF per config entry.

Used for GDX and GLD, but any symbol + dollar rule can be configured:

  1. Dollar check (skip if the dollar has been strong recently)
       rule new_high: skip if the dollar made a new <lookback>-day closing high
                      in the last <window> bars            (GDX: 50 / 10)
       rule roc:      skip if the dollar rose more than <limit> over the
                      last <days> trading days            (GLD: 20 / +1%)
  2. Strike: price * (1 - RV20 * sqrt(hold_days/252))   (1 standard deviation)
  3. Expiry: listed expiry nearest ~28 calendar days, one put, cash-secured
  4. Breach plan: decide roll / close / hold before entry

Changes vs. the stand-alone script
  * Expiry and strike come from the LISTED option chain when available
    (fixes holiday / Good-Friday expiries and $0.50 strike steps); the old
    "Friday nearest 28 days" rule is the fallback.
  * Dates use New York time, not the server clock (GitHub runs on UTC).

Caveat: the rules were backtested on UUP, not DXY. The 50-day-high rule
carries over directly. UUP also earns the USD rate carry, so it drifts up a
little faster than DXY (~0.2-0.4% per 20 days) - the +1% threshold is
therefore slightly stricter on DXY.
"""
import math
from datetime import date, timedelta

import numpy as np

from .base import col, is_provisional, line_chart, metric, table, today_ny


# ------------------------------------------------------------------ rules
def dollar_check(u, rule, name):
    """-> (skip, reason, extra metrics, series for the chart)."""
    if rule["type"] == "new_high":
        lb, win = rule.get("lookback", 50), rule.get("window", 10)
        prior_high = u.shift(1).rolling(lb).max()      # highest close of the PRIOR lb days
        recent = (u >= prior_high).iloc[-win:]         # last `win` bars incl. today
        skip = bool(recent.any())
        if skip:
            ago = int(len(recent) - 1 - np.flatnonzero(recent.values)[-1])   # 0 = today
            when = "today" if ago == 0 else f"{ago} bar(s) ago"
            reason = f"{name} new {lb}-day high {when}"
        else:
            reason = f"no {name} {lb}-day high in last {win} bars"
        extra = [metric(f"{name} prior {lb}d high", prior_high.iloc[-1], "num2")]
        return skip, reason, extra, {f"prior {lb}d high": prior_high}

    if rule["type"] == "roc":
        days, limit = rule.get("days", 20), rule.get("limit", 0.01)
        roc = u.iloc[-1] / u.iloc[-days - 1] - 1
        skip = bool(roc > limit)
        reason = f"{name} {days}-day change {roc:+.1%} (limit {limit:+.1%})"
        extra = [metric(f"{name} {days}d change", roc, "pct1")]
        return skip, reason, extra, {}

    raise ValueError(f"unknown dollar rule {rule['type']!r}")


def fallback_expiry(d: date, target_days: int) -> date:
    """Friday closest to d + target_days. If that Friday is a fixed-date US
    holiday, options expire on the Thursday before (Good Friday not covered)."""
    target = d + timedelta(days=target_days)
    fri = target + timedelta(days=(4 - target.weekday() + 3) % 7 - 3)
    if (fri.month, fri.day) in {(1, 1), (6, 19), (7, 4), (12, 25)}:
        fri -= timedelta(days=1)
    return fri


def listed_put(data, symbol, strike_target, target_days):
    """Listed expiry nearest target_days and the highest listed strike at or
    below strike_target. Returns a dict or raises if the chain is unusable."""
    today = today_ny()
    exps = data.expiries(symbol)
    if not exps:
        raise RuntimeError("no listed expiries")
    expiry = min(exps, key=lambda e: abs((date.fromisoformat(e) - today).days - target_days))
    puts = data.puts(symbol, expiry)
    below = puts[puts.strike <= strike_target]
    if below.empty:
        raise RuntimeError(f"no listed strike at or below {strike_target:.2f}")
    row = below.loc[below.strike.idxmax()]
    mid = (row.bid + row.ask) / 2 if row.bid > 0 else np.nan   # no bid -> no usable mid
    return {"expiry": expiry, "dte": (date.fromisoformat(expiry) - today).days,
            "strike": float(row.strike), "bid": row.bid, "ask": row.ask,
            "iv": row.impliedVolatility if row.bid > 0 else np.nan, "mid": mid}


# ------------------------------------------------------------------ run
def run(params, data, prev=None):
    symbol = params["symbol"]
    dollar_sym = params.get("dollar", "DX-Y.NYB")
    name = params.get("dollar_name", "DXY")
    hold = params.get("hold_days", 20)
    target_days = params.get("target_dte", 28)

    px = data.history(symbol)
    usd = data.history(dollar_sym)["adj_close"]

    # 1. dollar check
    skip, reason, extra, usd_lines = dollar_check(usd, params["rule"], name)

    # 2. strike: 1 standard deviation below, from 20-day realised vol
    price = float(px["close"].iloc[-1])            # raw price: options trade on it
    rv20 = float(np.log(px["adj_close"]).diff().iloc[-20:].std() * math.sqrt(252))
    otm = rv20 * math.sqrt(hold / 252)
    strike = price * (1 - otm)

    # 3. expiry + listed strike from the chain (fallback: computed Friday)
    notes = []
    listed = None
    if params.get("option_chain", True):
        try:
            listed = listed_put(data, symbol, strike, target_days)
        except Exception as e:
            notes.append(f"Option chain unavailable ({e}); expiry and strike are estimates.")
    if listed:
        expiry_txt = f"{listed['expiry']} ({listed['dte']} DTE)"
        k = listed["strike"]
    else:
        expiry_txt = f"~{fallback_expiry(today_ny(), target_days)} (estimate)"
        k = math.floor(strike)

    # data freshness
    last = px.index[-1]
    stale = (today_ny() - last.date()).days
    provisional = is_provisional(last)
    if stale > 4:
        notes.append(f"{symbol} data is {stale} days old.")
    if provisional:
        notes.append("Provisional: intraday price, the US session has not closed yet.")
    notes.append("4. Breach plan: decide roll / close / hold BEFORE entry.")
    if dollar_sym != "UUP":
        notes.append("Rules were backtested on UUP; on DXY the +1% ROC limit is slightly stricter.")

    if skip:
        level, text = "no", f"NO TRADE - {reason}"
    elif stale > 4:
        level, text = "caution", "TRADE CANDIDATE - but data is stale"
    else:
        level, text = "ok", "TRADE CANDIDATE"

    metrics = [
        metric("Dollar check", ("SKIP - " if skip else "OK - ") + reason, "text"),
        metric(f"{name}", float(usd.iloc[-1]), "num2", f"as of {usd.index[-1].date()}"),
        *extra,
        metric("Price", price, "num2"),
        metric("RV20", rv20, "pct0", "20-day realised vol, annualised"),
        metric("1σ strike", strike, "num2", f"{otm:.1%} below price"),
        metric("Listed strike" if listed else "Strike (rounded down)", k, "num2"),
        metric("Expiry", expiry_txt, "text"),
        metric("Collateral", 100 * k, "num0", "USD per contract, cash-secured"),
    ]
    tables = []
    if listed and not np.isnan(listed["mid"]):
        y = listed["mid"] / k
        metrics.append(metric("Premium (mid)", listed["mid"], "num2",
                              f"{y:.2%} yield, {y * 365 / max(listed['dte'], 1):.1%} p.a."))
        tables.append(table("Selected put", [
            col("expiry", "Expiry", "text"), col("dte", "DTE", "int"),
            col("strike", "Strike", "num2"), col("bid", "Bid", "num2"),
            col("ask", "Ask", "num2"), col("iv", "IV", "pct1")], [listed], open_=True))

    charts = [
        line_chart(f"{symbol} (raw close, 6 months)", {symbol: px["close"]}, last_n=126,
                   refs=[{"label": f"strike {k:g}", "value": k}]),
        line_chart(f"{name} (6 months)", {name: usd, **usd_lines}, last_n=126,
                   dashed=tuple(usd_lines)),
    ]

    return {
        "data_as_of": last.date(),
        "provisional": provisional,
        "verdict": {"level": level, "text": text},
        "metrics": metrics,
        "charts": charts,
        "tables": tables,
        "notes": notes,
    }
