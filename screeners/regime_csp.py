"""
200-day SMA regime analysis + cash-secured-put (CSP) verdict, for any symbol.

Port of regime_csp.py v4 to the dashboard result format. The statistics are
unchanged; the sections now return tables instead of printing them.

  A. point estimates + 95 % episode-bootstrap CI per regime
  B. parameter sensitivity (81-combo sweep; cached, recomputed every N days)
  C. sub-periods start-2012 vs. 2013-today
  D. next-day returns per regime + "cash when below a falling SMA" filter
  E. CSP proxy per regime, today's regime and the verdict
  F. today's real ~10-delta puts from the option chain (optional, never fatal)

params (config.yaml):
  symbol            e.g. SPY
  start             optional first date, e.g. 1999-11-01
  model             optional overrides of H, K, BAND, SLOPE_LB
  sweep_every_days  recompute section B only this often (default 7)
  option_chain      true/false (default true)
"""
import itertools
import math
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd

from .base import (col, is_provisional, line_chart, metric, table, today_ny)

DEFAULT = dict(H=20, K=1.5, BAND=0.01, SLOPE_LB=20)
SMA_LEN, VOL_LB = 200, 20
CELLS = ["BELOW_FALL", "BELOW_RISE", "ABOVE_FALL", "ABOVE_RISE", "ABOVE_LATE"]
NAMES = {"BELOW_FALL": "below a FALLING SMA200 (downtrend)",
         "BELOW_RISE": "below a RISING SMA200 (dip in an uptrend)",
         "ABOVE_FALL": "above a FALLING SMA200 (unclear)",
         "ABOVE_RISE": "EARLY UPTREND (above rising SMA200, <= 100 days)",
         "ABOVE_LATE": "MATURE UPTREND (above rising SMA200, > 100 days)"}
T_CSP, Z10 = 26, 1.2816       # ~37 calendar days; N(-1.2816) = 0.10
DTE_MIN, DTE_MAX = 30, 45
RATE = 0.04                   # risk-free rate for the Black-Scholes delta (small effect)
SPLIT = "2013-01-01"          # start of the "recent" sub-period


# ============================================================ core engine ====
def regime_with_band(px, sma, band):
    """Regime flips only if close crosses sma*(1+band) up or sma*(1-band) down."""
    out = np.full(len(px), None, dtype=object)
    state = None
    for i, (p, s) in enumerate(zip(px.values, sma.values)):
        if np.isnan(s):
            continue
        if state is None:
            state = "above" if p > s else "below"
        elif state == "below" and p > s * (1 + band):
            state = "above"
        elif state == "above" and p < s * (1 - band):
            state = "below"
        out[i] = state
    return pd.Series(out, index=px.index)


def build(px, H, K, BAND, SLOPE_LB):
    """One row per day: regime cell, episode id, big-move flags, next-day return."""
    sma = px.rolling(SMA_LEN).mean()
    exp_move = np.log(px).diff().rolling(VOL_LB).std() * np.sqrt(H)

    regime = regime_with_band(px, sma, BAND)
    episode = (regime != regime.shift()).cumsum()
    streak = regime.groupby(episode).cumcount() + 1
    rising = sma > sma.shift(SLOPE_LB)

    fut = pd.concat([px.shift(-k) for k in range(1, H + 1)], axis=1)
    min_sig = np.log(fut.min(axis=1) / px) / exp_move
    max_sig = np.log(fut.max(axis=1) / px) / exp_move

    cell = np.select(
        [(regime == "below") & ~rising,
         (regime == "below") & rising,
         (regime == "above") & ~rising,
         (regime == "above") & rising & (streak <= 100),
         (regime == "above") & rising & (streak > 100)],
        CELLS, default="NA")

    d = pd.DataFrame({
        "cell": cell, "episode": episode, "streak": streak,
        # NaN (not 0) where the H-day future window is incomplete
        "dn": (min_sig < -K).astype(float).where(min_sig.notna()),
        "up": (max_sig > K).astype(float).where(max_sig.notna()),
        "next_ret": px.shift(-1) / px - 1,      # signal at close t -> return t..t+1
    }, index=px.index)
    valid = sma.shift(SLOPE_LB).notna() & exp_move.notna() & (d["cell"] != "NA")
    return d[valid]


