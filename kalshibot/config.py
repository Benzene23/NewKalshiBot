"""Settings, read from environment variables (or a .env file) with safe defaults."""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _f(name, default):
    return float(os.environ.get(name, default))


def _b(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # --- mode ---
    live: bool = False                 # False = paper trading (no real orders)
    env: str = "prod"                  # "prod" or "demo" (Kalshi's fake-money exchange)
    key_id: str = ""
    private_key_pem: str = ""          # PEM text, or use private_key_path
    private_key_path: str = ""

    # --- money limits (dollars) ---
    monthly_budget: float = 50.0       # hard cap on total cost of buys per calendar month (UTC)
    max_per_trade: float = 2.0
    max_per_event: float = 2.0         # one city/day
    max_per_day: float = 4.0           # also paced: never ahead of budget * (day of month / days in month) + slack
    pace_slack: float = 5.0

    # --- edge requirements ---
    min_edge: float = 0.06             # required (prob - price - fee) per $1 contract
    min_price: float = 0.06            # skip contracts cheaper than this (longshot bias / model tails)
    max_price: float = 0.94
    market_weight: float = 0.35        # shrink our probability toward the market price (humility)
    kelly_fraction: float = 0.20
    max_lead_hours: float = 36.0       # only trade markets whose climate day ends within this many hours
    min_volume: float = 200.0          # skip illiquid events (24h volume, contracts)
    max_disagreement: float = 0.30     # |model - market| this large usually means we're missing info
    max_event_divergence: float = 0.45 # model vs market distribution (total variation) over the whole city-day
    min_hours_left: float = 3.0        # late in the day, traders watching live 5-minute data know more

    # --- dead-bracket sweeper (buy outcomes observations already decided, when quotes are stale) ---
    dead_max_price: float = 0.97
    dead_min_edge: float = 0.015

    # --- review gate: live orders stay locked until paper results earn them ---
    gate_min_trades: int = 30
    gate_min_avg_return: float = 0.01
    gate_override: bool = False

    # --- exchange-wide bracket-gap scan ---
    arb_scan: bool = True
    arb_scan_seconds: float = 90.0

    # --- data ---
    data_dir: Path = field(default_factory=lambda: Path("data"))
    series: tuple = ()                 # empty = all known series
    user_agent: str = "kalshi-weather-bot (github.com/benzene23/newkalshibot)"

    # --- notifications (optional, free) ---
    ntfy_topic: str = ""               # https://ntfy.sh/<topic>
    discord_webhook: str = ""

    @property
    def base_url(self) -> str:
        if self.env == "demo":
            return "https://demo-api.kalshi.co/trade-api/v2"
        return "https://api.elections.kalshi.com/trade-api/v2"

    @classmethod
    def from_env(cls) -> "Config":
        _load_dotenv()
        series = tuple(s.strip() for s in os.environ.get("SERIES", "").split(",") if s.strip())
        return cls(
            live=_b("LIVE", False),
            env=os.environ.get("KALSHI_ENV", "prod"),
            key_id=os.environ.get("KALSHI_KEY_ID", ""),
            private_key_pem=os.environ.get("KALSHI_PRIVATE_KEY", ""),
            private_key_path=os.environ.get("KALSHI_PRIVATE_KEY_PATH", ""),
            monthly_budget=min(_f("MONTHLY_BUDGET", 50), 50.0) if not _b("ALLOW_BUDGET_OVER_50", False) else _f("MONTHLY_BUDGET", 50),
            max_per_trade=_f("MAX_PER_TRADE", 2),
            max_per_event=_f("MAX_PER_EVENT", 2),
            max_per_day=_f("MAX_PER_DAY", 4),
            pace_slack=_f("PACE_SLACK", 5),
            min_edge=_f("MIN_EDGE", 0.06),
            min_price=_f("MIN_PRICE", 0.06),
            max_price=_f("MAX_PRICE", 0.94),
            market_weight=_f("MARKET_WEIGHT", 0.35),
            kelly_fraction=_f("KELLY_FRACTION", 0.20),
            max_lead_hours=_f("MAX_LEAD_HOURS", 36),
            min_volume=_f("MIN_VOLUME", 200),
            min_hours_left=_f("MIN_HOURS_LEFT", 3),
            max_disagreement=_f("MAX_DISAGREEMENT", 0.30),
            max_event_divergence=_f("MAX_EVENT_DIVERGENCE", 0.45),
            data_dir=Path(os.environ.get("DATA_DIR", "data")),
            gate_override=_b("GATE_OVERRIDE", False),
            arb_scan=_b("ARB_SCAN", True),
            arb_scan_seconds=_f("ARB_SCAN_SECONDS", 90),
            series=series,
            ntfy_topic=os.environ.get("NTFY_TOPIC", ""),
            discord_webhook=os.environ.get("DISCORD_WEBHOOK", ""),
        )
