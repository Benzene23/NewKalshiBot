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