def cell_stats(d):
    g = d.dropna(subset=["dn", "up"])
    out = g.groupby("cell").agg(days=("dn", "size"), episodes=("episode", "nunique"),
                                p_dn=("dn", "mean"), p_up=("up", "mean"))
    out.loc["BASELINE"] = [len(g), g["episode"].nunique(), g["dn"].mean(), g["up"].mean()]
    out["skew"] = out["p_dn"] - out["p_up"]
    out[["p_dn", "p_up", "skew"]] *= 100
    return out.reindex(CELLS + ["BASELINE"])


def bootstrap_cell(g, rng, n_boot=5000):
    """Resample whole episodes (the independent unit) with replacement."""
    agg = g.groupby("episode").agg(n=("dn", "size"), dn=("dn", "sum"), up=("up", "sum"))
    n, dn, up = agg["n"].values, agg["dn"].values, agg["up"].values
    idx = rng.integers(0, len(agg), size=(n_boot, len(agg)))
    N = n[idx].sum(1)
    p_dn, p_up = dn[idx].sum(1) / N, up[idx].sum(1) / N
    q = lambda x: np.percentile(100 * x, [2.5, 97.5])
    return q(p_dn), q(p_up), q(p_dn - p_up)


def ci_text(lo_hi):
    return f"[{lo_hi[0]:.1f}, {lo_hi[1]:.1f}]"


# ================================================================ sections ====
def section_a(d0, rng):
    base = cell_stats(d0)
    g0 = d0.dropna(subset=["dn", "up"])
    rows = []
    for c in CELLS + ["BASELINE"]:
        s = base.loc[c]
        row = {"cell": c, "episodes": s["episodes"], "p_dn": s["p_dn"],
               "p_up": s["p_up"], "skew": s["skew"]}
        if c != "BASELINE" and not np.isnan(s["days"]):
            ci_dn, ci_up, ci_sk = bootstrap_cell(g0[g0.cell == c], rng)
            row.update(ci_dn=ci_text(ci_dn), ci_up=ci_text(ci_up), ci_skew=ci_text(ci_sk))
        rows.append(row)
    return table(
        "A. Big-move probabilities per regime (%, 95% episode-bootstrap CI)",
        [col("cell", "Regime", "text"), col("episodes", "Episodes", "int"),
         col("p_dn", "P(dn)"), col("ci_dn", "CI", "text"),
         col("p_up", "P(up)"), col("ci_up", "CI", "text"),
         col("skew", "Skew", "signed1"), col("ci_skew", "CI", "text")],
        rows,
        note=f"P(dn)/P(up): price moves more than K x expected move down/up within H days. "
             f"Skew = P(dn) - P(up).")


