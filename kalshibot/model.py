"""Turn forecasts + observations into a probability distribution for the official daily high/low.

The official value Y is a whole °F. We model it as

    high:  Y = max(P, round(X))        low:  Y = min(P, round(X))

* P is the extreme already observed today: hourly readings, upgraded with the exact 6-hour
  max/min groups from METAR remarks, plus a small chance the true peak fell between readings.
* X is the extreme over the *remaining* hours of the climate day: a weighted mixture of normals,
  one per ensemble member (ECMWF, GFS, ICON), recentred on a blend of three sources
  (NWS point forecast, deterministic models, ensemble mean). Each source is first corrected by
  its own bias against this exact station over the past week, and the kernels are widened with
  lead time because raw ensembles are overconfident.

Everything is analytic (no Monte Carlo), so results are deterministic and fast.
"""
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .stations import Station
from .weather import ENSEMBLE_MODELS, WeatherData, climate_window, extreme, observed_extreme

# Hourly sampling can miss the true extreme between readings. Distribution of
# (true extreme - hourly extreme) in whole °F when the max is a sharp local peak.
PEAK_GAP = {0: 0.55, 1: 0.35, 2: 0.10}
EDGE_GAP = {0: 0.80, 1: 0.20}      # extreme sits on a monotonic stretch / the edge of the day
EXACT_GAP = {0: 1.0}               # a 6-hour METAR group pins it down
PEAK_GAP_MEAN = sum(k * p for k, p in PEAK_GAP.items())
BLEND = {"nws": 0.40, "det": 0.30, "ens": 0.30}
BIAS_DAYS = 6


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


@dataclass
class Forecast:
    station: Station
    kind: str                       # "high" | "low"
    day: object
    observed: float | None = None   # observed extreme so far today
    gap: dict = field(default_factory=lambda: dict(PEAK_GAP))  # P(true extreme - observed = g)
    members: list = field(default_factory=list)  # [(weight, mean, sigma)] for X
    center: float | None = None
    notes: dict = field(default_factory=dict)
    biases: dict = field(default_factory=dict)

    def cdf(self, k: int) -> float:
        """P(Y <= k)."""
        if self.kind == "high":
            p_past = 1.0
            if self.observed is not None:
                p_past = sum(p for g, p in self.gap.items() if self.observed + g <= k)
            p_rem = 1.0 if not self.members else sum(w * _ncdf((k + 0.5 - m) / s) for w, m, s in self.members)
            return p_past * p_rem
        # low: P(Y <= k) = 1 - P(past >= k+1) * P(round(X) >= k+1)
        p_past = 1.0
        if self.observed is not None:
            p_past = sum(p for g, p in self.gap.items() if self.observed - g >= k + 1)
        p_rem = 1.0 if not self.members else sum(w * (1 - _ncdf((k + 0.5 - m) / s)) for w, m, s in self.members)
        return 1.0 - p_past * p_rem

    def prob(self, strike_type: str, floor=None, cap=None) -> float:
        """Probability that a Kalshi market resolves YES."""
        if strike_type == "greater":      # Y > floor
            p = 1 - self.cdf(int(floor))
        elif strike_type == "less":       # Y < cap
            p = self.cdf(int(cap) - 1)
        elif strike_type == "between":    # floor <= Y <= cap
            p = self.cdf(int(cap)) - self.cdf(int(floor) - 1)
        else:
            raise ValueError(f"unsupported strike_type {strike_type}")
        return min(max(p, 0.0), 1.0)

    @property
    def obs_driven(self) -> bool:
        """True when what has already been observed, not the forecast, mostly decides the outcome.

        Then traders watching live 5-minute data know more than our hourly feed: don't trade.
        """
        if self.observed is None:
            return False
        if not self.members:
            return True
        if self.kind == "high":
            p_beyond = sum(w * (1 - _ncdf((self.observed + 0.5 - m) / s)) for w, m, s in self.members)
        else:
            p_beyond = sum(w * _ncdf((self.observed - 0.5 - m) / s) for w, m, s in self.members)
        return p_beyond < 0.5


def _ens_extremes(ens: dict, start, end, kind, full=False) -> list[tuple[float, float]]:
    """[(weight, member extreme)] with weights summing to 1 across the systems that have data."""
    per_model = {}
    for model, members in ens.items():
        vals = [x for x in (extreme(s, start, end, kind, full) for s in members) if x is not None]
        if vals:
            per_model[model] = vals
    total_w = sum(ENSEMBLE_MODELS[m] for m in per_model)
    return [(ENSEMBLE_MODELS[m] / total_w / len(vals), v) for m, vals in per_model.items() for v in vals]


def _source_values(wx: WeatherData, st: Station, start, end, kind, with_nws=True, full=False) -> dict:
    ens = _ens_extremes(wx.ensembles(st), start, end, kind, full)
    det = [x for x in (extreme(s, start, end, kind, full) for s in wx.deterministic(st).values()) if x is not None]
    out = {
        "ens": sum(w * v for w, v in ens) if ens else None,
        "det": sum(det) / len(det) if det else None,
    }
    if with_nws:
        out["nws"] = extreme(wx.nws_hourly(st), start, end, kind)
    return {k: v for k, v in out.items() if v is not None}


