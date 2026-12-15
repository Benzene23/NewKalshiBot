"""Find mispriced contracts and size bets."""
import math
from dataclasses import dataclass

from .kalshi import dollars, qty


def taker_fee(price: float, count: int) -> float:
    """Kalshi general taker fee: ceil to the cent of 0.07 * C * P * (1-P)."""
    return math.ceil(0.07 * count * price * (1 - price) * 100 - 1e-9) / 100


@dataclass
class Signal:
    ticker: str
    event_ticker: str
    series: str
    side: str            # "yes" | "no"
    price: float         # ask we pay, dollars
    model_prob: float    # our raw probability for this side
    prob: float          # after shrinking toward the market
    edge: float          # prob - price - fee per contract
    available: float     # contracts available at that price
    title: str
    count: int = 0
    cost: float = 0.0    # price*count + fee
    strategy: str = "forecast"

    def describe(self) -> str:
        return (f"{self.side.upper():>3} {self.ticker:<28} @ ${self.price:.2f}  "
                f"model {self.model_prob:5.1%} (adj {self.prob:5.1%})  edge {self.edge:+.3f}  {self.title}")


def evaluate_market(m: dict, p_yes: float, cfg) -> list[Signal]:
    """Return candidate buys (yes and/or no) whose fee-adjusted edge clears the bar."""
    out = []
    sides = (
        ("yes", dollars(m, "yes_ask"), qty(m, "yes_ask_size"), p_yes),
        # buying NO at no_ask lifts the YES bids
        ("no", dollars(m, "no_ask"), qty(m, "yes_bid_size"), 1 - p_yes),
    )
    for side, ask, size, p in sides:
        if ask is None or not (cfg.min_price <= ask <= cfg.max_price):
            continue
        if abs(p - ask) > cfg.max_disagreement:
            continue
        # Humility: blend our view with the market's. A model that disagrees wildly with
        # a liquid market is more often wrong than the market.
        prob = (1 - cfg.market_weight) * p + cfg.market_weight * ask
        fee_per = 0.07 * ask * (1 - ask)
        edge = prob - ask - fee_per
        if edge >= cfg.min_edge:
            out.append(Signal(m["ticker"], m["event_ticker"], m["event_ticker"].split("-")[0], side,
                              ask, p, prob, edge, size,
                              m.get("yes_sub_title" if side == "yes" else "no_sub_title") or m.get("title", "")))
    return out


def size_signal(sig: Signal, bankroll: float, cap: float, cfg) -> Signal:
    """Fractional Kelly on the monthly bankroll, capped by limits and visible liquidity."""
    kelly = (sig.prob - sig.price) / (1 - sig.price)
    stake = max(0.0, min(kelly * cfg.kelly_fraction * bankroll, cap, cfg.max_per_trade))
    count = int(stake // (sig.price * 1.02))
    if sig.available > 0:
        count = min(count, int(sig.available))
    while count > 0 and count * sig.price + taker_fee(sig.price, count) > min(cap, cfg.max_per_trade) + 1e-9:
        count -= 1
    sig.count = count
    sig.cost = round(count * sig.price + taker_fee(sig.price, count), 2) if count else 0.0
    return sig


def certain_outcome(m: dict, kind: str, reading: float, margin: float = 1.0) -> str | None:
    """'yes'/'no' if an actual observed reading already decides this market, else None.

    A day's official high can't be below any reading taken that day (and a low can't be above one).
    `margin` absorbs rounding/source differences between NWS readings and the settlement source.
    """
    st, f, c = m["strike_type"], m.get("floor_strike"), m.get("cap_strike")
    if kind == "high":
        lo = reading - margin  # official high >= lo
        if st == "between" and lo > c:
            return "no"
        if st == "less" and lo >= c:
            return "no"
        if st == "greater" and lo > f:
            return "yes"
    else:
        hi = reading + margin  # official low <= hi
        if st == "between" and hi < f:
            return "no"
        if st == "greater" and hi <= f:
            return "no"
        if st == "less" and hi < c:
            return "yes"
    return None


def dead_bracket_signal(m: dict, kind: str, reading: float, cfg) -> Signal | None:
    """Stale-quote sweeper: buy the side observations have already decided, if it's still cheap."""
    side = certain_outcome(m, kind, reading)
    if not side:
        return None
    ask = dollars(m, f"{side}_ask")
    size = qty(m, "yes_ask_size" if side == "yes" else "yes_bid_size")
    if ask is None or ask <= 0 or ask > cfg.dead_max_price:
        return None
    edge = 1.0 - ask - 0.07 * ask * (1 - ask)
    if edge < cfg.dead_min_edge:
        return None
    return Signal(m["ticker"], m["event_ticker"], m["event_ticker"].split("-")[0], side, ask, 1.0, 1.0, edge,
                  size, m.get("yes_sub_title" if side == "yes" else "no_sub_title") or m.get("title", ""),
                  strategy="dead-bracket")


def event_divergence(markets: list[dict], probs: dict) -> float | None:
    """Total variation distance between the model's bucket distribution and the market's (mid prices).

    0 = identical, 1 = no overlap. A large value means the model sees a different weather
    regime than the market (e.g. a split ensemble on a marine-layer night), which is more often
    a model failure than a market failure.
    """
    mids = []
    for m in markets:
        b, a = dollars(m, "yes_bid"), dollars(m, "yes_ask")
        if a is None:
            return None
        mids.append(((b or 0.0) + a) / 2)
    tot = sum(mids)
    if tot <= 0:
        return None
    return 0.5 * sum(abs(probs[m["ticker"]] - x / tot) for m, x in zip(markets, mids))
