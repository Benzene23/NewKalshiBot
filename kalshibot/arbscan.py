"""Exchange-wide bracket-gap scan, using public market data only.

For every open mutually exclusive event:
  * buy-all-NO: at most one bracket can resolve YES, so N NO contracts pay at least $N-1.
    Guaranteed profit if the total cost (asks + taker fees) is under N-1.
  * buy-all-YES: pays exactly $1, but only if the brackets are also exhaustive (exactly one
    resolves YES). Kalshi's flag only promises "at most one", so this is checked only for the
    temperature series, whose ranges cover every value.
An earlier scanner ran about 95,000 bracket snapshots on Dec 11 and found none beating fees.
This keeps measuring the best margin seen, so the dashboard shows how close the market gets.
"""
import time
from datetime import datetime, timezone

from .kalshi import dollars, qty
from .stations import SERIES
from .strategy import taker_fee


def bracket_margins(markets: list[dict]):
    """(yes_margin, no_margin): payout minus all-in cost per set; positive = arbitrage."""
    active = [m for m in markets if m.get("status") in ("active", "open")]
    if len(active) < 2 or len(active) != len(markets):
        return None, None
    yes, no = [dollars(m, "yes_ask") for m in active], [dollars(m, "no_ask") for m in active]
    yes_m = no_m = None
    if all(a and 0 < a < 1 and qty(m, "yes_ask_size") >= 1 for a, m in zip(yes, active)):
        yes_m = 1.0 - sum(a + taker_fee(a, 1) for a in yes)
    if all(a and 0 < a < 1 and qty(m, "yes_bid_size") >= 1 for a, m in zip(no, active)):
        no_m = (len(active) - 1) - sum(a + taker_fee(a, 1) for a in no)
    return yes_m, no_m


def scan_all(kalshi, db, max_seconds: float = 90.0) -> dict:
    t0 = time.time()
    cursor, n_events, n_brackets = None, 0, 0
    best_yes, best_no, opps = (-9.0, None), (-9.0, None), []
    while time.time() - t0 < max_seconds:
        p = {"status": "open", "with_nested_markets": "true", "limit": 200}
        if cursor:
            p["cursor"] = cursor
        d = kalshi._req("GET", "/events", params=p)
        for ev in d.get("events", []):
            ms = ev.get("markets") or []
            if not ev.get("mutually_exclusive") or len(ms) < 2:
                continue
            n_events += 1
            n_brackets += len(ms)
            ym, nm = bracket_margins(ms)
            et = ev["event_ticker"]
            if ev.get("series_ticker") not in SERIES:
                ym = None  # not known to be exhaustive: all-YES isn't a guaranteed payout
            if ym is not None and ym > best_yes[0]:
                best_yes = (ym, et)
            if nm is not None and nm > best_no[0]:
                best_no = (nm, et)
            if nm is not None and nm > 0:
                opps.append({"event": et, "kind": "buy-all-no", "margin": round(nm, 4), "n": len(ms)})
            if ym is not None and ym > 0:
                opps.append({"event": et, "kind": "buy-all-yes",
                             "margin": round(ym, 4), "n": len(ms)})
        cursor = d.get("cursor")
        if not cursor or not d.get("events"):
            break
    out = {"ts": datetime.now(timezone.utc).isoformat(), "duration_s": round(time.time() - t0, 1),
           "n_events": n_events, "n_brackets": n_brackets,
           "best_yes_margin": round(best_yes[0], 4) if best_yes[1] else None, "best_yes_event": best_yes[1],
           "best_no_margin": round(best_no[0], 4) if best_no[1] else None, "best_no_event": best_no[1],
           "n_opportunities": len(opps), "opportunities": opps[:50]}
    db.insert("arb_scans", out)
    print(f"Bracket scan: {n_events} exclusive events / {n_brackets} brackets in {out['duration_s']}s; "
          f"best all-YES margin (temperature events) {out['best_yes_margin']}, best all-NO margin {out['best_no_margin']}; "
          f"{len(opps)} beat fees")
    return out