def source_biases(wx: WeatherData, st: Station, kind: str, now: datetime, official: dict | None = None):
    """Per-source mean of (observed extreme - source extreme) over the last completed climate days.

    Gridded models miss what a particular airport thermometer sees (coastline, urban heat,
    elevation, desert heating), and each model misses differently. A week of free NWS
    observations measures it. Shrunk toward zero so a couple of odd days don't dominate.
    NWS's own past forecasts aren't available for free, so the NWS source gets no correction.
    """
    diffs = {"ens": [], "det": []}
    n_official = 0
    tz_today = climate_window(st, now.date())
    today = now.date() if now >= tz_today[0] else now.date() - timedelta(days=1)
    for back in range(1, BIAS_DAYS + 1):
        s, e = climate_window(st, today - timedelta(days=back))
        if e > now:
            continue
        day = today - timedelta(days=back)
        if official and day in official:
            truth = official[day]  # Kalshi's settled value: exactly what we're predicting
            n_official += 1
        else:
            truth, _, obs = observed_extreme(wx, st, s, e, kind)
            if truth is None or len(obs) < 18:
                continue
        for k, v in _source_values(wx, st, s, e, kind, with_nws=False, full=True).items():
            diffs[k].append(truth - v)
    out, n = {}, 0
    for k, d in diffs.items():
        if d:
            n = max(n, len(d))
            out[k] = max(-6.0, min(6.0, sum(d) / len(d) * len(d) / (len(d) + 3)))
    return out, n, n_official


def build_forecast(wx: WeatherData, st: Station, kind: str, day, now: datetime, official: dict | None = None) -> Forecast:
    start, end = climate_window(st, day)
    fc = Forecast(st, kind, day)
    sign = 1 if kind == "high" else -1

    # 1) what has already happened today
    if now > start:
        val, covered, obs = observed_extreme(wx, st, start, min(now, end), kind)
        fc.observed = val
        fc.notes["n_obs"] = len(obs)
        if val is not None:
            fc.gap = EXACT_GAP if covered else _gap_shape(wx, st, start, obs, val, kind)

    rem_start = max(start, now.replace(minute=0, second=0, microsecond=0))
    if rem_start >= end - timedelta(minutes=30):
        return fc  # day is over: only observations matter
    hours_ahead = max(0.0, ((rem_start + (end - rem_start) / 2) - now).total_seconds() / 3600)

    # 2) the three sources over the remaining hours, each bias-corrected
    vals = _source_values(wx, st, rem_start, end, kind)
    if not vals:
        if fc.observed is not None:
            return fc
        raise RuntimeError(f"no forecast data for {st.icao}")
    biases, n_bias, n_official = source_biases(wx, st, kind, now, official)
    corrected = {}
    for k, v in vals.items():
        if k == "nws":
            corrected[k] = v
        elif k in biases:
            corrected[k] = v + biases[k]
        else:  # no history: hourly model output understates peaks
            corrected[k] = v + sign * PEAK_GAP_MEAN
    wsum = sum(BLEND[k] for k in corrected)
    fc.center = sum(BLEND[k] * v for k, v in corrected.items()) / wsum

    fc.notes.update({k: round(v, 1) for k, v in vals.items()})
    fc.notes.update({f"bias_{k}": round(v, 1) for k, v in biases.items()})
    fc.notes.update(bias_days=n_bias, bias_official_days=n_official, hours_ahead=round(hours_ahead, 1),
                    sigma=round(min(3.2, 1.1 + 0.045 * hours_ahead), 2))
    fc.biases = biases

    # 3) spread: ensemble shape around the blended centre, widened with lead time
    sigma = min(3.2, 1.1 + 0.045 * hours_ahead)
    raw = _ens_extremes(wx.ensembles(st), rem_start, end, kind)
    if raw:
        ens_mean = sum(w * v for w, v in raw)
        fc.members = [(w, v - ens_mean + fc.center, sigma) for w, v in raw]
        fc.notes["n_members"] = len(raw)
    else:
        fc.members = [(1.0, fc.center, sigma + 0.8)]
    return fc


def _gap_shape(wx, st, start, obs: dict, val: float, kind: str) -> dict:
    """How likely is it that the real extreme fell between hourly readings?"""
    items = sorted(obs.items())
    i = next((j for j, (_, v) in enumerate(items) if v == val), None)
    if i is None:
        return EDGE_GAP  # value came from a 6-hour group that beat every hourly reading
    prev_v = items[i - 1][1] if i > 0 else None
    next_v = items[i + 1][1] if i + 1 < len(items) else None
    if prev_v is None:
        # extreme at the start of the day: temperature was trending away from it. Look at the
        # last reading before the window to judge what it was at midnight.
        before = wx.observations(st, start - timedelta(hours=2), start - timedelta(seconds=1))
        if before:
            last = before[max(before)]
            mid = round((last + val) / 2)
            if (kind == "high" and mid > val) or (kind == "low" and mid < val):
                return {0: 0.5, abs(int(mid - val)): 0.5}
        return EDGE_GAP
    if next_v is None:
        return EDGE_GAP  # latest reading; the forecast for the remaining hours covers further moves
    is_peak = (prev_v < val and next_v < val) if kind == "high" else (prev_v > val and next_v > val)
    return PEAK_GAP if is_peak else EDGE_GAP
