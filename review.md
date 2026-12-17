# Daily review 2026-12-17

- Rule version w2.1. Review gate: 3/30 settled paper forecast trades, average return -100.0% (needs ≥1%) → live trading locked.
- Paper forecast: 3 settled, P&L $-3.97 on $3.97 (-100.0%).
- Calibration on 192 settled buckets: Brier model 0.1282 vs market 0.0935 (market sharper).
- Backtest: current rules 18 trades at -45.7% avg return; best variant with ≥20 trades: edge0.12 w0.20 lead3-36h dis1.0 div1.00 at -33.9% (24 trades).
- Large learned bias: KDEN low ens -3.9°F (corrected).
- Large learned bias: KLAX low det +3.0°F (corrected).
- Large learned bias: KPHX low det +4.1°F (corrected).
- Large learned bias: KSAN low ens -2.6°F (corrected).
- Bracket-gap scans (24h): 22 scans, 1,270,728 bracket snapshots, best all-NO margin -0.01, 0 opportunities beat fees.

## Advice (not applied automatically)

- The market forecasts better than the model overall. Consider raising MARKET_WEIGHT (e.g. 0.35 → 0.5) or MIN_EDGE until the model catches up.
- Backtest favours min_edge 0.06 → 0.12, market_weight 0.35 → 0.2, max_disagreement 0.3 → 1.0, max_event_divergence 0.45 → 1.0 (+12 points avg return). Small samples overfit, so wait until it holds for a week before changing.
