"""Weather data: provider-independent model, Open-Meteo and Apple WeatherKit providers.

Everything is stored in metric (C, km/h) and converted only when drawn.
Provider "auto" uses WeatherKit when [weatherkit] credentials are configured,
otherwise Open-Meteo (free, no key). WeatherKit needs an Apple Developer
Program membership (Team ID, a WeatherKit-enabled Service ID, and a key).
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

USER_AGENT = "inkdock/1.0"


@dataclass
class Current:
    temp_c: float
    feels_c: float | None
    kind: str
    desc: str
    humidity: float | None  # percent
    wind_kmh: float | None
    is_day: bool = True


@dataclass
class Day:
    day: date
    hi_c: float
    lo_c: float
    kind: str
    desc: str
    pop: float | None = None  # precipitation chance, percent
    sunrise: str | None = None
    sunset: str | None = None


@dataclass
class Weather:
    current: Current
    days: list[Day]
    provider: str
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


# ---- unit helpers -----------------------------------------------------------

def temp(c: float | None, units: str) -> str:
    if c is None:
        return "–"
    return f"{round(c * 9 / 5 + 32)}°" if units == "fahrenheit" else f"{round(c)}°"


def wind(kmh: float | None, units: str) -> str:
    if kmh is None:
        return "–"
    if units == "mph":
        return f"{round(kmh * 0.621371)} mph"
    if units == "ms":
        return f"{round(kmh / 3.6)} m/s"
    return f"{round(kmh)} km/h"


# ---- condition mapping ------------------------------------------------------

_WMO = {
    0: ("clear", "Clear"), 1: ("clear", "Mostly clear"), 2: ("partly", "Partly cloudy"),
    3: ("cloudy", "Overcast"), 45: ("fog", "Fog"), 48: ("fog", "Freezing fog"),
    51: ("drizzle", "Light drizzle"), 53: ("drizzle", "Drizzle"), 55: ("drizzle", "Heavy drizzle"),
    56: ("drizzle", "Freezing drizzle"), 57: ("drizzle", "Freezing drizzle"),
    61: ("rain", "Light rain"), 63: ("rain", "Rain"), 65: ("rain", "Heavy rain"),
    66: ("rain", "Freezing rain"), 67: ("rain", "Freezing rain"),
    71: ("snow", "Light snow"), 73: ("snow", "Snow"), 75: ("snow", "Heavy snow"), 77: ("snow", "Snow grains"),
    80: ("rain", "Showers"), 81: ("rain", "Showers"), 82: ("rain", "Violent showers"),
    85: ("snow", "Snow showers"), 86: ("snow", "Snow showers"),
    95: ("thunder", "Thunderstorm"), 96: ("thunder", "Thunderstorm, hail"), 99: ("thunder", "Thunderstorm, hail"),
}


def wmo(code: int | None) -> tuple[str, str]:
    return _WMO.get(code, ("unknown", "Unknown"))


def _split_camel(s: str) -> str:
    out = ""
    for i, ch in enumerate(s):
        if i and ch.isupper() and not s[i - 1].isupper():
            out += " "
        out += ch
    return out


def weatherkit_kind(code: str | None) -> tuple[str, str]:
    c = (code or "").lower()
    desc = _split_camel(code or "Unknown")
    if any(k in c for k in ("thunder", "storm")):
        return "thunder", desc
    if any(k in c for k in ("snow", "flurr", "blizzard", "sleet", "wintry", "hail")):
        return "snow", desc
    if "drizzle" in c:
        return "drizzle", desc
    if any(k in c for k in ("rain", "shower")):
        return "rain", desc
    if any(k in c for k in ("fog", "haze", "smoke", "smoky")):
        return "fog", desc
    if c in ("mostlycloudy", "cloudy"):
        return "cloudy", desc
    if "partly" in c:
        return "partly", desc
    if c in ("clear", "mostlyclear", "hot", "breezy", "windy", "frigid"):
        return "clear", desc
    return "unknown", desc


# ---- providers --------------------------------------------------------------

def _get_json(url: str, headers: dict | None = None, timeout: int = 20) -> dict:
    from . import net
    return json.loads(net.fetch(url, 8_000_000, timeout, headers={"User-Agent": USER_AGENT, **(headers or {})}))


def fetch_open_meteo(lat: float, lon: float, tz: str) -> Weather:
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": tz or "auto", "forecast_days": 7,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
    })
    j = _get_json(f"https://api.open-meteo.com/v1/forecast?{q}")
    c = j["current"]
    kind, desc = wmo(c.get("weather_code"))
    cur = Current(c["temperature_2m"], c.get("apparent_temperature"), kind, desc,
                  c.get("relative_humidity_2m"), c.get("wind_speed_10m"), bool(c.get("is_day", 1)))
    d = j["daily"]
    days = []
    for i, ds in enumerate(d["time"]):
        k, ds_desc = wmo(d["weather_code"][i])
        days.append(Day(date.fromisoformat(ds), d["temperature_2m_max"][i], d["temperature_2m_min"][i], k, ds_desc,
                        (d.get("precipitation_probability_max") or [None] * 7)[i],
                        d["sunrise"][i][11:16], d["sunset"][i][11:16]))
    return Weather(cur, days, "Open-Meteo")


def _weatherkit_token(team_id: str, service_id: str, key_id: str, key_pem: str) -> str:
    import jwt  # PyJWT (+ cryptography for ES256)
    now = int(time.time())
    return jwt.encode(
        {"iss": team_id, "iat": now, "exp": now + 3000, "sub": service_id},
        key_pem, algorithm="ES256", headers={"kid": key_id, "id": f"{team_id}.{service_id}"})


def fetch_weatherkit(lat: float, lon: float, tz: str, wk: dict) -> Weather:
    with open(wk["key_file"], encoding="utf-8") as fh:
        key = fh.read()
    token = _weatherkit_token(wk["team_id"], wk["service_id"], wk["key_id"], key)
    q = urllib.parse.urlencode({"dataSets": "currentWeather,forecastDaily", "timezone": tz or "UTC", "countryCode": wk.get("country", "US")})
    j = _get_json(f"https://weatherkit.apple.com/api/v1/weather/{wk.get('language', 'en')}/{lat}/{lon}?{q}",
                  {"Authorization": f"Bearer {token}"})
    c = j["currentWeather"]
    kind, desc = weatherkit_kind(c.get("conditionCode"))
    cur = Current(c["temperature"], c.get("temperatureApparent"), kind, desc,
                  (c.get("humidity") or 0) * 100 if c.get("humidity") is not None else None,
                  c.get("windSpeed"), bool(c.get("daylight", True)))
    days = []
    for dd in j["forecastDaily"]["days"][:7]:
        k, ds_desc = weatherkit_kind(dd.get("conditionCode"))
        start = datetime.fromisoformat(dd["forecastStart"].replace("Z", "+00:00"))
        pop = dd.get("precipitationChance")
        days.append(Day(start.date(), dd["temperatureMax"], dd["temperatureMin"], k, ds_desc,
                        pop * 100 if pop is not None else None,
                        (dd.get("sunrise") or "")[11:16] or None, (dd.get("sunset") or "")[11:16] or None))
    return Weather(cur, days, "Apple Weather")


def fetch(cfg: dict) -> Weather:
    loc = cfg["location"]
    lat, lon, tz = float(loc["latitude"]), float(loc["longitude"]), loc.get("timezone", "")
    provider = cfg.get("weather", {}).get("provider", "auto")
    wk = cfg.get("weatherkit", {})
    have_wk = all(wk.get(k) for k in ("team_id", "service_id", "key_id", "key_file"))
    if provider in ("weatherkit", "auto") and have_wk:
        try:
            return fetch_weatherkit(lat, lon, tz, wk)
        except Exception as e:  # fall back rather than leave the panel blank
            if provider == "weatherkit":
                raise
            print(f"WeatherKit failed ({e}); falling back to Open-Meteo", flush=True)
    elif provider == "weatherkit":
        raise RuntimeError("provider=weatherkit but [weatherkit] team_id/service_id/key_id/key_file are not all set")
    return fetch_open_meteo(lat, lon, tz)
