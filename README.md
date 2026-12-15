# Kalshi Weather Bot 🌡️

A small, careful bot that trades Kalshi's **daily high and low temperature markets** in 24 US cities
(47 series), using only free weather data. It spends **at most $50 a month**, paced across the month,
in $2-sized bets. A **dashboard** shows every trade and the reasoning behind it, every skipped
candidate and why, how well-calibrated the model is, and what's been improved and why.

> ⚠️ **No bot is guaranteed to make money.** Prediction markets are close to zero-sum after fees.
> This one has a plausible edge, but it hasn't been proven yet. It starts in **paper mode** (no real
> orders). Run it that way for a few weeks, and only switch to live once `report` shows the model
> beating the market.

## Where the edge comes from

Each market asks something like *"Will Central Park's high on Dec 15 be 64–65°F?"* and settles on
the NWS climate report for one airport station. The bot builds its own probability for every bucket
and buys only when the price is clearly wrong after fees.

| Ingredient | Free source | Why it helps |
|---|---|---|
| 122 ensemble members (ECMWF 51, GFS 31, ICON 40) | Open-Meteo | A full distribution, not just one number |
| Deterministic models (ECMWF, GFS, ICON, GEM, best match) | Open-Meteo | Sharper centre for the forecast |
| NWS hourly point forecast | api.weather.gov | Forecasters' local knowledge |
| Per-station, per-source bias from the last 6 days, measured against **Kalshi's official settled values** (NWS observations as fallback) | Kalshi public API, api.weather.gov | Models are systematically off at specific airports (coast, desert, urban heat). Ensembles here run 1–2°F cold. No waiting period: it learns from the past week on day one |
| **Exact 6-hour max/min groups parsed from METAR remarks** | api.weather.gov | Hourly readings miss the true peak; the `1snTTT`/`2snTTT` remark groups don't |
| Climate-day handling | built in | NWS days run midnight to midnight **standard** time, even during DST. Many people get this wrong |

The model is analytic (no Monte Carlo):
`high = max(observed so far, round(remaining-hours extreme))`. The remaining-hours extreme is a
mixture of normals: one per ensemble member, recentred on the bias-corrected blend and widened with
lead time, because raw ensembles are overconfident.

### Built-in humility

- Our probability is **shrunk 35% toward the market price** before computing edge.
- Edge must beat **6¢ per contract after Kalshi's taker fee**.
- Contracts priced under 6¢ or over 94¢ are skipped (longshot bias and model tails).
- If the model and the market disagree by more than **30 points**, the model is probably missing
  something, so the trade is skipped.
- Once today's observed extreme already decides the market, traders watching live 5-minute data know
  more than we do, so the bot doesn't trade it. It also stops trading 3 hours before the day ends.
- At most one position per city-day (the buckets are correlated), sized with ⅕-Kelly.
- Every event's bucket probabilities must sum to 1 (±3%), otherwise strike parsing is wrong and the
  event is skipped.
- If the model's whole distribution differs from the market's by more than **45%** (total variation),
  the model is probably seeing different weather (e.g. a split ensemble on a marine-layer night), so
  the city-day is skipped.

### Second strategy: dead-bracket sweeper (stale quotes)

A day's official high can't be below any reading already taken that day. Once observations make a
bracket impossible (with a 1°F safety margin), it should trade near 0¢. When a quote lags behind new
data and the decided side still costs ≤97¢ with ≥1.5¢ edge after fees, the bot buys it. This is also
paper-tracked separately.

### Exchange-wide bracket-gap scanner

Every run scans every open mutually exclusive event on Kalshi (about 10,400 events and 54,000
brackets, in roughly 15 seconds, public data only). It looks for buy-all-NO sets costing less than
their guaranteed payout, and buy-all-YES sets on the exhaustive temperature events, after taker fees.
Like an earlier scanner (about 95,000 snapshots on Dec 11), it has so far found **none that beat
fees**: the best all-NO margin is −1¢. The dashboard charts the best margin over time.

## Paper first, then a review gate

Everything starts in paper mode. Even with `LIVE=true`, real orders stay **locked** until **30
settled paper forecast trades average ≥ 1% return**. Override only with `GATE_OVERRIDE=true`.

Every night the bot:

1. **Backtests** about 190 rule variants (edge threshold, market weight, lead-time window,
   disagreement limits) by replaying every stored snapshot that has since settled.
2. Writes an **advice-only review** covering gate progress, calibration (model vs market Brier score,
   overall and per series), the backtest leaderboard, large station biases and bracket-scan results.
   It **recommends; it never changes settings**. You decide.

## Dashboard and monitoring

`python -m kalshibot dashboard --serve` → http://localhost:8000 (also rebuilt after every run, at
`data/site/index.html`).

