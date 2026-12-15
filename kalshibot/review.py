"""Daily advice-only review. It recommends; it never changes settings by itself."""
import json
from collections import defaultdict
from datetime import datetime, timezone

from .bot import gate_status
from .changelog import RULE_VERSION


def calibration(db, min_lead=3.0):
    """Last pre-decision snapshot per settled ticker: model vs market-mid probability and outcome."""
    rows = db.q("""SELECT s.series, s.model_p, s.yes_bid, s.yes_ask, t.result FROM snapshots s
                   JOIN (SELECT ticker, MAX(id) mid FROM snapshots WHERE lead_h >= ? AND obs_driven = 0
                         GROUP BY ticker) l ON s.id = l.mid
                   JOIN settlements t ON t.ticker = s.ticker WHERE t.result IN ('yes','no')""", (min_lead,))
    pts = []
    for r in rows:
        if r["yes_ask"] is None:
            continue
        mid = ((r["yes_bid"] or 0) + r["yes_ask"]) / 2
        pts.append({"series": r["series"], "model": r["model_p"], "market": mid, "y": 1 if r["result"] == "yes" else 0})
    return pts


def summarize_calibration(pts):
    def brier(key, xs):
        return sum((p[key] - p["y"]) ** 2 for p in xs) / len(xs) if xs else None
    bins = []
    for i in range(10):
        lo, hi = i / 10, (i + 1) / 10
        for key in ("model", "market"):
            xs = [p for p in pts if lo <= p[key] < hi or (i == 9 and p[key] == 1.0)]
            if xs:
                bins.append({"source": key, "bin": i, "pred": sum(p[key] for p in xs) / len(xs),
                             "obs": sum(p["y"] for p in xs) / len(xs), "n": len(xs)})
    by_series = defaultdict(list)
    for p in pts:
        by_series[p["series"]].append(p)
    series = [{"series": s, "n": len(xs), "brier_model": brier("model", xs), "brier_market": brier("market", xs)}
              for s, xs in sorted(by_series.items())]
    return {"n": len(pts), "brier_model": brier("model", pts), "brier_market": brier("market", pts),
            "bins": bins, "series": series}


def daily_review(db, cfg) -> dict:
    now = datetime.now(timezone.utc)
    gate = gate_status(db, cfg)
    cal = summarize_calibration(calibration(db))
    advice, summary = [], []

    summary.append(f"Rule version {RULE_VERSION}. Review gate: {gate['n']}/{gate['need']} settled paper forecast "
                   f"trades, average return {gate['avg_return']:+.1%} (needs ≥{gate['min_avg_return']:.0%}) → "
                   f"{'PASSED' if gate['passed'] else 'live trading locked'}.")
    for strat in ("forecast", "dead-bracket"):
        r = db.q("""SELECT COUNT(*) n, COALESCE(SUM(pnl),0) pnl, COALESCE(SUM(cost),0) cost FROM trades
                    WHERE mode='paper' AND strategy=? AND status='settled'""", (strat,))[0]
        if r["n"]:
            summary.append(f"Paper {strat}: {r['n']} settled, P&L ${r['pnl']:+.2f} on ${r['cost']:.2f} "
                           f"({r['pnl'] / r['cost']:+.1%}).")

    if cal["n"]:
        better = cal["brier_model"] < cal["brier_market"]
        summary.append(f"Calibration on {cal['n']} settled buckets: Brier model {cal['brier_model']:.4f} vs market "
                       f"{cal['brier_market']:.4f} ({'model sharper' if better else 'market sharper'}).")
        if cal["n"] >= 60 and not better:
            advice.append("The market forecasts better than the model overall. Consider raising MARKET_WEIGHT "
                          "(e.g. 0.35 → 0.5) or MIN_EDGE until the model catches up.")
        for s in cal["series"]:
            if s["n"] >= 30 and s["brier_model"] > s["brier_market"] * 1.15:
                advice.append(f"{s['series']}: model clearly worse than market (Brier {s['brier_model']:.3f} vs "
                              f"{s['brier_market']:.3f}, n={s['n']}). Consider excluding it via SERIES.")
        over = [b for b in cal["bins"] if b["source"] == "model" and b["n"] >= 25 and abs(b["pred"] - b["obs"]) > 0.1]
        for b in over:
            word = "overconfident" if b["pred"] > b["obs"] else "underconfident"
            advice.append(f"Model is {word} around {b['pred']:.0%}: those buckets hit {b['obs']:.0%} (n={b['n']}). "
                          f"{'Widen' if word == 'overconfident' else 'Narrow'} sigma in model.py.")
    else:
        summary.append("No settled snapshots yet: calibration starts once tracked markets settle (about a day).")

    bt = db.q("SELECT * FROM backtests WHERE ts = (SELECT MAX(ts) FROM backtests)")
    if bt:
        cur = next((r for r in bt if r["is_current"]), None)
        cands = [r for r in bt if r["n_trades"] >= 20]
        if cur and cands:
            best = max(cands, key=lambda r: r["avg_return"])
            summary.append(f"Backtest: current rules {cur['n_trades']} trades at {cur['avg_return']:+.1%} avg return; "
                           f"best variant with ≥20 trades: {best['variant']} at {best['avg_return']:+.1%} "
                           f"({best['n_trades']} trades).")
            if best["variant"] != "current" and best["avg_return"] - cur["avg_return"] > 0.05:
                p, c = json.loads(best["params"]), json.loads(cur["params"])
                diff = ", ".join(f"{k} {c[k]} → {p[k]}" for k in p if p[k] != c[k])
                advice.append(f"Backtest favours {diff} (+{(best['avg_return'] - cur['avg_return']) * 100:.0f} points "
                              f"avg return). Small samples overfit, so wait until it holds for a week before changing.")

    big = db.q("""SELECT station, kind, source, value FROM biases WHERE ts = (SELECT MAX(ts) FROM biases)
                  AND ABS(value) >= 2.5""")
    for b in big:
        summary.append(f"Large learned bias: {b['station']} {b['kind']} {b['source']} {b['value']:+.1f}°F (corrected).")

    scans = db.q("SELECT COUNT(*) n, MAX(best_no_margin) bn, SUM(n_brackets) nb, SUM(n_opportunities) o "
                 "FROM arb_scans WHERE ts >= date('now','-1 day')")[0]
    if scans["n"]:
        summary.append(f"Bracket-gap scans (24h): {scans['n']} scans, {scans['nb'] or 0:,} bracket snapshots, "
                       f"best all-NO margin {scans['bn'] if scans['bn'] is not None else 'n/a'}, "
                       f"{scans['o'] or 0} opportunities beat fees.")
    if not advice:
        advice.append("No changes recommended. Keep collecting paper results.")
    out = {"ts": now.isoformat(), "gate_passed": int(gate["passed"]), "summary": summary, "advice": advice}
    db.insert("reviews", out)
    (cfg.data_dir / "review.md").write_text(
        f"# Daily review {now:%Y-%m-%d}\n\n" + "\n".join(f"- {s}" for s in summary) +
        "\n\n## Advice (not applied automatically)\n\n" + "\n".join(f"- {a}" for a in advice) + "\n")
    db.prune()
    print("\n".join(summary + ["Advice:"] + [f"  - {a}" for a in advice]))
    return out
