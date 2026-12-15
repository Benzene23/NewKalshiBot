"""Scan Kalshi temperature markets, compare with our forecast, paper/live trade within a hard budget.

Everything the bot sees and decides is written to SQLite (data/bot.db) so the dashboard can show
why each trade was made, and backtests can replay alternative rules on the same snapshots.
"""
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from .changelog import RULE_VERSION
from .db import DB
from .kalshi import KalshiClient, dollars, qty
from .model import build_forecast
from .notify import notify
from .stations import CLI_TO_ICAO, SERIES, STATIONS
from .strategy import dead_bracket_signal, evaluate_market, event_divergence, size_signal, taker_fee
from .weather import WeatherData, climate_window

UTC = timezone.utc
MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}


def event_date(event_ticker: str) -> date | None:
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})$", event_ticker)
    if not m:
        return None
    return date(2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)))


def month_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, 1, tzinfo=UTC)


def day_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=UTC)


def bucket_sort_key(m: dict):
    return (m.get("floor_strike") if m.get("floor_strike") is not None else -999,
            m.get("cap_strike") if m.get("cap_strike") is not None else 999)


def gate_status(db: DB, cfg) -> dict:
    """The review gate: N settled paper forecast trades averaging at least X% return."""
    rows = db.q("""SELECT pnl, cost FROM trades WHERE mode='paper' AND strategy='forecast'
                   AND status='settled' AND cost > 0""")
    n = len(rows)
    avg = sum(r["pnl"] / r["cost"] for r in rows) / n if n else 0.0
    return {"n": n, "need": cfg.gate_min_trades, "avg_return": avg, "min_avg_return": cfg.gate_min_avg_return,
            "passed": n >= cfg.gate_min_trades and avg >= cfg.gate_min_avg_return}


