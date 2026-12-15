import base64
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from kalshibot.config import Config
from kalshibot.journal import Journal
from kalshibot.kalshi import KalshiClient, dollars, qty
from kalshibot.model import EXACT_GAP, Forecast
from kalshibot.stations import STATIONS
from kalshibot.strategy import evaluate_market, size_signal, taker_fee
from kalshibot.weather import climate_window, parse_six_hour_groups
from kalshibot.bot import Bot, event_date

UTC = timezone.utc


def fc_normal(center, sigma=2.0, kind="high", observed=None, gap=None):
    f = Forecast(STATIONS["KNYC"], kind, date(2026, 12, 15), observed=observed, members=[(1.0, center, sigma)])
    if gap:
        f.gap = gap
    return f


# ---------------------------------------------------------------- model
def test_bucket_partition_sums_to_one():
    f = fc_normal(64.3, 2.2)
    probs = [f.prob("less", cap=60)] + [f.prob("between", floor=a, cap=a + 1) for a in range(60, 70, 2)] \
        + [f.prob("greater", floor=69)]
    assert sum(probs) == pytest.approx(1.0, abs=1e-9)


def test_strike_semantics_match_kalshi_subtitles():
    # "greater 71" = 72° or above, "less 64" = 63° or below, "between 64-65" inclusive
    f = Forecast(STATIONS["KNYC"], "high", date(2026, 12, 15), members=[(1.0, 72.0, 0.01)])
    assert f.prob("greater", floor=71) == pytest.approx(1.0)
    assert f.prob("greater", floor=72) == pytest.approx(0.0, abs=1e-6)
    f = Forecast(STATIONS["KNYC"], "high", date(2026, 12, 15), members=[(1.0, 63.0, 0.01)])
    assert f.prob("less", cap=64) == pytest.approx(1.0)
    assert f.prob("between", floor=64, cap=65) == pytest.approx(0.0, abs=1e-6)


def test_observed_high_is_a_floor():
    f = fc_normal(55.0, 1.5, observed=61, gap=EXACT_GAP)
    assert f.prob("less", cap=61) == 0.0
    assert f.prob("between", floor=60, cap=61) == pytest.approx(1.0, abs=1e-4)
    assert f.obs_driven


def test_observed_low_is_a_ceiling():
    f = fc_normal(40.0, 1.5, kind="low", observed=30, gap=EXACT_GAP)
    assert f.prob("greater", floor=30) == 0.0
    assert f.prob("between", floor=29, cap=30) == pytest.approx(1.0, abs=1e-4)


def test_forecast_driven_when_rest_of_day_will_beat_observation():
    f = fc_normal(70.0, 2.0, observed=55)
    assert not f.obs_driven


# ---------------------------------------------------------------- weather helpers
def test_climate_day_uses_standard_time_even_in_summer():
    st = STATIONS["KNYC"]
    s, e = climate_window(st, date(2026, 7, 4))
    assert s == datetime(2026, 7, 4, 5, tzinfo=UTC)  # midnight EST = 05Z, not 04Z (EDT)
    assert (e - s).total_seconds() == 86400
    s, _ = climate_window(STATIONS["KPHX"], date(2026, 7, 4))
    assert s == datetime(2026, 7, 4, 7, tzinfo=UTC)


def test_six_hour_groups():
    raw = "KLAX 142353Z 25006KT 10SM CLR 21/07 A3005 RMK AO2 SLP176 T02110067 10228 20194 56010 $"
    assert parse_six_hour_groups(raw) == (73.0, 67.0)
    raw = "KDEN 150553Z 00000KT 10SM CLR M08/M12 A3020 RMK AO2 SLP250 T10781122 11011 21083"
    assert parse_six_hour_groups(raw) == (30.0, 17.0)
    assert parse_six_hour_groups("KXYZ 150553Z RMK AO2 SLP250") == (None, None)


def test_event_date():
    assert event_date("KXHIGHNY-26DEC15") == date(2026, 12, 15)
    assert event_date("KXLOWTDEN-27JAN01") == date(2027, 1, 1)