| Tab | What it shows |
|---|---|
| Overview | P&L, win rate, monthly spend vs cap, gate progress, Brier scores, cumulative P&L, latest review |
| Trades & why | Every trade with a plain-English reason. Click one for a chart of model vs market across every bucket of that city-day, with the traded bucket outlined |
| Market board | What the model thinks right now for every open city-day, and why each is or isn't tradable |
| All decisions | Every candidate considered: traded, or skipped with the exact reason |
| Learning | Reliability diagram, per-series calibration, learned station biases, backtest leaderboard |
| Improvements | Rule-version timeline with the live-data evidence behind each change, past reviews, current settings |
| Monitoring | Health badge (goes red if no run in 3h), run history and warnings, bracket-scanner history |

Everything is stored in SQLite (`data/bot.db`): runs, market snapshots, forecasts, decisions,
trades, official settlement values, biases, scans, backtests and reviews.

## Money limits

| Limit | Default |
|---|---|
| Monthly cap on buys (hard; values over 50 are clamped unless `ALLOW_BUDGET_OVER_50=true`) | $50 |
| Pacing: never ahead of `50 × day/days_in_month + $5` | ~$1.60/day |
| Per day / per city-day / per trade | $4 / $2 / $2 |

In live mode the monthly spend is the **larger** of the local journal and Kalshi's own fills, so a
lost journal can't reset the cap. **The strongest guarantee is simply to deposit no more than $50 a
month into Kalshi.**

## Quick start

```bash
pip install -r requirements.txt
python -m kalshibot scan                      # forecasts vs. prices for every open market (no account needed)
python -m kalshibot scan --series KXHIGHNY    # just NYC
python -m kalshibot run                       # paper-trade (default) + bracket scan + dashboard
python -m kalshibot report                    # P&L, win rate, Brier scores, gate status
python -m kalshibot review                    # backtest variants + advice-only review
python -m kalshibot dashboard --serve         # open the dashboard at http://localhost:8000
```

Sample `scan` output:

```
== KXHIGHLAX-26DEC15  Los Angeles (LAX) daily high  center 73.6  {'ens': 71.8, 'det': 73.6, 'nws': 74.0, 'bias_ens': 1.0, ...}
   71° or below   model  15.8%   market bid  0.0 ask  0.01
   72° to 73°     model  33.4%   market bid 0.29 ask   0.3
   74° to 75°     model  31.5%   market bid 0.63 ask  0.64
```

## Run it free, forever, on GitHub Actions

`.github/workflows/bot.yml` runs every 2 hours, plus a nightly review. The database and dashboard live
on a separate **`bot-data`** branch, replaced each run so the repo doesn't grow. That's about 500
Actions minutes a month: free for public repos and inside the 2,000 free minutes for private ones.

1. Paper mode needs nothing else: enable Actions and it starts paper trading.
2. **Dashboard online:** Settings → Pages → Deploy from branch → `bot-data` / root. (GitHub Pages
   on private repos needs a paid plan; otherwise download the `bot-data` branch and open
   `index.html`.)
3. Let the review gate do its job (30 settled paper trades at ≥1% average return).
4. To go live, create an API key at kalshi.com → Account → API Keys. Then in the repo's
   Settings → Secrets and variables → Actions:
   - Secrets: `KALSHI_KEY_ID`, `KALSHI_PRIVATE_KEY` (the whole PEM text)
   - Variables: `LIVE=true` (and optionally `KALSHI_ENV=demo` to rehearse on fake money first)
5. Optional free phone alerts: set `NTFY_TOPIC` (install the ntfy app) or `DISCORD_WEBHOOK`.

**Rehearse on the demo exchange first** (`KALSHI_ENV=demo`, with keys from demo.kalshi.co). It
confirms order placement works end to end before real money is involved.

## Layout

```
kalshibot/
  stations.py   series → NWS climate station (24 stations, 47 series)
  weather.py    Open-Meteo + NWS clients, climate-day windows, METAR 6-hour groups
  model.py      probability distribution for the official high/low; per-source bias correction
  strategy.py   fees, edge, shrinkage, fractional-Kelly sizing
  bot.py        scan / trade / settle / report, budget enforcement, reasons for every decision, review gate
  arbscan.py    exchange-wide bracket-gap scanner
  backtest.py   replay rule variants over stored snapshots
  review.py     calibration + advice-only daily review
  dashboard.py  self-contained HTML dashboard
  changelog.py  rule versions and why each change was made
  db.py         SQLite schema
  kalshi.py     Kalshi API v2 client (RSA-PSS signed requests)
tests/          unit tests: strike semantics, DST windows, fees, sizing caps, pacing, gate, backtest, signatures
```

## Tuning ideas once you have data

- Read the nightly review's advice. Change one thing at a time and add a `changelog.py` entry saying why.
- `report` prints the model's Brier score next to the market's. If the market wins, raise
  `MARKET_WEIGHT` or `MIN_EDGE`. If the model wins comfortably, lower them a little.
- The model's spread (`sigma` in `model.py`) is the main lever. Early scans show the model is
  **wider** than the market, so it mostly sells the market's favourite bucket. Paper results tell you
  whether the market is overconfident or the model is too cautious.
- Restrict `SERIES` to the cities where paper P&L is best.

## Not affiliated with Kalshi. Use at your own risk; you're responsible for complying with Kalshi's terms and your local laws.
