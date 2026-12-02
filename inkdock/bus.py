"""Live campus bus data from a public, keyless JSON API: <api>/routes/<code> (stops, route polylines) and
<api>/routes/<code>/vehicles (position, heading, per-stop predictions).

The endpoint is unofficial and documents no rate limit, so this module is deliberately gentle: route geometry (stops, polylines)
is static and cached for hours, vehicles are fetched only when the hub asks (it asks only while a Kindle requests the bus view),
and a failed round never discards the last good snapshot, it just ages (the view shows how old the numbers are).
"""
from __future__ import annotations

import json
import math
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

# The API base URL is your own choice, so it lives in config.toml (`[bus] api`), never in the repository.
DEFAULT_API = ""
GEOMETRY_TTL = 12 * 3600      # stops and route shapes change a few times a year
STALE_AFTER = 90              # seconds: a snapshot older than this is labelled as old
DEAD_AFTER = 300              # seconds: arrival times older than this are no longer worth showing
TIMEOUT = 8


@dataclass
class Stop:
    id: str
    name: str
    lat: float
    lon: float


@dataclass
class Route:
    code: str
    stops: list[Stop] = field(default_factory=list)
    paths: list[list[tuple[float, float]]] = field(default_factory=list)   # (lat, lon) polylines, one per direction pattern
    pattern_ids: list[str] = field(default_factory=list)                   # parallel to `paths`


@dataclass
class Vehicle:
    id: str
    route: str
    lat: float
    lon: float
    heading: float
    speed: float
    destination: str
    pattern: str = ""


@dataclass
class Arrival:
    route: str
    destination: str
    seconds: int            # at the moment the snapshot was fetched
    countdown: str          # the API's own label: "DUE" or minutes
    vehicle: str = ""
    pattern: str = ""       # the route pattern (direction of travel) the bus is running

    def minutes(self, age: float = 0.0) -> int:
        """Whole minutes still to go, corrected for how old the snapshot is."""
        left = self.seconds - max(0.0, age)
        return max(0, int(math.ceil(left / 60.0 - 0.5)))   # rounds like the API's own countdown

    def label(self, age: float = 0.0) -> tuple[str, str]:
        """(big text, unit) for a result row: ('DUE', ''), ('4', 'min')."""
        if age < 20 and self.countdown:
            if self.countdown.upper() == "DUE":
                return "DUE", ""
            if self.countdown.isdigit():
                return self.countdown, "min"
        m = self.minutes(age)
        return ("DUE", "") if m <= 0 else (str(m), "min")


@dataclass
class BusData:
    routes: dict[str, Route]
    vehicles: list[Vehicle]
    arrivals: dict[str, list[Arrival]]      # stop id -> soonest first
    fetched_at: float                        # time.time() of the last round that returned vehicles
    failed: list[str] = field(default_factory=list)   # route codes that errored in the last round
    error: str = ""                          # set when the latest round failed completely
    synthetic: bool = False                  # mock data: made-up coordinates, so no street-map backdrop

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.fetched_at)

    @property
    def running(self) -> bool:
        return bool(self.vehicles)


# ------------------------------------------------------------------ decoding

def decode_polyline(s: str) -> list[tuple[float, float]]:
    """Google 'encoded polyline' (precision 5) -> [(lat, lon)]."""
    out: list[tuple[float, float]] = []
    i, lat, lon = 0, 0, 0
    while i < len(s):
        for axis in (0, 1):
            shift = result = 0
            while True:
                if i >= len(s):
                    return out
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if axis == 0:
                lat += delta
            else:
                lon += delta
        out.append((lat / 1e5, lon / 1e5))
    return out


def _get(url: str) -> dict:
    from . import net
    doc = json.loads(net.fetch(url, 8_000_000, TIMEOUT, headers={"User-Agent": "inkdock/1 (personal e-ink dashboard)", "Accept": "application/json"}))
    if doc.get("status") != "success":
        raise ValueError(f"API status {doc.get('status')!r}")
    return doc.get("data") or {}


def parse_route(code: str, data: dict) -> Route:
    stops = [Stop(str(s["id"]), str(s.get("name", "")).strip(), float(s["latitude"]), float(s["longitude"]))
             for s in data.get("stops", []) if "latitude" in s and "longitude" in s]
    paths, ids = [], []
    for x in data.get("patterns", []):
        pts = decode_polyline(x.get("encodedPolyline", ""))
        if len(pts) > 1:
            paths.append(pts)
            ids.append(str(x.get("id", "")))
    return Route(code, stops, paths, ids)


