"""Scan Kalshi temperature markets, compare with our forecast, trade within a hard monthly budget."""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from .journal import Journal, day_start, month_start
from .kalshi import KalshiClient, dollars, qty
from .model import build_forecast
from .notify import notify
from .stations import CLI_TO_ICAO, SERIES, STATIONS
from .strategy import evaluate_market, size_signal, taker_fee
from .weather import WeatherData, climate_window

UTC = timezone.utc
MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}


def event_date(event_ticker: str) -> date | None:
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})$", event_ticker)
    if not m:
        return None
    return date(2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)))


class Bot:
    def __init__(self, cfg):
        self.cfg = cfg
        pem = cfg.private_key_pem
        if not pem and cfg.private_key_path:
            pem = open(cfg.private_key_path).read()
        pem = pem.replace("\\n", "\n")
        self.kalshi = KalshiClient(cfg.base_url, cfg.key_id, pem)
        self.wx = WeatherData(cfg.user_agent, cache_dir=cfg.data_dir)
        self.journal = Journal(cfg.data_dir / "trades.jsonl")
        self.mode = "live" if cfg.live else "paper"
        if cfg.live and not self.kalshi.authenticated:
            raise SystemExit("LIVE=true needs KALSHI_KEY_ID and KALSHI_PRIVATE_KEY(_PATH).")

    # ------------------------------------------------------------------ budget
    def _live_month_spend(self, now) -> float:
        """Cost of buys this month according to Kalshi itself (survives a lost journal)."""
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
        spent_month = self.journal.spent(self.mode, month_start(now))
        if self.cfg.live:
            spent_month = max(spent_month, self._live_month_spend(now))
        days_in_month = (month_start(now + timedelta(days=32 - now.day)) - month_start(now)).days
        paced_allowance = self.cfg.monthly_budget * now.day / days_in_month + self.cfg.pace_slack
        return {
            "month_spent": spent_month,
            "month_left": max(0.0, min(self.cfg.monthly_budget, paced_allowance) - spent_month),
            "day_left": max(0.0, self.cfg.max_per_day - self.journal.spent(self.mode, day_start(now))),
        }

    # ------------------------------------------------------------------ scanning
    def scan(self, now=None, verbose=True):
        now = now or datetime.now(UTC)
        series_list = self.cfg.series or tuple(SERIES)
        signals, arbs, summaries = [], [], []
        for series in series_list:
            if series not in SERIES:
                print(f"! unknown series {series}, skipping")
                continue
            icao, kind = SERIES[series]
            st = STATIONS[icao]
            try:
                markets = [m for m in self.kalshi.markets(series_ticker=series, status="open")
                           if m.get("market_type", "binary") == "binary"]
            except Exception as e:
                print(f"! {series}: {e}")
                continue
            by_event = defaultdict(list)
            for m in markets:
                by_event[m["event_ticker"]].append(m)

            for ev, ms in sorted(by_event.items()):
                day = event_date(ev)
                if not day:
                    continue
                start, end = climate_window(st, day)
                lead_h = (end - now).total_seconds() / 3600
                if lead_h <= 0 or lead_h > self.cfg.max_lead_hours:
                    continue
                code = re.search(r"\((CLI[A-Z]{3})\)", ms[0].get("rules_primary", ""))
                if code and CLI_TO_ICAO.get(code.group(1)) != icao:
                    print(f"! {ev}: settles on {code.group(1)}, not {icao}; skipping")
                    continue
                vol = sum(qty(m, "volume_24h") for m in ms)
                try:
                    fc = build_forecast(self.wx, st, kind, day, now)
                except Exception as e:
                    print(f"! {ev}: forecast failed: {e}")
                    continue

                probs = {m["ticker"]: fc.prob(m["strike_type"], m.get("floor_strike"), m.get("cap_strike"))
                         for m in ms}
                total = sum(probs.values())
                summaries.append((ev, st, kind, fc, ms, probs, vol))
                if verbose:
                    self._print_event(ev, st, kind, fc, ms, probs, vol)
                if abs(total - 1) > 0.03:
                    print(f"  ! bucket probabilities sum to {total:.3f}; strike parsing suspect, skipping event")
                    continue
                arb = self._check_arb(ev, ms)
                if arb:
                    arbs.append(arb)
                if vol < self.cfg.min_volume or lead_h < self.cfg.min_hours_left:
                    continue
                if fc.obs_driven:
                    if verbose:
                        print("  (outcome mostly set by today's observations; market has better live data, not trading)")
                    continue
                for m in ms:
                    signals.extend(evaluate_market(m, probs[m["ticker"]], self.cfg))
        signals.sort(key=lambda s: s.edge, reverse=True)
        return signals, arbs, summaries

    def _print_event(self, ev, st, kind, fc, ms, probs, vol):
        obs = f"obs so far {fc.observed:.0f}°F  " if fc.observed is not None else ""
        print(f"\n== {ev}  {st.name} daily {kind}  {obs}center {fc.center if fc.center is None else round(fc.center, 1)}  "
              f"24h vol {vol:.0f}  {fc.notes}")
        for m in sorted(ms, key=lambda m: (m.get("floor_strike") or -999, m.get("cap_strike") or 999)):
            ya, yb = dollars(m, "yes_ask"), dollars(m, "yes_bid")
            print(f"   {m.get('yes_sub_title', m['ticker']):<14} model {probs[m['ticker']]:6.1%}   "
                  f"market bid {yb if yb is not None else '-':>5} ask {ya if ya is not None else '-':>5}")

    @staticmethod
    def _check_arb(ev, ms):
        """Buckets of one event are mutually exclusive and exhaustive: buying every YES pays exactly $1."""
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

    # ------------------------------------------------------------------ trading
    def run(self, now=None, verbose=True):
        now = now or datetime.now(UTC)
        print(f"Kalshi weather bot — {self.mode.upper()} mode ({self.cfg.env}) — {now:%Y-%m-%d %H:%M} UTC")
        self.settle()
        if self.cfg.live:
            for o in self.kalshi.resting_orders():  # don't leave stale limit orders around
                if o.get("ticker", "").startswith(tuple(SERIES)):
                    self.kalshi.cancel_order(o["order_id"])
                    self._unfilled(o["order_id"], qty(o, "remaining_count"))
        b = self.budget(now)
        print(f"Budget: spent ${b['month_spent']:.2f} this month, ${b['month_left']:.2f} left, "
              f"${b['day_left']:.2f} left today")
        signals, arbs, _ = self.scan(now, verbose=verbose)
        for a in arbs:
            msg = f"ARBITRAGE {a['event']}: {a['kind']} costs ${a['cost']:.3f} for ${a['payout']:.2f} payout"
            print("\n" + msg)
            notify(self.cfg, "Kalshi arb spotted", msg)

        held = self.journal.open_tickers(self.mode)
        if self.cfg.live:
            held |= {p["ticker"] for p in self.kalshi.positions() if qty(p, "position") != 0}

        placed, seen_events = [], set()
        print(f"\n{len(signals)} candidate trade(s)")
        for sig in signals:
            print("  " + sig.describe())
            if sig.ticker in held or sig.event_ticker in seen_events:
                continue  # one position per event: buckets are correlated, don't stack
            cap = min(b["month_left"], b["day_left"],
                      self.cfg.max_per_event - self.journal.spent(self.mode, month_start(now), sig.event_ticker))
            if cap < sig.price + 0.02:
                continue
            size_signal(sig, self.cfg.monthly_budget, cap, self.cfg)
            if sig.count < 1:
                continue
            order_id, status = None, "open"
            if self.cfg.live:
                try:
                    order = self.kalshi.buy_limit(sig.ticker, sig.side, sig.count, sig.price)
                    order_id = order.get("order_id")
                except Exception as e:
                    print(f"    ! order failed: {e}")
                    continue
            self.journal.add({
                "ts": now.isoformat(), "mode": self.mode, "ticker": sig.ticker, "event": sig.event_ticker,
                "side": sig.side, "price": sig.price, "count": sig.count, "cost": sig.cost,
                "model_prob": round(sig.model_prob, 4), "prob": round(sig.prob, 4), "edge": round(sig.edge, 4),
                "title": sig.title, "order_id": order_id, "status": status,
            })
            b["month_left"] -= sig.cost
            b["day_left"] -= sig.cost
            seen_events.add(sig.event_ticker)
            placed.append(sig)
            print(f"    -> {'PLACED' if self.cfg.live else 'PAPER'} {sig.count} x {sig.side.upper()} "
                  f"@ ${sig.price:.2f} = ${sig.cost:.2f}")
        if placed:
            notify(self.cfg, f"Kalshi bot: {len(placed)} {self.mode} trade(s)",
                   "\n".join(f"{s.side.upper()} {s.count}x {s.ticker} @ ${s.price:.2f} (edge {s.edge:+.2f})"
                             for s in placed))
        return placed

    def _unfilled(self, order_id: str, remaining: float):
        """Shrink a journal entry by the part of its order that never filled."""
        for r in self.journal.rows:
            if r.get("order_id") == order_id and remaining > 0:
                r["count"] = max(0, r["count"] - int(round(remaining)))
                r["cost"] = round(r["count"] * r["price"] + taker_fee(r["price"], r["count"]), 2) if r["count"] else 0.0
                if r["count"] == 0:
                    r["status"] = "cancelled"
                self.journal.save()

    # ------------------------------------------------------------------ settlement & reporting
    def settle(self):
        changed = False
        for r in self.journal.rows:
            if r.get("status") != "open":
                continue
            try:
                m = self.kalshi.market(r["ticker"])
            except Exception as e:
                print(f"  ! could not check {r['ticker']}: {e}")
                continue
            result = m.get("result")
            if result in ("yes", "no"):
                payout = r["count"] * (1.0 if result == r["side"] else 0.0)
                r.update(status="settled", result=result, payout=payout, pnl=round(payout - r["cost"], 2))
                changed = True
                print(f"  settled {r['ticker']} {r['side']} -> {result}: P&L ${r['pnl']:+.2f}")
        if changed:
            self.journal.save()

    def report(self):
        for mode in ("paper", "live"):
            rows = self.journal.mode_rows(mode)
            if not rows:
                continue
            done = [r for r in rows if r.get("status") == "settled"]
            cost = sum(r["cost"] for r in done)
            pnl = sum(r["pnl"] for r in done)
            wins = sum(1 for r in done if r["pnl"] > 0)
            print(f"\n[{mode}] {len(rows)} trades, {len(done)} settled, {len(rows) - len(done)} open")
            if done:
                # Brier score: is our model a better forecaster than the price we paid?
                bm = sum((r["model_prob"] - (r["result"] == r["side"])) ** 2 for r in done) / len(done)
                bp = sum((r["price"] - (r["result"] == r["side"])) ** 2 for r in done) / len(done)
                print(f"  P&L ${pnl:+.2f} on ${cost:.2f} staked (ROI {pnl / cost:+.1%}), win rate {wins / len(done):.0%}")
                print(f"  Brier: model {bm:.3f} vs market {bp:.3f}  ({'model better' if bm < bp else 'market better'})")
            by_month = defaultdict(lambda: [0.0, 0.0])
            for r in rows:
                k = r["ts"][:7]
                by_month[k][0] += r["cost"]
                by_month[k][1] += r.get("pnl", 0.0)
            for k, (c, p) in sorted(by_month.items()):
                print(f"  {k}: staked ${c:.2f}, settled P&L ${p:+.2f}")
