"""Free weather data: Open-Meteo ensembles + deterministic models, NWS forecasts + observations.

All series are hourly temperatures in °F keyed by UTC datetime.
"""
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from .stations import Station

UTC = timezone.utc
ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
NWS_URL = "https://api.weather.gov"

# Ensemble systems and how much each counts in the blend (ECMWF ENS is the most skillful).
ENSEMBLE_MODELS = {"ecmwf_ifs025": 0.5, "gfs_seamless": 0.25, "icon_seamless": 0.25}
DETERMINISTIC_MODELS = ["best_match", "ecmwf_ifs025", "gfs_seamless", "icon_seamless", "gem_seamless"]

Series = dict  # datetime(UTC) -> float °F


def climate_window(st: Station, day: date) -> tuple[datetime, datetime]:
    """NWS climate days run midnight-to-midnight local *standard* time, even during DST."""
    tz = ZoneInfo(st.tz)
    std_offset = datetime(day.year, 1, 15, 12, tzinfo=tz).utcoffset()
    start = datetime(day.year, day.month, day.day, tzinfo=UTC) - std_offset
    return start, start + timedelta(days=1)


def _get(session: requests.Session, url: str, params=None, headers=None, tries=3, timeout=25):
    last = None
    for i in range(tries):
        try:
            r = session.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            last = f"{r.status_code} {r.text[:200]}"
        except requests.RequestException as e:  # network hiccup
            last = str(e)
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


def _parse_hourly(hourly: dict) -> dict[str, Series]:
    """Split an Open-Meteo hourly block into {column_name: series}."""
    times = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in hourly["time"]]
    out = {}
    for k, vals in hourly.items():
        if k == "time" or not k.startswith("temperature_2m"):
            continue
        s = {t: v for t, v in zip(times, vals) if v is not None}
        if s:
            out[k] = s
    return out