def parse_vehicles(code: str, data: dict, want_stops: set[str] | None = None) -> tuple[list[Vehicle], dict[str, list[Arrival]]]:
    vehicles: list[Vehicle] = []
    arrivals: dict[str, list[Arrival]] = {}
    for v in data.get("vehicles", []):
        try:
            lat, lon = float(v["latitude"]), float(v["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        vid = str(v.get("id") or v.get("vehicleId") or "")
        vehicles.append(Vehicle(vid, str(v.get("routeCode") or code), lat, lon, float(v.get("heading") or 0),
                                float(v.get("speed") or 0), str(v.get("destination") or "").strip(), str(v.get("patternId") or "")))
        seen: set[str] = set()
        for p in v.get("predictions") or []:
            sid = str(p.get("stopId"))
            if (want_stops is not None and sid not in want_stops) or sid in seen:
                continue
            seen.add(sid)   # a bus can list a stop twice on a loop: the first prediction is the next one
            try:
                secs = int(p.get("timeToArrivalInSeconds"))
            except (TypeError, ValueError):
                continue
            arrivals.setdefault(sid, []).append(
                Arrival(str(p.get("routeCode") or code), str(p.get("destination") or "").strip(), secs,
                        str(p.get("predictionCountdown") or ""), vid, str(v.get("patternId") or "")))
    return vehicles, arrivals


class BusClient:
    """Holds the cached geometry and the latest snapshot. `refresh()` is safe to call from the hub's single-flight thread."""

    def __init__(self, routes: list[str], stops: list[str] | None = None, api: str = DEFAULT_API) -> None:
        """`stops` is only your own stops; predictions are kept for EVERY stop on the drawn routes (a tapped stop
        needs them) since the vehicle responses carry them all anyway."""
        self.codes = [r.upper() for r in routes]
        self.stops = [str(s) for s in (stops or [])]
        self.api = api.rstrip("/")
        self.geometry: dict[str, Route] = {}
        self.geometry_at = 0.0
        self.data: BusData | None = None

    def _load_geometry(self) -> None:
        if self.geometry and time.time() - self.geometry_at < GEOMETRY_TTL:
            return
        got: dict[str, Route] = {}
        fresh = 0
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {c: ex.submit(_get, f"{self.api}/routes/{c}") for c in self.codes}
            for c, f in futs.items():
                try:
                    got[c] = parse_route(c, f.result())
                    fresh += 1
                except Exception:
                    if c in self.geometry:
                        got[c] = self.geometry[c]     # keep the old shape rather than drawing nothing
        if got:
            self.geometry = {**self.geometry, **got}
            # A route that failed is asked for again in 5 minutes, not after the full 12 hours: it would otherwise stay missing from the map.
            self.geometry_at = time.time() if fresh == len(self.codes) else time.time() - GEOMETRY_TTL + 300

    def refresh(self) -> BusData:
        """One polling round. Raises nothing: failures are recorded on (and age) the previous snapshot."""
        prev = self.data
        try:
            self._load_geometry()
        except Exception:
            pass
        want = None
        vehicles: list[Vehicle] = []
        arrivals: dict[str, list[Arrival]] = {}
        failed: list[str] = []
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {c: ex.submit(_get, f"{self.api}/routes/{c}/vehicles") for c in self.codes}
            for c, f in futs.items():
                try:
                    vs, arr = parse_vehicles(c, f.result(), want)
                except Exception:
                    failed.append(c)
                    continue
                vehicles += vs
                for sid, items in arr.items():
                    arrivals.setdefault(sid, []).extend(items)
        if prev is not None and failed and len(failed) < len(self.codes) and prev.age < STALE_AFTER:
            # One route erroring must only age ITS numbers, not wipe them: carry its last buses and arrivals over (times counted down).
            for c in failed:
                vehicles += [v for v in prev.vehicles if v.route == c]
                for sid, items in prev.arrivals.items():
                    arrivals.setdefault(sid, []).extend(
                        replace(a, seconds=max(0, int(a.seconds - prev.age)), countdown="") for a in items if a.route == c)
        for items in arrivals.values():
            items.sort(key=lambda a: a.seconds)
        if failed and len(failed) == len(self.codes):
            err = "bus data unavailable"
            if prev is not None:
                prev.error, prev.failed = err, failed
                self.data = prev
            else:
                self.data = BusData(dict(self.geometry), [], {}, 0.0, failed, err)
            return self.data
        self.data = BusData(dict(self.geometry), vehicles, arrivals, time.time(), failed)
        return self.data


# ------------------------------------------------------------------ stops: direction and grouping

def _local(lat: float, lon: float, lat0: float) -> tuple[float, float]:
    return lon * 111320.0 * math.cos(math.radians(lat0)), lat * 111320.0


HEADING_SPAN = 60.0   # metres of route either side of a stop that its direction is measured over


def _probe(path: list[tuple[float, float]], lat: float, lon: float, span: float = HEADING_SPAN) -> tuple[float, float, float] | None:
    """(distance m, side, heading) of a route pattern at the point nearest (lat, lon). The heading is the chord from `span` metres
    before that point to `span` metres after it: the line of a single polyline segment next to a stop is far too jumpy (it is
    often a few metres long, at a corner). side < 0 means the stop lies to the RIGHT of the direction of travel."""
    pts = [_local(a, o, lat) for a, o in path]
    if len(pts) < 2:
        return None
    px, py = _local(lat, lon, lat)
    cum = [0.0]
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(x2 - x1, y2 - y1))
    best = None
    for i, ((ax, ay), (bx, by)) in enumerate(zip(pts, pts[1:])):
        dx, dy = bx - ax, by - ay
        seg = dx * dx + dy * dy
        if seg == 0:
            continue
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg))
        d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
        if best is None or d < best[0]:
            best = (d, i, t, dx, dy, ax, ay)
    if best is None:
        return None
    d, i, t, dx, dy, ax, ay = best
    s0 = cum[i] + t * math.hypot(dx, dy)

    def at(sv: float) -> tuple[float, float]:
        sv = max(0.0, min(cum[-1], sv))
        j = len(cum) - 2
        for k in range(len(cum) - 1):
            if cum[k + 1] >= sv:
                j = k
                break
        seglen = cum[j + 1] - cum[j]
        u = 0.0 if seglen == 0 else (sv - cum[j]) / seglen
        return pts[j][0] + (pts[j + 1][0] - pts[j][0]) * u, pts[j][1] + (pts[j + 1][1] - pts[j][1]) * u

    (x1, y1), (x2, y2) = at(s0 - span), at(s0 + span)
    heading = (math.degrees(math.atan2(x2 - x1, y2 - y1)) + 360.0) % 360.0
    return d, dx * (py - ay) - dy * (px - ax), heading


