"""Replay rule variants over every stored snapshot that has since settled.

Each variant takes at most one trade per event: the first snapshot where its rules fire,
staking one contract on the best-edge side. Comparing variants on the same history shows
which thresholds would have worked, before anything changes live.
"""
import itertools
import json
from collections import defaultdict
from datetime import datetime, timezone

FEE = 0.07


def load_candidates(db):
    """{event: [(snapshot_id, lead_h, obs_driven, volume, model_p_yes, yes_ask, no_ask, won_yes, divergence)]}."""
    rows = db.q("""SELECT s.id, s.event, s.lead_h, s.obs_driven, s.event_volume, s.model_p, s.yes_ask, s.no_ask,
                          s.divergence,
                          t.result FROM snapshots s JOIN settlements t ON s.ticker = t.ticker
                   WHERE t.result IN ('yes','no') ORDER BY s.id""")
    out = defaultdict(list)
    for r in rows:
        out[r["event"]].append((r["id"], r["lead_h"], r["obs_driven"], r["event_volume"] or 0, r["model_p"],
                                r["yes_ask"], r["no_ask"], r["result"] == "yes", r["divergence"]))
    return out


def simulate(cands, v: dict) -> dict:
    trades = []
    for ev, rows in cands.items():
        best = None
        for sid, lead, obs_driven, vol, p_yes, ya, na, won_yes, div in rows:
            if best and sid > best[0]:
                break  # the first snapshot run where anything fired wins
            if lead is None or not (v["min_lead"] <= lead <= v["max_lead"]) or obs_driven or vol < v["min_volume"]:
                continue
            if div is not None and div > v["max_event_divergence"]:
                continue
            for side, p, ask, won in (("yes", p_yes, ya, won_yes), ("no", 1 - p_yes, na, not won_yes)):
                if ask is None or not (v["min_price"] <= ask <= v["max_price"]) or abs(p - ask) > v["max_disagreement"]:
                    continue
                edge = (1 - v["market_weight"]) * p + v["market_weight"] * ask - ask - FEE * ask * (1 - ask)
                if edge >= v["min_edge"] and (best is None or (sid == best[0] and edge > best[1])):
                    best = (sid, edge, ask, won)
        if best:
            _, edge, ask, won = best
            cost = ask + FEE * ask * (1 - ask)
            trades.append((cost, (1.0 if won else 0.0) - cost))
    n = len(trades)
    staked = sum(c for c, _ in trades)
    pnl = sum(p for _, p in trades)
    return {"n_trades": n, "wins": sum(1 for _, p in trades if p > 0), "staked": round(staked, 2),
            "pnl": round(pnl, 2), "roi": round(pnl / staked, 4) if staked else 0.0,
            "avg_return": round(sum(p / c for c, p in trades) / n, 4) if n else 0.0}


def variants(cfg):
    current = {"min_edge": cfg.min_edge, "market_weight": cfg.market_weight, "min_lead": cfg.min_hours_left,
               "max_lead": cfg.max_lead_hours, "max_disagreement": cfg.max_disagreement,
               "min_price": cfg.min_price, "max_price": cfg.max_price, "min_volume": cfg.min_volume,
               "max_event_divergence": cfg.max_event_divergence}
    yield "current", current, True
    for edge, w, (lo, hi), dis, div in itertools.product([0.03, 0.05, 0.08, 0.12], [0.2, 0.35, 0.5],
                                                         [(3, 36), (18, 40), (6, 24), (3, 12)], [0.3, 1.0], [0.45, 1.0]):
        v = dict(current, min_edge=edge, market_weight=w, min_lead=lo, max_lead=hi, max_disagreement=dis,
                 max_event_divergence=div)
        if v != current:
            yield f"edge{edge:.2f} w{w:.2f} lead{lo}-{hi}h dis{dis:.1f} div{div:.2f}", v, False


def run_backtests(db, cfg) -> list[dict]:
    cands = load_candidates(db)
    ts = datetime.now(timezone.utc).isoformat()
    results = []
    for name, v, is_cur in variants(cfg):
        r = simulate(cands, v)
        results.append({"ts": ts, "variant": name, "params": json.dumps(v), "is_current": int(is_cur), **r})
    db.insert_many("backtests", results)
    cur = results[0]
    print(f"Backtest over {len(cands)} settled events: current rules {cur['n_trades']} trades, "
          f"avg return {cur['avg_return']:+.1%}, P&L ${cur['pnl']:+.2f} per-contract")
    return results
