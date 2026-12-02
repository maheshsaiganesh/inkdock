from __future__ import annotations

import copy
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "location": {"name": "Home", "latitude": 0.0, "longitude": 0.0, "timezone": ""},
    "units": {"temperature": "fahrenheit", "wind": "mph", "time_format": "12h"},
    "weather": {"provider": "auto"},
    "weatherkit": {},
    "calendar": {"source": "", "week_start": "monday", "include": [], "exclude": []},
    "pc": {"lhm_url": "http://127.0.0.1:8085/data.json", "sample_seconds": 2, "presentmon": "", "net_unit": "mbps"},
    "prerender": {"enabled": True},
    "bus": {"stops": [], "routes": [], "poll_seconds": 25, "backdrop": True,
            "quiet_start": "00:00", "quiet_end": "05:00", "quiet_poll_seconds": 3600},
    "display": {"landscape_rotation": 90},
    "refresh": {},
    "smart": {"enabled": True, "gpu_threshold": 35, "gpu_start_seconds": 30,
              "game_stop_seconds": 60,
              "show_now_playing": True, "idle_modes": ["calendar", "weather", "bus"],
              "idle_rotation_seconds": 900, "auto_pause_seconds": 900},
    "nowplaying": {"enabled": True, "prefer": ["spotify", "chrome", "msedge"], "show_art": True},
    "server": {"bind": "127.0.0.1", "port": 8443, "token_file": "secrets/token",
               "tls_cert": "", "tls_key": ""},
    "peer": {"enabled": False, "host": "", "port": 8443, "token_file": "secrets/peer-token",
             "cert": "secrets/wired/server.pem", "poll_seconds": 30, "battery_poll_seconds": 60, "stale_seconds": 90},
}


def load(path: str | Path | None = None) -> dict:
    p = Path(path) if path else ROOT / "config.toml"
    user = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    from . import syncdir
    user = syncdir.merge_shared_toml(user)
    cfg = {k: {**v, **user.get(k, {})} for k, v in DEFAULTS.items()}
    for k, v in user.items():
        cfg.setdefault(k, v)
    return sanitise(cfg)


# Expected types of the keys that can arrive from the shared folder (or a hand edit). A value of the wrong type is dropped so the code's
# default applies, instead of raising inside the server or on every Auto request. Ranges are not checked here, only the type.
# "num" = int or float, "strs" = list of strings, "*" = every key of the section.
SHARED_TYPES: dict[str, dict[str, str]] = {
    "location": {"name": "str", "latitude": "num", "longitude": "num", "timezone": "str"},
    "units": {"temperature": "str", "wind": "str", "time_format": "str"},
    "weather": {"provider": "str"},
    "calendar": {"week_start": "str"},
    "display": {"landscape_rotation": "num", "kindle": "str", "panel": "str"},
    "refresh": {"*": "num"},
    "smart": {"enabled": "bool", "show_now_playing": "bool", "idle_modes": "strs", "idle_rotation_seconds": "num",
              "auto_pause_seconds": "num", "auto_poll_seconds": "num", "mac_game_detect": "bool"},
    "bus": {"poll_seconds": "num", "quiet_poll_seconds": "num", "quiet_start": "str", "quiet_end": "str", "routes": "list", "stops": "list",
            "backdrop": "bool", "backdrop_strength": "num"},
    "assignments": {"poll_seconds": "num", "quiet_poll_seconds": "num", "quiet_refresh_seconds": "num", "quiet_start": "str",
                    "quiet_end": "str", "days_ahead": "num", "lookback_hours": "num"},
}
_bad_keys: set[str] = set()


def _type_ok(value, kind: str) -> bool:
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "num":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    if kind == "list":
        return isinstance(value, list)
    if kind == "strs":
        return isinstance(value, list) and all(isinstance(x, str) for x in value)
    return True


def sanitise(cfg: dict) -> dict:
    """Drop shared-config values of the wrong type (logging the key name once, never the value). Edits and returns `cfg`."""
    for sec, keys in SHARED_TYPES.items():
        section = cfg.get(sec)
        if not isinstance(section, dict):
            continue
        for key in list(section):
            kind = keys.get(key, keys.get("*"))
            if kind and not _type_ok(section[key], kind):
                if key in DEFAULTS.get(sec, {}):
                    section[key] = copy.deepcopy(DEFAULTS[sec][key])
                else:
                    del section[key]
                if f"{sec}.{key}" not in _bad_keys:
                    _bad_keys.add(f"{sec}.{key}")
                    print(f"config: {sec}.{key} has the wrong type (expected {kind}); using the default", file=sys.stderr, flush=True)
    return cfg


def resolve(path: str) -> Path:
    """Relative paths in the config are relative to the project root."""
    p = Path(path).expanduser()
    return p if p.is_absolute() else ROOT / p


_bad_zones: set[str] = set()


def zone(cfg: dict):
    """The configured timezone. A name that does not exist (it can arrive from the shared folder) falls back to local time, logged once,
    so one typo cannot stop every render."""
    name = cfg.get("location", {}).get("timezone")
    if name:
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError, TypeError):
            if str(name) not in _bad_zones:
                _bad_zones.add(str(name))
                print(f"config: unknown timezone {name!r}; using this computer's local time", file=sys.stderr, flush=True)
    return datetime.now().astimezone().tzinfo