def _pick_pattern(cands: list[tuple[float, float, float]]) -> float | None:
    """Of the patterns running past a stop, the one it serves: stops sit ON the line of their own direction's pattern (distance
    ~0) and a few metres off the opposite direction's, so the nearest pattern is the right one. When the two directions share one line
    (a two-way street drawn once) they tie, and the side decides: traffic keeps RIGHT, so the stop lies to the right of the direction
    it serves (side < 0). A stop on the line itself (under half a metre) carries no side evidence and keeps the first nearest pattern."""
    if not cands:
        return None
    best = min(c[0] for c in cands)
    if best > 0.5:
        near = [c for c in cands if c[0] - best <= 2.0]
        right = [c for c in near if c[1] < 0]
        if right and len(right) < len(near):
            return min(right, key=lambda c: c[0])[2]
    return min(cands, key=lambda c: c[0])[2]


def _is_loop(name: str, cands: list[tuple[float, float, float]]) -> bool:
    """A loop or turnaround (a parking-lot loop, a transit hub): the route runs through the stop in two different directions, so
    it has no single direction of travel and gets no arrow. Seen either by name, or by two patterns that both pass exactly
    through the stop on clearly different headings (an ordinary stop has only its own direction's pattern right on it)."""
    if "loop" in name.lower():
        return True
    on = [c[2] for c in cands if c[0] <= 3.0]
    return any(50.0 < _angle_gap(a, b) < 150.0 for i, a in enumerate(on) for b in on[i + 1:])   # (~180 = just two directions on one line)


def bearing_at(route: Route, pattern: str, lat: float, lon: float, max_m: float = 60.0) -> float | None:
    """Direction of travel (degrees clockwise from north) of `route` at a stop, for the pattern the bus is running (any pattern
    when that one is unknown). None when the stop is not near the line."""
    paths = [p for p, i in zip(route.paths, route.pattern_ids) if i == pattern] or route.paths
    probes = [x for x in (_probe(p, lat, lon) for p in paths) if x and x[0] <= max_m]
    return _pick_pattern(probes)


def snap8(bearing: float) -> float:
    """Round to the nearest of the eight compass points (N, NE, E ...): all that is needed to read a direction at a glance."""
    return (round((bearing % 360.0) / 45.0) % 8) * 45.0


NAME_HEADINGS = (("northbound", 0.0), ("eastbound", 90.0), ("southbound", 180.0), ("westbound", 270.0))


