"""Rule versions and why each change was made. Shown on the dashboard's Improvements timeline."""

RULE_VERSION = "w2.1"

CHANGELOG = [
    {"version": "w1.0", "date": "2026-12-15", "title": "First model: ensembles + NWS + observations",
     "why": "122 ensemble members (ECMWF/GFS/ICON), deterministic models and the NWS point forecast blended into a "
            "probability for every bucket; observed extreme so far is a hard floor (high) or ceiling (low)."},
    {"version": "w1.1", "date": "2026-12-15", "title": "Exact 6-hour extremes from METAR remarks",
     "why": "LAX: hourly readings said 73°F and the model gave 45% to 74°+, while the market was 99% on 72–73. "
            "The 1snTTT remark group (10228 = 22.8°C = 73°F) pins the true peak that hourly readings miss."},
    {"version": "w1.2", "date": "2026-12-15", "title": "Bias-correct each source separately",
     "why": "Phoenix: ensembles 63°F, deterministic 65.5°F, NWS 67°F. One shared bias couldn't fix a source-specific "
            "error, so each source now gets its own correction learned from the last week at that station."},
    {"version": "w1.3", "date": "2026-12-15", "title": "Score bias only on fully covered days",
     "why": "Ensemble history only reaches 3–4 days back; partially covered days were scored on night hours and "
            "inflated the ensemble bias to +6°F. Real value: about +1–2°F (forecasts run cold)."},
    {"version": "w1.4", "date": "2026-12-15", "title": "Don't trade observation-driven days or huge disagreements",
     "why": "Atlanta/NYC: the day's high was set just after midnight. Traders with 5-minute data knew the answer "
            "(98¢) while our hourly feed left doubt. Also: a >30-point gap vs a liquid market usually means the "
            "model is missing information, not that the market is wrong."},
    {"version": "w2.0", "date": "2026-12-15", "title": "Official settlement values, dead-bracket sweeper, review gate",
     "why": "Biases are now learned against Kalshi's official settled temperatures when available (the exact thing "
            "we're predicting), falling back to NWS observations. New paper strategy buys brackets that observations "
            "already make certain, when quotes are stale. Live trading stays locked until 30 settled paper trades "
            "average ≥1% return. Every decision and its reason is stored for the dashboard and backtests."},
    {"version": "w2.1", "date": "2026-12-15", "title": "Skip city-days where model and market see different weather",
     "why": "LAX low: the model spread probability from 45°F to 56°F (ensemble split by the marine layer) while the "
            "market was confident in 50–53°F, and the per-bucket check still let a 54°+ bet through. Now if the whole "
            "distribution differs from the market's by more than 45% (total variation), the city-day is skipped."},
]