# ---------------------------------------------------------------- money
def test_fee_rounds_up_to_cent():
    assert taker_fee(0.50, 1) == 0.02     # 0.0175 -> 0.02
    assert taker_fee(0.50, 100) == 1.75
    assert taker_fee(0.06, 29) == 0.12    # 0.1133 -> 0.12


def test_price_parsing_handles_new_and_legacy_fields():
    assert dollars({"yes_ask_dollars": "0.3100"}, "yes_ask") == 0.31
    assert dollars({"yes_ask": 31}, "yes_ask") == 0.31
    assert qty({"yes_ask_size_fp": "1.25"}, "yes_ask_size") == 1.25
    assert qty({"position": 3}, "position") == 3


def cfg(**kw):
    c = Config()
    for k, v in kw.items():
        setattr(c, k, v)
    return c


MARKET = {"ticker": "KXHIGHNY-26DEC15-B64.5", "event_ticker": "KXHIGHNY-26DEC15", "strike_type": "between",
          "yes_ask_dollars": "0.40", "no_ask_dollars": "0.62", "yes_ask_size_fp": "50", "yes_bid_size_fp": "50",
          "yes_sub_title": "64° to 65°", "no_sub_title": "64° to 65°"}


def test_edge_requires_clearing_fees_and_shrinkage():
    c = cfg(market_weight=0.35, min_edge=0.06, max_disagreement=0.5)
    assert evaluate_market(MARKET, 0.45, c) == []            # 5 points raw edge is not enough
    sigs = evaluate_market(MARKET, 0.60, c)
    assert [s.side for s in sigs] == ["yes"]
    assert sigs[0].edge == pytest.approx(0.65 * 0.60 + 0.35 * 0.40 - 0.40 - 0.07 * 0.4 * 0.6)
    assert [s.side for s in evaluate_market(MARKET, 0.15, c)] == ["no"]


def test_huge_disagreement_is_skipped():
    assert evaluate_market(MARKET, 0.95, cfg(max_disagreement=0.30)) == []


def test_sizing_never_exceeds_caps():
    c = cfg(max_per_trade=2.0, kelly_fraction=0.5)
    sig = evaluate_market(MARKET, 0.70, cfg(max_disagreement=0.5))[0]
    size_signal(sig, bankroll=50, cap=1.30, cfg=c)
    assert sig.count >= 1 and sig.cost <= 1.30
    size_signal(sig, bankroll=50, cap=100, cfg=c)
    assert sig.cost <= 2.0


def test_budget_is_paced_and_capped(tmp_path):
    bot = Bot.__new__(Bot)
    bot.cfg = cfg(monthly_budget=50, pace_slack=5, max_per_day=4, live=False)
    bot.mode = "paper"
    bot.journal = Journal(tmp_path / "t.jsonl")
    now = datetime(2026, 12, 2, 12, tzinfo=UTC)
    b = bot.budget(now)
    assert b["month_left"] == pytest.approx(50 * 2 / 31 + 5)
    bot.journal.add({"ts": now.isoformat(), "mode": "paper", "ticker": "X", "event": "E", "cost": 3.5, "status": "open"})
    b = bot.budget(now)
    assert b["day_left"] == pytest.approx(0.5)
    end = datetime(2026, 12, 31, 12, tzinfo=UTC)
    assert bot.budget(end)["month_left"] == pytest.approx(50 - 3.5)


def test_config_refuses_budget_over_50(monkeypatch):
    monkeypatch.setenv("MONTHLY_BUDGET", "500")
    monkeypatch.delenv("ALLOW_BUDGET_OVER_50", raising=False)
    assert Config.from_env().monthly_budget == 50


# ---------------------------------------------------------------- auth
def test_request_signature_verifies():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    c = KalshiClient("https://api.elections.kalshi.com/trade-api/v2", "kid", pem)
    h = c._headers("GET", "/portfolio/balance")
    msg = (h["KALSHI-ACCESS-TIMESTAMP"] + "GET" + "/trade-api/v2/portfolio/balance").encode()
    key.public_key().verify(base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]), msg,
                            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                            hashes.SHA256())
    assert h["KALSHI-ACCESS-KEY"] == "kid"
