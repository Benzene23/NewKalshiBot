# Kalshi Weather Bot 🌡️

A small, careful bot that trades Kalshi's **daily high and low temperature markets** in 24 US cities
(47 series), using only free weather data. It spends **at most $50 a month**, paced across the month,
in $2-sized bets.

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
| Per-station, per-source bias from the last 6 days of observations | api.weather.gov | Models are systematically off at specific airports (coast, desert, urban heat). Ensembles here run 1–2°F cold |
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
- Bonus: it flags **arbitrage** when buying every bucket of an event costs less than the $1 payout.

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
python -m kalshibot run                       # paper-trade (default) and log to data/trades.jsonl
python -m kalshibot report                    # P&L, win rate, and model-vs-market Brier score
```

Sample `scan` output:

```
== KXHIGHLAX-26DEC15  Los Angeles (LAX) daily high  center 73.6  {'ens': 71.8, 'det': 73.6, 'nws': 74.0, 'bias_ens': 1.0, ...}
   71° or below   model  15.8%   market bid  0.0 ask  0.01
   72° to 73°     model  33.4%   market bid 0.29 ask   0.3
   74° to 75°     model  31.5%   market bid 0.63 ask  0.64
```

## Run it free, forever, on GitHub Actions

`.github/workflows/bot.yml` runs `run` + `report` every 2 hours and commits the journal back to the
repo. That's about 360 minutes a month, inside the free tier.

1. Paper mode needs nothing else: enable Actions and it starts logging paper trades.
2. Watch `python -m kalshibot report` (or the Actions log) for 2–4 weeks. You want positive paper
   P&L **and** a model Brier score lower than the market's.
3. To go live, create an API key at kalshi.com → Account → API Keys. Then in the repo's
   Settings → Secrets and variables → Actions:
   - Secrets: `KALSHI_KEY_ID`, `KALSHI_PRIVATE_KEY` (the whole PEM text)
   - Variables: `LIVE=true` (and optionally `KALSHI_ENV=demo` to rehearse on fake money first)
4. Optional free phone alerts: set `NTFY_TOPIC` (install the ntfy app) or `DISCORD_WEBHOOK`.

**Rehearse on the demo exchange first** (`KALSHI_ENV=demo`, with keys from demo.kalshi.co). It
confirms order placement works end to end before real money is involved.

## Layout

```
kalshibot/
  stations.py   series → NWS climate station (24 stations, 47 series)
  weather.py    Open-Meteo + NWS clients, climate-day windows, METAR 6-hour groups
  model.py      probability distribution for the official high/low; per-source bias correction
  strategy.py   fees, edge, shrinkage, fractional-Kelly sizing
  bot.py        scan / trade / settle / report, budget enforcement, arbitrage check
  kalshi.py     Kalshi API v2 client (RSA-PSS signed requests)
tests/          unit tests: strike semantics, DST windows, fees, sizing caps, pacing, signatures
```

## Tuning ideas once you have data

- `report` prints the model's Brier score next to the market's. If the market wins, raise
  `MARKET_WEIGHT` or `MIN_EDGE`. If the model wins comfortably, lower them a little.
- The model's spread (`sigma` in `model.py`) is the main lever. Early scans show the model is
  **wider** than the market, so it mostly sells the market's favourite bucket. Paper results tell you
  whether the market is overconfident or the model is too cautious.
- Restrict `SERIES` to the cities where paper P&L is best.

## Not affiliated with Kalshi. Use at your own risk; you're responsible for complying with Kalshi's terms and your local laws.