def name_heading(name: str) -> float | None:
    """'Example Arena (Westbound)' says outright which way its buses travel."""
    low = name.lower()
    return next((deg for word, deg in NAME_HEADINGS if word in low), None)


def plain_name(name: str) -> str:
    """'Example Arena (Westbound)' -> 'Example Arena': the direction is shown as "heading west" and an arrow instead."""
    low = name.lower()
    for word, _ in NAME_HEADINGS:
        i = low.rfind("(" + word)
        if i > 0 and low.rstrip().endswith(")"):
            return name[:i].strip()
    return name.strip()


def _angle_gap(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def stop_headings(data: "BusData", codes: list[str]) -> dict[str, list[float]]:
    """Directions of travel of the buses that serve each stop: a direction word in the name wins; otherwise, for every route
    stopping there, the heading of the route's pattern that runs closest to the stop (so the opposite side of the street is not
    mistaken for it). Routes heading within 75 degrees of each other count as one direction (their mean). Cached on the snapshot."""
    key = tuple(sorted(codes))
    cache = getattr(data, "_headings", None)
    if not isinstance(cache, dict):
        cache = data._headings = {}        # type: ignore[attr-defined]  (one answer per set of routes: the map and the panels ask differently)
    if key in cache:
        return cache[key]
    out: dict[str, list[float]] = {}
    seen: dict[str, Stop] = {}
    for c in codes:
        for s in (data.routes[c].stops if c in data.routes else []):
            seen.setdefault(s.id, s)
    for sid, st in seen.items():
        hint = name_heading(st.name)
        found: list[float] = [hint] if hint is not None else []   # (a name's own direction is already a compass point)
        if hint is None:
            cands: list[float] = []
            probes_all: list[tuple[float, float, float]] = []
            for c in codes:
                r = data.routes.get(c)
                if not r or all(x.id != sid for x in r.stops):
                    continue
                probes = [x for x in (_probe(p, st.lat, st.lon) for p in r.paths) if x and x[0] <= 40.0]
                probes_all += probes
                b = _pick_pattern(probes)
                if b is not None:
                    cands.append(b)
            if _is_loop(st.name, probes_all):
                cands = []   # no single direction of travel: no arrow
            groups: list[list[float]] = []
            for b in cands:   # routes that run roughly the same way count once; opposite directions stay separate
                for g in groups:
                    if _angle_gap(b, _mean_angle(g)) <= 75.0:
                        g.append(b)
                        break
                else:
                    groups.append([b])
            found = [_mean_angle(g) for g in groups]
        found = sorted({snap8(f) for f in found})
        out[sid] = found
    cache[key] = out
    return out


def _mean_angle(angles: list[float]) -> float:
    x = sum(math.sin(math.radians(a)) for a in angles)
    y = sum(math.cos(math.radians(a)) for a in angles)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


COMPASS = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]


def compass(bearing: float) -> str:
    return COMPASS[int(((bearing % 360) + 22.5) // 45) % 8]


@dataclass
class Cluster:
    stops: list[Stop]
    lat: float
    lon: float

    @property
    def key(self) -> str:
        return "+".join(sorted(s.id for s in self.stops))

    @property
    def name(self) -> str:
        base = lambda n: n.split("(")[0].strip()   # noqa: E731  "West Gate (Westbound)" -> "West Gate"
        names = [base(s.name) for s in self.stops]
        return max(set(names), key=names.count)


def clusters(routes: dict[str, Route], codes: list[str], radius_m: float = 110.0) -> list[Cluster]:
    """Stops of the drawn routes, with stops within `radius_m` of each other treated as one unit (a fingertip cannot tell
    two stops 60 m apart on a map; the opposite sides of a street, or a stop and its twin, belong together)."""
    uniq: dict[str, Stop] = {}
    for c in codes:
        for s in (routes[c].stops if c in routes else []):
            uniq.setdefault(s.id, s)
    stops = list(uniq.values())
    parent = list(range(len(stops)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(stops):
        ax, ay = _local(a.lat, a.lon, a.lat)
        for j in range(i + 1, len(stops)):
            b = stops[j]
            bx, by = _local(b.lat, b.lon, a.lat)
            if math.hypot(ax - bx, ay - by) <= radius_m:
                parent[find(i)] = find(j)
    groups: dict[int, list[Stop]] = {}
    for i, s in enumerate(stops):
        groups.setdefault(find(i), []).append(s)
    return [Cluster(g, sum(s.lat for s in g) / len(g), sum(s.lon for s in g) / len(g)) for g in groups.values()]