def section_b(px):
    """The expensive part (~90 builds). Returns plain data so it can be cached."""
    grid = dict(H=[10, 20, 40], K=[1.0, 1.5, 2.0], BAND=[0.0, 0.01, 0.02],
                SLOPE_LB=[10, 20, 50])
    rows = []
    for name, values in grid.items():
        for v in values:
            s = cell_stats(build(px, **{**DEFAULT, name: v}))
            rows.append({"param": f"{name}={v}", **s["skew"].round(1).to_dict()})

    spread = []
    for H, K, BAND, LB in itertools.product(*grid.values()):
        s = cell_stats(build(px, H=H, K=K, BAND=BAND, SLOPE_LB=LB))
        spread.append(s.loc["BELOW_FALL", "skew"] - s.loc["BASELINE", "skew"])
    spread = np.array(spread)
    note = (f"Full grid ({len(spread)} combos): BELOW_FALL skew exceeds baseline in "
            f"{int((spread > 0).sum())}/{len(spread)}; excess median "
            f"{np.nanmedian(spread):+.1f}, min {np.nanmin(spread):+.1f}, "
            f"max {np.nanmax(spread):+.1f}")
    return {"rows": rows, "note": note,
            "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def sweep_table(sweep):
    cols = [col("param", "Parameter", "text")] + [
        col(c, c, "signed1") for c in CELLS + ["BASELINE"]]
    return table("B. Sensitivity: skew (pct-points), one parameter varied at a time",
                 cols, sweep["rows"],
                 note=f"{sweep['note']}. Computed {sweep['computed_at'][:10]}.")


def section_c(d0):
    out = []
    for label, sl in [("start-2012", slice(None, "2012-12-31")),
                      ("2013-today", slice(SPLIT, None))]:
        s = cell_stats(d0.loc[sl])
        rows = [{"cell": c, **s.loc[c, ["episodes", "p_dn", "p_up", "skew"]].to_dict()}
                for c in s.index]
        out.append(table(f"C. Sub-period {label} (%)",
                         [col("cell", "Regime", "text"), col("episodes", "Episodes", "int"),
                          col("p_dn", "P(dn)"), col("p_up", "P(up)"),
                          col("skew", "Skew", "signed1")], rows))
    return out


def perf(rets):
    eq = (1 + rets).cumprod()
    return {"cagr": eq.iloc[-1] ** (252 / len(rets)) - 1,
            "vol": rets.std() * np.sqrt(252),
            "mdd": (eq / eq.cummax() - 1).min()}


def section_d(d0):
    r = d0.dropna(subset=["next_ret"])
    tab = r.groupby("cell")["next_ret"].agg(
        time_pct=lambda x: len(x) / len(r),
        ann_ret=lambda x: x.mean() * 252,
        ann_vol=lambda x: x.std() * np.sqrt(252)).reindex(CELLS)
    tab["ret_vol"] = tab["ann_ret"] / tab["ann_vol"]
    t1 = table("D. Next-day return by regime (annualised, no costs)",
               [col("cell", "Regime", "text"), col("time_pct", "Time", "pct1"),
                col("ann_ret", "Ann. return", "pct1"), col("ann_vol", "Ann. vol", "pct1"),
                col("ret_vol", "Ret/vol", "num2")],
               [{"cell": c, **tab.loc[c].to_dict()} for c in CELLS])

    in_mkt = (r.cell != "BELOW_FALL").mean()
    filt = r["next_ret"].where(r["cell"] != "BELOW_FALL", 0.0)
    t2 = table("D. Filter: cash when below a falling SMA200",
               [col("strategy", "Strategy", "text"), col("cagr", "CAGR", "pct1"),
                col("vol", "Vol", "pct1"), col("mdd", "Max DD", "pct1"),
                col("in_market", "In market", "pct0")],
               [{"strategy": "Buy & hold", **perf(r["next_ret"]), "in_market": 1.0},
                {"strategy": "Out when BELOW_FALL", **perf(filt), "in_market": in_mkt}],
               note="Cash earns 0%.")
    return [t1, t2]


def csp_frame(px, d0):
    """Per day: did a proxy 10-delta put (realised vol) end ITM / get touched?"""
    sig_d = np.log(px).diff().rolling(VOL_LB).std()
    strike = px * np.exp(-Z10 * sig_d * np.sqrt(T_CSP))
    px_T = px.shift(-T_CSP)
    path_min = pd.concat([px.shift(-k) for k in range(1, T_CSP + 1)], axis=1).min(axis=1)
    csp = pd.DataFrame({
        "cell": d0["cell"], "episode": d0["episode"],
        "itm": (px_T < strike).astype(float),
        "touch": (path_min < strike).astype(float),
        "loss": ((strike - px_T) / strike).clip(lower=0),
    }).loc[px_T.dropna().index.intersection(d0.index)]   # only completed trades
    return csp, sig_d, strike


def csp_table(c):
    t = c.groupby("cell").agg(episodes=("episode", "nunique"),
                              p_itm=("itm", "mean"), p_touch=("touch", "mean"))
    t["avg_loss_if_itm"] = c[c.itm == 1].groupby("cell")["loss"].mean()
    t.loc["BASELINE"] = [c.episode.nunique(), c.itm.mean(), c.touch.mean(),
                         c.loc[c.itm == 1, "loss"].mean()]
    return t.reindex(CELLS + ["BASELINE"])        # fractions, not percent


def risk_ratio(t, c):
    """Worst of (assignment rate, touch rate) relative to baseline.
    NaN if the regime has no completed trades in this sample."""
    r = [t.loc[c, k] / t.loc["BASELINE", k] for k in ("p_itm", "p_touch")]
    return np.nan if any(np.isnan(r)) else max(r)


def verdict_from(R_full, R_recent):
    if np.isnan(R_full) or np.isnan(R_recent):
        return "caution", "CAUTION - no history for this regime in one sample"
    if R_full <= 1.10 and R_recent <= 1.10:
        return "ok", "YES - CSP recommended (normal size)"
    if R_full > 1.25 and R_recent > 1.25:
        return "no", "NO - stand aside or use a defined-risk put spread"
    return "caution", "CAUTION - only reduced size or as a put spread"


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def section_f(data, symbol, spot):
    """Today's real ~10-delta put per expiry in the DTE window. Yahoo gives IV
    but no greeks, so delta is computed with Black-Scholes (no dividends)."""
    today = today_ny()
    exps = [e for e in data.expiries(symbol)
            if DTE_MIN <= (date.fromisoformat(e) - today).days <= DTE_MAX]
    rows, skipped = [], []
    for e in exps:
        dte = (date.fromisoformat(e) - today).days
        T = dte / 365
        p = data.puts(symbol, e)
        # Yahoo's IV is junk when there is no live bid (e.g. outside market hours)
        p = p[(p.bid > 0) & p.impliedVolatility.between(0.05, 2.0)].copy()
        if p.empty:
            skipped.append(e)
            continue
        iv = p.impliedVolatility
        d1 = (np.log(spot / p.strike) + (RATE + iv**2 / 2) * T) / (iv * np.sqrt(T))
        p["delta"] = d1.map(norm_cdf) - 1
        row = p.iloc[(p.delta + 0.10).abs().argmin()]
        mid = (row.bid + row.ask) / 2
        rows.append({"expiry": e, "dte": dte, "strike": row.strike,
                     "otm": row.strike / spot - 1, "delta": row.delta,
                     "iv": row.impliedVolatility, "bid": row.bid, "ask": row.ask,
                     "yield": mid / row.strike, "yield_pa": mid / row.strike * 365 / dte})
    note = "Delta from Black-Scholes on Yahoo's IV. Yield = mid / strike."
    if not exps:
        note = "No expiry in the DTE window. " + note
    if skipped:
        note += f" No usable quotes for {', '.join(skipped)} (market closed?)."
    return table(f"F. Today's ~10-delta puts ({DTE_MIN}-{DTE_MAX} DTE, Yahoo chain)",
                 [col("expiry", "Expiry", "text"), col("dte", "DTE", "int"),
                  col("strike", "Strike", "num1"), col("otm", "OTM", "pct1"),
                  col("delta", "Delta", "num3"), col("iv", "IV", "pct1"),
                  col("bid", "Bid", "num2"), col("ask", "Ask", "num2"),
                  col("yield", "Yield", "pct2"), col("yield_pa", "p.a.", "pct1")],
                 rows, note=note, open_=True)


def sweep_cache_ok(prev, key, max_age_days):
    """Reuse the previous run's section B if it is recent and used the same inputs."""
    try:
        sw = prev["cache"]["sweep"]
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(sw["computed_at"])).days
        return sw if sw["key"] == key and age < max_age_days else None
    except (TypeError, KeyError, ValueError):
        return None


