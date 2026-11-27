# Screener Dashboard

Python screeners run on a schedule in GitHub Actions. They write JSON, and a
static page on GitHub Pages renders it. You don't need a server or any
accounts beyond GitHub.

```
config.yaml            which screeners run, with which parameters
run_all.py             runs them -> docs/data/*.json
screeners/
  base.py              common result format, cached yfinance wrapper, helpers
  regime_csp.py        SMA200 regime + CSP verdict (SPY, QQQ, ...)
  dollar_put.py        dollar-filtered put screener (GDX, GLD, ...)
tests/fake_data.py     synthetic prices for offline testing
docs/                  the website (index.html + assets/ + data/)
.github/workflows/     schedule + deploy
```

## One-time setup

1. Create a **public** repository on GitHub, e.g. `screener-dashboard`, and push this folder:
   ```bash
   git init && git add . && git commit -m "initial"
   git branch -M main
   git remote add origin https://github.com/<you>/screener-dashboard.git
   git push -u origin main
   ```
2. Repository **Settings → Pages → Build and deployment → Source: "GitHub Actions"**.
3. **Actions** tab → enable workflows if asked → *screeners* → **Run workflow**.
4. After ~2 minutes the page is at `https://<you>.github.io/screener-dashboard/`.

`docs/data/` is created by the first run. Until then the page shows
"Could not load data".

## Local use

```bash
pip install -r requirements.txt
python run_all.py --stdout              # real data, text report in the terminal
python run_all.py --only gdx_puts       # a single screener
python run_all.py --fake                # synthetic data, no network
python -m http.server -d docs 8000      # then open http://localhost:8000
```

## Adding a screener

1. Create `screeners/my_screener.py` with
   ```python
   from .base import metric, table, col, line_chart, is_provisional

   def run(params, data, prev=None):
       px = data.history(params["symbol"])          # columns close, adj_close
       ...
       return {"data_as_of": px.index[-1].date(),
               "provisional": is_provisional(px.index[-1]),
               "verdict": {"level": "ok", "text": "..."},  # ok | caution | no | info
               "metrics": [metric("Price", px["close"].iloc[-1])],
               "charts": [], "tables": [], "notes": []}
   ```
2. Add an entry to `config.yaml`. The dashboard picks it up automatically.

`prev` is the screener's previous result, including the private `"cache"` key.
`regime_csp` uses it to recompute its slow 81-combo sweep only weekly.

## How it behaves

- **Schedule:** hourly on weekdays during the US session, plus once after
  the close. Edit the `cron` lines in the workflow to change it. GitHub
  often starts runs 5–30 minutes late.
- **Failures:** if Yahoo blocks a run, the card keeps the last good result,
  marked *stale* with the error message. GitHub e-mails you about the
  failed run.
- **History:** each New York day's last result is kept in
  `docs/data/history/YYYY-MM-DD/`. You can use it later for a track record.
- **Inactivity:** GitHub pauses scheduled workflows in repositories that
  have had no activity for 60 days, and sends an e-mail first. Re-enable
  them in the Actions tab.