class WeatherData:
    def __init__(self, user_agent: str, cache_dir=None):
        self.s = requests.Session()
        self.ua = {"User-Agent": user_agent, "Accept": "application/geo+json"}
        self.cache_dir = cache_dir
        self._memo = {}

    def _memoize(self, key, fn):
        if key not in self._memo:
            self._memo[key] = fn()
        return self._memo[key]

    # --- Open-Meteo ---
    def ensembles(self, st: Station) -> dict[str, list[Series]]:
        """{model: [member series, ...]} — includes the control run."""
        def load():
            out = {}
            for model in ENSEMBLE_MODELS:
                try:
                    d = _get(self.s, ENSEMBLE_URL, params={
                        "latitude": st.lat, "longitude": st.lon, "hourly": "temperature_2m",
                        "models": model, "temperature_unit": "fahrenheit", "timezone": "GMT",
                        "past_days": 7, "forecast_days": 3,
                    })
                    members = list(_parse_hourly(d["hourly"]).values())
                    if members:
                        out[model] = members
                except Exception as e:
                    print(f"  ! ensemble {model} unavailable for {st.icao}: {e}")
            return out
        return self._memoize(("ens", st.icao), load)

    def deterministic(self, st: Station) -> dict[str, Series]:
        """{model: series}, covering the past 7 days (for bias estimation) and 3 days ahead."""
        def load():
            d = _get(self.s, FORECAST_URL, params={
                "latitude": st.lat, "longitude": st.lon, "hourly": "temperature_2m",
                "models": ",".join(DETERMINISTIC_MODELS), "temperature_unit": "fahrenheit",
                "timezone": "GMT", "past_days": 7, "forecast_days": 3,
            })
            out = {}
            for k, s in _parse_hourly(d["hourly"]).items():
                name = k.replace("temperature_2m_", "") if k != "temperature_2m" else "best_match"
                out[name] = s
            return out
        return self._memoize(("det", st.icao), load)

    # --- NWS ---
    def nws_hourly(self, st: Station) -> Series:
        def load():
            try:
                pts = self._points(st)
                d = _get(self.s, pts["forecastHourly"], headers=self.ua)
                out = {}
                for p in d["properties"]["periods"]:
                    t = datetime.fromisoformat(p["startTime"]).astimezone(UTC)
                    temp = float(p["temperature"])
                    if p.get("temperatureUnit") == "C":
                        temp = temp * 9 / 5 + 32
                    out[t] = temp
                return out
            except Exception as e:
                print(f"  ! NWS hourly forecast unavailable for {st.icao}: {e}")
                return {}
        return self._memoize(("nws", st.icao), load)

    def _points(self, st: Station) -> dict:
        cache = self.cache_dir / "nws_points.json" if self.cache_dir else None
        data = json.loads(cache.read_text()) if cache and cache.exists() else {}
        if st.icao not in data:
            d = _get(self.s, f"{NWS_URL}/points/{st.lat:.4f},{st.lon:.4f}", headers=self.ua)
            data[st.icao] = {"forecastHourly": d["properties"]["forecastHourly"]}
            if cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(data, indent=1))
        return data[st.icao]

    def _obs_features(self, st: Station, start: datetime, end: datetime) -> list:
        """Observation features between start and end, sliced from one cached 8-day download."""
        def load():
            feats, url = [], f"{NWS_URL}/stations/{st.icao}/observations"
            params = {"start": (datetime.now(UTC) - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for _ in range(10):
                try:
                    d = _get(self.s, url, headers=self.ua, params=params)
                except Exception as e:
                    print(f"  ! NWS observations unavailable for {st.icao}: {e}")
                    break
                page = d.get("features", [])
                feats.extend(page)
                nxt = (d.get("pagination") or {}).get("next")
                if not page or not nxt:
                    break
                url, params = nxt, None
            return feats
        feats = self._memoize(("obs", st.icao), load)
        out = []
        for f in feats:
            t = datetime.fromisoformat(f["properties"]["timestamp"]).astimezone(UTC)
            if start <= t <= end:
                out.append(f)
        return out

    def observations(self, st: Station, start: datetime, end: datetime) -> Series:
        """Observed temps (°F, whole degrees as ASOS reports them) between start and end."""
        out = {}
        for f in self._obs_features(st, start, end):
            p = f["properties"]
            temp = p.get("temperature") or {}
            if temp.get("value") is None or temp.get("qualityControl") in ("X", "Q"):
                continue
            t = datetime.fromisoformat(p["timestamp"]).astimezone(UTC)
            out[t] = c_to_f(temp["value"])
        return out

    def six_hour_extremes(self, st: Station, start: datetime, end: datetime) -> list[tuple]:
        """[(period_start, period_end, max_f, min_f)] from METAR remark groups 1snTTT / 2snTTT.

        Synoptic METARs (near 00/06/12/18Z) report the true max/min of the previous 6 hours
        from the continuous sensor, catching peaks that hourly readings miss.
        """
        out = []
        for f in self._obs_features(st, start, end):
            p = f["properties"]
            hi, lo = parse_six_hour_groups(p.get("rawMessage") or "")
            if hi is None and lo is None:
                continue
            t = datetime.fromisoformat(p["timestamp"]).astimezone(UTC)
            out.append((t - timedelta(hours=6), t, hi, lo))
        return out


def c_to_f(c: float) -> float:
    return float(round(c * 9 / 5 + 32))  # ASOS measures whole °F; METAR stores tenths °C


def parse_six_hour_groups(raw: str) -> tuple[float | None, float | None]:
    if "RMK" not in raw:
        return None, None
    rmk = raw.split("RMK", 1)[1]
    hi = re.search(r"(?<!\S)1([01])(\d{3})(?!\S)", rmk)
    lo = re.search(r"(?<!\S)2([01])(\d{3})(?!\S)", rmk)

    def val(m):
        if not m:
            return None
        c = int(m.group(2)) / 10.0
        return c_to_f(-c if m.group(1) == "1" else c)
    return val(hi), val(lo)


def observed_extreme(wx: "WeatherData", st: Station, start: datetime, end: datetime, kind: str):
    """Best estimate of the extreme observed in [start, end): hourly readings plus exact 6-hour groups.

    Returns (value, exact_time_covered, obs_series) where exact_time_covered says the argmax reading
    falls inside a 6-hour period whose true extreme we know.
    """
    obs = wx.observations(st, start, end)
    if not obs:
        return None, False, obs
    val = extreme(obs, start, end, kind)
    if val is None:
        return None, False, obs
    idx, sign = (2, 1) if kind == "high" else (3, -1)
    six = [g for g in wx.six_hour_extremes(st, start, end)
           if g[0] >= start - timedelta(minutes=10) and g[1] <= end + timedelta(minutes=10) and g[idx] is not None]
    covered = False
    if six:
        exact = max(g[idx] for g in six) if kind == "high" else min(g[idx] for g in six)
        t_val = min(t for t, v in obs.items() if v == val and start <= t < end)
        covered = any(g[0] <= t_val <= g[1] for g in six)
        if sign * (exact - val) >= 0:
            val = exact
    return val, covered, obs


def extreme(series: Series, start: datetime, end: datetime, kind: str, full: bool = False) -> float | None:
    """Max/min of hourly values in [start, end). With full=True, None unless >=90% of hours exist."""
    vals = [v for t, v in series.items() if start <= t < end]
    if not vals or (full and len(vals) < 0.9 * (end - start).total_seconds() / 3600):
        return None
    return max(vals) if kind == "high" else min(vals)