# ==================================================================== run ====
def run(params, data, prev=None):
    symbol = params["symbol"]
    model = {**DEFAULT, **params.get("model", {})}
    rng = np.random.default_rng(42)                 # reproducible bootstrap

    px = data.history(symbol)["adj_close"]
    if params.get("start"):
        px = px.loc[params["start"]:]
    px = px.dropna()
    d0 = build(px, **model)
    provisional = is_provisional(px.index[-1])

    # ---- E: today's regime + verdict (the headline) ----
    csp, sig_d, strike = csp_frame(px, d0)
    full, recent = csp_table(csp), csp_table(csp.loc[SPLIT:])
    last = d0.index[-1]
    cell_now = d0.loc[last, "cell"]
    sma = px.rolling(SMA_LEN).mean()
    R_full, R_recent = risk_ratio(full, cell_now), risk_ratio(recent, cell_now)
    level, text = verdict_from(R_full, R_recent)

    notes = []
    eps_recent = recent.loc[cell_now, "episodes"]
    if np.isnan(eps_recent) or eps_recent < 10:
        notes.append("Thin data: fewer than 10 episodes of this regime since 2013.")
    if provisional:
        notes.append("Provisional: intraday price, the US session has not closed yet.")
    notes.append("CSP proxy uses trailing REALISED vol; real deltas use implied vol "
                 "(usually higher), so absolute breach rates are conservative. "
                 "Compare regimes with each other and with the baseline.")

    spot = px.iloc[-1]
    metrics = [
        metric("Regime", NAMES[cell_now], "text"),
        metric("Streak", int(d0.loc[last, "streak"]), "int", "days in current regime"),
        metric("Price", spot, "num2"),
        metric("SMA200", sma.iloc[-1], "num2", f"{spot / sma.iloc[-1] - 1:+.1%} from price"),
        metric("Realised vol", sig_d.iloc[-1] * np.sqrt(252), "pct0", "20-day, annualised"),
        metric("Proxy 10Δ strike", strike.iloc[-1], "num0",
               f"{strike.iloc[-1] / spot - 1:+.1%}, ~37 DTE"),
        metric("Assigned (full / 2013+)",
               f"{full.loc[cell_now, 'p_itm']:.1%} / {recent.loc[cell_now, 'p_itm']:.1%}",
               "text", f"baseline {full.loc['BASELINE', 'p_itm']:.1%} / "
                       f"{recent.loc['BASELINE', 'p_itm']:.1%}"),
        metric("Touched (full / 2013+)",
               f"{full.loc[cell_now, 'p_touch']:.1%} / {recent.loc[cell_now, 'p_touch']:.1%}",
               "text", f"baseline {full.loc['BASELINE', 'p_touch']:.1%} / "
                       f"{recent.loc['BASELINE', 'p_touch']:.1%}"),
        metric("Risk ratio (full / 2013+)", f"{R_full:.2f} / {R_recent:.2f}", "text",
               "≤ 1.10 both: YES · > 1.25 both: NO"),
    ]

    # ---- tables ----
    tables = []
    if params.get("option_chain", True):
        try:
            tables.append(section_f(data, symbol, spot))
        except Exception as e:                  # option data is a bonus, never fatal
            notes.append(f"Option chain check failed: {e}")

    e_rows = []
    for c in CELLS + ["BASELINE"]:
        e_rows.append({"cell": c,
                       **{f"{k}_f": full.loc[c, k] for k in full.columns},
                       **{f"{k}_r": recent.loc[c, k] for k in recent.columns}})
    tables.append(table(
        f"E. CSP proxy: 10-delta put, {T_CSP} trading days (~37 DTE)",
        [col("cell", "Regime", "text"),
         col("episodes_f", "Ep. full", "int"), col("p_itm_f", "ITM full", "pct1"),
         col("p_touch_f", "Touch full", "pct1"), col("avg_loss_if_itm_f", "Loss|ITM full", "pct1"),
         col("episodes_r", "Ep. 2013+", "int"), col("p_itm_r", "ITM 2013+", "pct1"),
         col("p_touch_r", "Touch 2013+", "pct1"), col("avg_loss_if_itm_r", "Loss|ITM 2013+", "pct1")],
        e_rows, open_=True))
    tables.append(section_a(d0, rng))

    # Section B is slow and barely moves day to day -> cache it in the JSON
    key = f"{params.get('start')}|{sorted(model.items())}"
    sweep = sweep_cache_ok(prev, key, params.get("sweep_every_days", 7))
    if sweep is None:
        sweep = {**section_b(px), "key": key}
    tables.append(sweep_table(sweep))
    tables += section_c(d0)
    tables += section_d(d0)

    chart = line_chart(f"{symbol} vs. SMA200 (adjusted, last 2 years)",
                       {symbol: px, "SMA200": sma}, last_n=504, dashed=("SMA200",))

    return {
        "data_as_of": last.date(),
        "provisional": provisional,
        "verdict": {"level": level, "text": f"CSP 30-45 DTE, ~10Δ: {text}"},
        "metrics": metrics,
        "charts": [chart],
        "tables": tables,
        "notes": notes,
        "cache": {"sweep": sweep},
        "period": f"{d0.index[0].date()} .. {last.date()}",
    }