class Bot:
    def __init__(self, cfg, db: DB | None = None):
        self.cfg = cfg
        pem = cfg.private_key_pem
        if not pem and cfg.private_key_path:
            pem = open(cfg.private_key_path).read()
        pem = pem.replace("\\n", "\n")
        self.kalshi = KalshiClient(cfg.base_url, cfg.key_id, pem)
        self.wx = WeatherData(cfg.user_agent, cache_dir=cfg.data_dir)
        self.db = db or DB(cfg.data_dir / "bot.db")
        self.warnings: list[str] = []
        self.mode = "paper"
        if cfg.live:
            if not self.kalshi.authenticated:
                raise SystemExit("LIVE=true needs KALSHI_KEY_ID and KALSHI_PRIVATE_KEY(_PATH).")
            gate = gate_status(self.db, cfg)
            if gate["passed"] or cfg.gate_override:
                self.mode = "live"
            else:
                self.warn(f"LIVE requested but review gate not passed ({gate['n']}/{gate['need']} settled paper "
                          f"trades, avg return {gate['avg_return']:+.1%}); staying in paper mode")

    def warn(self, msg: str):
        print(f"! {msg}")
        self.warnings.append(msg)

    # ------------------------------------------------------------------ budget
    def _live_month_spend(self, now) -> float:
        """Cost of buys this month according to Kalshi itself (survives a lost database)."""
        total = 0.0
        for f in self.kalshi.fills(int(month_start(now).timestamp())):
            if f.get("action") != "buy":
                continue
            side = f.get("side", "yes")
            px = dollars(f, f"{side}_price") or 0.0
            c = qty(f, "count")
            total += c * px + taker_fee(px, max(1, int(round(c))))
        for o in self.kalshi.resting_orders():
            side = o.get("side", "yes")
            total += qty(o, "remaining_count") * (dollars(o, f"{side}_price") or 0.0)
        return round(total, 2)

    def budget(self, now) -> dict:
        spent_month = self.db.spent(self.mode, month_start(now).isoformat())
        if self.mode == "live":
            spent_month = max(spent_month, self._live_month_spend(now))
        days_in_month = (month_start(now + timedelta(days=32 - now.day)) - month_start(now)).days
        paced_allowance = self.cfg.monthly_budget * now.day / days_in_month + self.cfg.pace_slack
        return {
            "month_spent": spent_month,
            "month_left": max(0.0, min(self.cfg.monthly_budget, paced_allowance) - spent_month),
            "day_left": max(0.0, self.cfg.max_per_day - self.db.spent(self.mode, day_start(now).isoformat())),
        }

    # ------------------------------------------------------------------ official values
    def refresh_settlements(self, series: str) -> dict:
        """Store recently settled markets; return {date: official value} for this series."""
        try:
            d = self.kalshi._req("GET", "/markets", params={"series_ticker": series, "status": "settled",
                                                            "limit": 200})
        except Exception as e:
            self.warn(f"{series}: settled markets unavailable: {e}")
            return {}
        rows, official = [], {}
        for m in d.get("markets", []):
            if m.get("result") not in ("yes", "no"):
                continue
            val = m.get("expiration_value")
            try:
                val = float(val) if val not in (None, "") else None
            except ValueError:
                val = None
            rows.append({"ticker": m["ticker"], "event": m["event_ticker"], "series": series,
                         "result": m["result"], "value": val,
                         "settled_ts": m.get("settlement_ts") or m.get("close_time")})
            day = event_date(m["event_ticker"])
            if day and val is not None:
                official[day] = val
        self.db.insert_many("settlements", rows)
        return official

    # ------------------------------------------------------------------ scanning
    def scan(self, now=None, run_id=None, verbose=True):
        now = now or datetime.now(UTC)
        ts = now.isoformat()
        series_list = self.cfg.series or tuple(SERIES)
        signals, arbs, snapshots, n_events = [], [], [], 0
        last = self.db.last_snapshots()
        bias_seen = set()
        self.context = {}  # event -> explanation used in trade reasons

        for series in series_list:
            if series not in SERIES:
                self.warn(f"unknown series {series}, skipping")
                continue
            icao, kind = SERIES[series]
            st = STATIONS[icao]
            try:
                markets = [m for m in self.kalshi.markets(series_ticker=series, status="open")
                           if m.get("market_type", "binary") == "binary"]
            except Exception as e:
                self.warn(f"{series}: markets unavailable: {e}")
                continue
            official = self.refresh_settlements(series)
            by_event = defaultdict(list)
            for m in markets:
                by_event[m["event_ticker"]].append(m)

            for ev, ms in sorted(by_event.items()):
                day = event_date(ev)
                if not day:
                    continue
                ms.sort(key=bucket_sort_key)
                start, end = climate_window(st, day)
                lead_h = (end - now).total_seconds() / 3600
                if lead_h <= 0 or lead_h > self.cfg.max_lead_hours:
                    continue
                code = re.search(r"\((CLI[A-Z]{3})\)", ms[0].get("rules_primary", ""))
                if code and CLI_TO_ICAO.get(code.group(1)) != icao:
                    self.warn(f"{ev}: settles on {code.group(1)}, not {icao}; skipping")
                    continue
                vol = sum(qty(m, "volume_24h") for m in ms)
                try:
                    fc = build_forecast(self.wx, st, kind, day, now, official)
                except Exception as e:
                    self.warn(f"{ev}: forecast failed: {e}")
                    continue
                n_events += 1
                probs = {m["ticker"]: fc.prob(m["strike_type"], m.get("floor_strike"), m.get("cap_strike"))
                         for m in ms}
                total = sum(probs.values())
                obs_driven = fc.obs_driven
                tv = event_divergence(ms, probs)

                # --- why this event is / isn't tradable for the forecast strategy
                if abs(total - 1) > 0.03:
                    status = f"bucket probabilities sum to {total:.3f}: strike parsing suspect"
                    self.warn(f"{ev}: {status}")
                elif vol < self.cfg.min_volume:
                    status = f"thin market (24h volume {vol:.0f} < {self.cfg.min_volume:.0f})"
                elif lead_h < self.cfg.min_hours_left:
                    status = f"under {self.cfg.min_hours_left:.0f}h left in the climate day"
                elif obs_driven:
                    status = "today's observations already decide it; live-data traders know more"
                elif tv is not None and tv > self.cfg.max_event_divergence:
                    status = (f"model and market see different weather (distributions differ by {tv:.0%}); "
                              f"likely a model miss, not trading")
                else:
                    status = "tradable"
                notes = dict(fc.notes, status=status, lead_h=round(lead_h, 1),
                             divergence=round(tv, 3) if tv is not None else None,
                             biases={k: round(v, 2) for k, v in fc.biases.items()})
                self.context[ev] = {"fc": fc, "notes": notes, "lead_h": lead_h, "station": st, "kind": kind,
                                    "buckets": [{"label": m.get("yes_sub_title") or m["ticker"],
                                                 "ticker": m["ticker"], "model_p": round(probs[m["ticker"]], 4),
                                                 "yes_bid": dollars(m, "yes_bid"), "yes_ask": dollars(m, "yes_ask")}
                                                for m in ms]}
                if run_id:
                    self.db.insert("forecasts", {"run_id": run_id, "ts": ts, "event": ev, "station": icao,
                                                 "kind": kind, "center": fc.center, "observed": fc.observed,
                                                 "obs_driven": int(obs_driven), "notes": notes})
                    if fc.biases and (icao, kind) not in bias_seen:
                        bias_seen.add((icao, kind))
                        for src, v in fc.biases.items():
                            self.db.insert("biases", {"ts": ts[:10], "station": icao, "kind": kind, "source": src,
                                                      "truth": "official" if notes.get("bias_official_days") else "obs",
                                                      "value": round(v, 2), "n": notes.get("bias_days", 0)})
                for m in ms:
                    t = m["ticker"]
                    row = {"run_id": run_id, "ts": ts, "event": ev, "ticker": t, "series": series, "station": icao,
                           "kind": kind, "strike_type": m["strike_type"], "floor": m.get("floor_strike"),
                           "cap": m.get("cap_strike"), "label": m.get("yes_sub_title"), "lead_h": round(lead_h, 2),
                           "model_p": round(probs[t], 4), "yes_bid": dollars(m, "yes_bid"),
                           "yes_ask": dollars(m, "yes_ask"), "no_ask": dollars(m, "no_ask"),
                           "yes_ask_size": qty(m, "yes_ask_size"), "no_ask_size": qty(m, "yes_bid_size"),
                           "event_volume": vol, "observed": fc.observed, "obs_driven": int(obs_driven),
                           "center": fc.center, "divergence": round(tv, 3) if tv is not None else None}
                    prev = last.get(t)
                    if (prev is None or abs((prev[0] or 0) - row["model_p"]) >= 0.01
                            or prev[1] != row["yes_ask"] or prev[2] != row["no_ask"]):
                        snapshots.append(row)

                if verbose:
                    self._print_event(ev, st, kind, fc, ms, probs, vol, status)
                if abs(total - 1) > 0.03:
                    continue
                arb = self._check_arb(ev, ms)
                if arb:
                    arbs.append(arb)
                # dead-bracket sweeper runs even on observation-driven days: that's where it lives
                if fc.observed is not None:
                    for m in ms:
                        sig = dead_bracket_signal(m, kind, fc.observed, self.cfg)
                        if sig:
                            signals.append(sig)
                if status != "tradable":
                    continue
                for m in ms:
                    signals.extend(evaluate_market(m, probs[m["ticker"]], self.cfg))
        if run_id:
            self.db.insert_many("snapshots", snapshots)
        signals.sort(key=lambda s: s.edge, reverse=True)
        self.n_events, self.n_snapshots = n_events, len(snapshots)
        return signals, arbs

    def _print_event(self, ev, st, kind, fc, ms, probs, vol, status):
        obs = f"obs so far {fc.observed:.0f}°F  " if fc.observed is not None else ""
        center = "-" if fc.center is None else f"{fc.center:.1f}"
        print(f"\n== {ev}  {st.name} daily {kind}  {obs}center {center}  24h vol {vol:.0f}  [{status}]")
        print(f"   {fc.notes}")
        for m in ms:
            ya, yb = dollars(m, "yes_ask"), dollars(m, "yes_bid")
            print(f"   {m.get('yes_sub_title', m['ticker']):<14} model {probs[m['ticker']]:6.1%}   "
                  f"market bid {yb if yb is not None else '-':>5} ask {ya if ya is not None else '-':>5}")

    @staticmethod
    def _check_arb(ev, ms):
        """Weather buckets are exclusive and exhaustive: buying every YES pays exactly $1."""
        asks = [dollars(m, "yes_ask") for m in ms]
        if len(ms) < 2 or any(a is None or a <= 0 for a in asks):
            return None
        cost = sum(a + taker_fee(a, 1) for a in asks)
        if cost < 0.98:
            return {"event": ev, "kind": "buy-all-yes", "cost": round(cost, 3), "payout": 1.0}
        no_asks = [dollars(m, "no_ask") for m in ms]
        if all(a is not None and a > 0 for a in no_asks):
            cost = sum(a + taker_fee(a, 1) for a in no_asks)
            if cost < len(ms) - 1 - 0.02:
                return {"event": ev, "kind": "buy-all-no", "cost": round(cost, 3), "payout": len(ms) - 1}
        return None

    # ------------------------------------------------------------------ explanations
    def explain(self, sig) -> tuple[str, dict]:
        c = self.context.get(sig.event_ticker, {})
        n = c.get("notes", {})
        st, kind = c.get("station"), c.get("kind", "")
        where = f"{st.name} daily {kind}" if st else sig.event_ticker
        if sig.strategy == "dead-bracket":
            fc = c.get("fc")
            reason = (f"{where}: observations already show {fc.observed:.0f}°F, so '{sig.title}' is decided "
                      f"({sig.side.upper()} certain, with a 1°F safety margin), but {sig.side.upper()} still costs "
                      f"${sig.price:.2f}. Stale quote: {sig.edge * 100:.1f}¢ edge after fees.")
        else:
            srcs = ", ".join(f"{k.upper()} {n[k]:.1f}" for k in ("nws", "det", "ens") if k in n)
            b = n.get("biases", {})
            bias_txt = ", ".join(f"{k} {v:+.1f}" for k, v in b.items()) or "none yet"
            reason = (f"{where}, {c.get('lead_h', 0):.0f}h before the day ends. Forecast centre "
                      f"{c['fc'].center:.1f}°F from {srcs} (station bias corrections: {bias_txt}; spread σ "
                      f"{n.get('sigma', 0):.1f}°F). Model gives {sig.side.upper()} on '{sig.title}' "
                      f"{sig.model_prob:.0%} vs ask ${sig.price:.2f}. Shrunk {self.cfg.market_weight:.0%} toward the "
                      f"market → {sig.prob:.0%}; edge {sig.edge * 100:.1f}¢ per contract after the "
                      f"{0.07 * sig.price * (1 - sig.price) * 100:.1f}¢ fee. Sized at "
                      f"{self.cfg.kelly_fraction:.0%}-Kelly → {sig.count} contract(s).")
        ctx = {"notes": n, "buckets": c.get("buckets", []), "ticker": sig.ticker, "side": sig.side}
        return reason, ctx

    # ------------------------------------------------------------------ trading
    def run(self, now=None, verbose=True):
        t0 = time.time()
        now = now or datetime.now(UTC)
        ts = now.isoformat()
        print(f"Kalshi weather bot {RULE_VERSION} — {self.mode.upper()} mode ({self.cfg.env}) — {now:%Y-%m-%d %H:%M} UTC")
        run_id = self.db.insert("runs", {"ts": ts, "mode": self.mode, "rule_version": RULE_VERSION})
        self.settle()
        if self.mode == "live":
            for o in self.kalshi.resting_orders():  # don't leave stale limit orders around
                if o.get("ticker", "").startswith(tuple(SERIES)):
                    self.kalshi.cancel_order(o["order_id"])
                    self._unfilled(o["order_id"], qty(o, "remaining_count"))
        b = self.budget(now)
        print(f"Budget: spent ${b['month_spent']:.2f} this month, ${b['month_left']:.2f} available now (paced), "
              f"${b['day_left']:.2f} left today")
        signals, arbs = self.scan(now, run_id=run_id, verbose=verbose)
        for a in arbs:
            msg = f"ARBITRAGE {a['event']}: {a['kind']} costs ${a['cost']:.3f} for ${a['payout']:.2f} payout"
            print("\n" + msg)
            notify(self.cfg, "Kalshi arb spotted", msg)

        held = self.db.open_tickers(self.mode)
        if self.mode == "live":
            held |= {p["ticker"] for p in self.kalshi.positions() if qty(p, "position") != 0}

        placed, seen_events, decisions = [], set(), []
        print(f"\n{len(signals)} candidate trade(s)")
        for sig in signals:
            action, why = "skipped", ""
            cap = min(b["month_left"], b["day_left"],
                      self.cfg.max_per_event - self.db.spent(self.mode, month_start(now).isoformat(), sig.event_ticker))
            if sig.ticker in held:
                why = "already holding this market"
            elif sig.event_ticker in seen_events:
                why = "already traded this city-day this run (buckets are correlated)"
            elif self.db.one("SELECT 1 FROM trades WHERE mode=? AND event=? AND status!='cancelled'",
                             (self.mode, sig.event_ticker)):
                why = "already have a position in this city-day"
            elif cap < sig.price + 0.02:
                why = f"budget exhausted (cap now ${max(cap, 0):.2f})"
            else:
                size_signal(sig, self.cfg.monthly_budget, cap, self.cfg)
                if sig.count < 1:
                    why = "Kelly size or visible liquidity rounds to zero contracts"
                else:
                    action = "traded"
            reason, ctx = self.explain(sig)
            decisions.append({"run_id": run_id, "ts": ts, "strategy": sig.strategy, "event": sig.event_ticker,
                              "ticker": sig.ticker, "side": sig.side, "price": sig.price,
                              "model_p": round(sig.model_prob, 4), "adj_p": round(sig.prob, 4),
                              "edge": round(sig.edge, 4), "action": action, "reason": why or reason})
            print(f"  [{action:7}] {sig.describe()}" + (f"  — {why}" if why else ""))
            if action != "traded":
                continue
            order_id = None
            if self.mode == "live":
                try:
                    order = self.kalshi.buy_limit(sig.ticker, sig.side, sig.count, sig.price)
                    order_id = order.get("order_id")
                except Exception as e:
                    self.warn(f"order failed for {sig.ticker}: {e}")
                    decisions[-1]["action"], decisions[-1]["reason"] = "error", f"order failed: {e}"
                    continue
            lead = self.context.get(sig.event_ticker, {}).get("lead_h")
            self.db.insert("trades", {
                "run_id": run_id, "ts": ts, "mode": self.mode, "strategy": sig.strategy,
                "rule_version": RULE_VERSION, "ticker": sig.ticker, "event": sig.event_ticker,
                "series": sig.series, "label": sig.title, "side": sig.side, "price": sig.price,
                "count": sig.count, "cost": sig.cost, "model_p": round(sig.model_prob, 4),
                "adj_p": round(sig.prob, 4), "edge": round(sig.edge, 4),
                "lead_h": round(lead, 1) if lead is not None else None,
                "reason": reason, "context": ctx, "order_id": order_id, "status": "open"})
            b["month_left"] -= sig.cost
            b["day_left"] -= sig.cost
            seen_events.add(sig.event_ticker)
            placed.append(sig)
            print(f"    -> {'PLACED' if self.mode == 'live' else 'PAPER'} {sig.count} x {sig.side.upper()} "
                  f"@ ${sig.price:.2f} = ${sig.cost:.2f}\n       why: {reason}")
        self.db.insert_many("decisions", decisions)

        if self.cfg.arb_scan:
            from .arbscan import scan_all
            try:
                scan_all(self.kalshi, self.db, max_seconds=self.cfg.arb_scan_seconds)
            except Exception as e:
                self.warn(f"bracket scan failed: {e}")

        self.db.update("runs", "id", run_id, {
            "duration_s": round(time.time() - t0, 1), "n_events": self.n_events, "n_snapshots": self.n_snapshots,
            "n_candidates": len(signals), "n_trades": len(placed),
            "month_spent": self.budget(now)["month_spent"], "warnings": "\n".join(self.warnings)})
        if placed:
            notify(self.cfg, f"Kalshi bot: {len(placed)} {self.mode} trade(s)",
                   "\n".join(f"{s.side.upper()} {s.count}x {s.ticker} @ ${s.price:.2f} (edge {s.edge:+.2f})"
                             for s in placed))
        if len(self.warnings) >= 5:
            notify(self.cfg, "Kalshi bot: warnings", "\n".join(self.warnings[:10]))
        return placed

    def _unfilled(self, order_id: str, remaining: float):
        """Shrink a trade by the part of its order that never filled."""
        for r in self.db.q("SELECT id, count, price FROM trades WHERE order_id=?", (order_id,)):
            cnt = max(0, r["count"] - int(round(remaining)))
            cost = round(cnt * r["price"] + taker_fee(r["price"], cnt), 2) if cnt else 0.0
            self.db.update("trades", "id", r["id"], {"count": cnt, "cost": cost,
                                                      **({"status": "cancelled"} if cnt == 0 else {})})

    # ------------------------------------------------------------------ settlement
    def settle(self):
        for r in self.db.q("SELECT id, ticker, side, count, cost FROM trades WHERE status='open'"):
            res = self.db.one("SELECT result FROM settlements WHERE ticker=?", (r["ticker"],))
            if res is None:
                try:
                    m = self.kalshi.market(r["ticker"])
                except Exception as e:
                    self.warn(f"could not check {r['ticker']}: {e}")
                    continue
                res = m.get("result")
                if res in ("yes", "no"):
                    val = m.get("expiration_value")
                    self.db.insert("settlements", {
                        "ticker": r["ticker"], "event": m.get("event_ticker"), "series": m.get("event_ticker", "").split("-")[0],
                        "result": res, "value": float(val) if val not in (None, "") else None,
                        "settled_ts": m.get("settlement_ts") or m.get("close_time")})
            if res in ("yes", "no"):
                payout = r["count"] * (1.0 if res == r["side"] else 0.0)
                pnl = round(payout - r["cost"], 2)
                self.db.update("trades", "id", r["id"], {"status": "settled", "result": res, "payout": payout,
                                                          "pnl": pnl, "settled_ts": datetime.now(UTC).isoformat()})
                print(f"  settled {r['ticker']} {r['side']} -> {res}: P&L ${pnl:+.2f}")

    def report(self):
        for mode in ("paper", "live"):
            rows = self.db.q("SELECT * FROM trades WHERE mode=? AND status!='cancelled'", (mode,))
            if not rows:
                continue
            done = [r for r in rows if r["status"] == "settled"]
            cost = sum(r["cost"] for r in done)
            pnl = sum(r["pnl"] for r in done)
            wins = sum(1 for r in done if r["pnl"] > 0)
            print(f"\n[{mode}] {len(rows)} trades, {len(done)} settled, {len(rows) - len(done)} open")
            if done:
                bm = sum((r["model_p"] - (r["result"] == r["side"])) ** 2 for r in done) / len(done)
                bp = sum((r["price"] - (r["result"] == r["side"])) ** 2 for r in done) / len(done)
                print(f"  P&L ${pnl:+.2f} on ${cost:.2f} staked (ROI {pnl / cost:+.1%}), win rate {wins / len(done):.0%}")
                print(f"  Brier: model {bm:.3f} vs market {bp:.3f}  ({'model better' if bm < bp else 'market better'})")
            for s in ("forecast", "dead-bracket"):
                sd = [r for r in done if r["strategy"] == s]
                if sd:
                    print(f"  {s}: {len(sd)} settled, P&L ${sum(r['pnl'] for r in sd):+.2f}")
        g = gate_status(self.db, self.cfg)
        print(f"\nReview gate: {g['n']}/{g['need']} settled paper forecast trades, avg return "
              f"{g['avg_return']:+.1%} (need ≥{g['min_avg_return']:.0%}) → {'PASSED' if g['passed'] else 'locked'}")
