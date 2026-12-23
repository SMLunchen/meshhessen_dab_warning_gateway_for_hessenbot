"""Naming the transmitters of the single frequency network (diagnostics for the interface).

Three things come together here:

* which transmitters identify themselves in the signal (TII: main and sub identifier, see
  ``signalview.tii``),
* a list of the transmitters of the ensemble, kept by the operator in a CSV file - the
  gateway ships none, because no openly licensed list with identifiers is known,
* the position of the antenna.

With the list, an identifier gets a name. With the position as well, every transmitter gets
a distance and a direction, and the paths seen in the impulse response can be assigned to
transmitters: all transmitters of the network send the same signal at the same time, so the
differences in distance show as differences in arrival time.

That assignment is an aid, not a measurement of position: network operators delay single
transmitters on purpose (the list has a column for it), and a reflection is a path without a
transmitter of its own.

Without a list there is still something to go by: towers. The impulse response gives the
differences in distance only, so every path lies somewhere on a ring around the antenna
whose radius is known up to one common amount - the distance of the strongest transmitter.
Once that one transmitter is named (the operator usually knows it, and a click on the map
is enough), each other path is left with the few towers that stand on its ring. Naming it
from the rings alone does not work: tried on the bundled towers, some ten to twenty
different choices explain all paths equally well, and with hills as candidates thousands.
"""

from __future__ import annotations

import bisect
import csv
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .geo import DATA_DIR, direction, distance_km

KM_PER_US = 0.299792458
MATCH_TOLERANCE_KM = 1.5  # two samples of the impulse response plus a rounding of coordinates
COLUMNS = ("main", "sub", "name", "lat", "lon", "erp_kw", "delay_us")
RING_TOLERANCE_KM = 0.75  # how far a tower may stand off a ring and still be offered
CANDIDATE_RANGE_KM = 160.0  # towers further away are not considered
SAME_SITE_KM = 1.2  # towers this close together are one site (a mast field counts once)
NEARBY_KM = 100.0  # transmitter sites offered to choose the strongest one from
NEAR_MISS_KM = 2.5  # a listed transmitter this far off a ring is still named, as possible


@dataclass(frozen=True)
class Transmitter:
    name: str
    lat: float
    lon: float
    main: int | None = None  # TII main identifier (pattern number, 0-69)
    sub: int | None = None  # TII sub identifier (comb number, 1-23)
    erp_kw: float | None = None
    delay_us: float = 0.0  # deliberate delay of this transmitter in the network

    @property
    def code(self) -> str | None:
        return None if self.main is None or self.sub is None else f"{self.main:02d}/{self.sub:02d}"


@dataclass(frozen=True)
class Tower:
    name: str
    lat: float
    lon: float
    elevation_m: int | None
    kind: str  # "sender": named as a transmitter site; "turm": any other tower


@lru_cache(maxsize=1)
def towers() -> tuple[Tower, ...]:
    """Towers and masts of Germany (GeoNames, bundled). Empty if the file is missing."""
    path = DATA_DIR / "towers.tsv"
    if not path.is_file():
        return ()
    found = []
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        name, lat, lon, elevation, kind = line.split("\t")
        found.append(Tower(name, float(lat), float(lon), int(elevation) if elevation else None, kind))
    return tuple(found)


def _number(text: str) -> float | None:
    text = (text or "").strip().replace(",", ".")
    return float(text) if text else None


def load(path: str | Path) -> tuple[list[Transmitter], list[str]]:
    """Read the list. Returns the usable rows and what was wrong with the others.

    CSV with ``;`` or ``,`` and a header line naming the columns ``main``, ``sub``, ``name``,
    ``lat``, ``lon`` and optionally ``erp_kw``, ``delay_us``. Lines starting with ``#`` are
    comments. A missing file is an empty list, not a problem.
    """
    file = Path(path)
    if not file.is_file():
        return [], []
    try:
        numbered = [
            (number, line) for number, line in enumerate(file.read_text(encoding="utf-8-sig").splitlines(), start=1)
            if line.strip() and not line.lstrip().startswith("#")
        ]  # fmt: skip
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"{file.name}: nicht lesbar ({type(exc).__name__})"]
    if not numbered:
        return [], []
    lines = [line for _, line in numbered]
    delimiter = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    reader = csv.DictReader(lines, delimiter=delimiter)
    fields = [(name or "").strip().lower() for name in (reader.fieldnames or [])]
    reader.fieldnames = fields
    missing = [name for name in ("name", "lat", "lon") if name not in fields]
    if missing:
        return [], [f"{file.name}: Spalte fehlt: {', '.join(missing)} (erwartet: {';'.join(COLUMNS)})"]
    found: list[Transmitter] = []
    problems: list[str] = []
    for index, row in enumerate(reader, start=1):
        number = numbered[index][0] if index < len(numbered) else index + 1  # the line in the file as the operator sees it
        try:
            name = (row.get("name") or "").strip()[:80]
            lat, lon = _number(row.get("lat") or ""), _number(row.get("lon") or "")
            main, sub = _number(row.get("main") or ""), _number(row.get("sub") or "")
            if not name or lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("Name, Breite und Länge werden gebraucht")
            if main is not None and not 0 <= main <= 69 or sub is not None and not 0 <= sub <= 23:
                raise ValueError("main 0 bis 69, sub 0 bis 23")
            found.append(Transmitter(
                name, lat, lon, None if main is None else int(main), None if sub is None else int(sub),
                _number(row.get("erp_kw") or ""), _number(row.get("delay_us") or "") or 0.0,
            ))  # fmt: skip
        except (ValueError, TypeError) as exc:
            if len(problems) < 5:
                problems.append(f"{file.name}, Zeile {number}: {exc}")
    return found[:500], problems


def bundled(channel: str | None) -> Path | None:
    """The list of transmitters that ships with the gateway for this channel, if there is one."""
    if not channel or not channel.isalnum():
        return None
    path = DATA_DIR / f"transmitters-{channel.upper()}.csv"
    return path if path.is_file() else None


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a1, a2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(a2)
    x = math.cos(a1) * math.sin(a2) - math.sin(a1) * math.cos(a2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def assign(paths: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Which path of the impulse response belongs to which transmitter.

    ``paths`` have ``delay_km`` against the strongest path, ``candidates`` have ``range_km``
    (distance plus the deliberate delay). Only differences are known, so one shift is sought
    under which as many paths as possible meet a transmitter. One path alone fits any
    transmitter and is not assigned.
    """
    best: tuple[int, float, dict[int, dict[str, Any]]] = (0, 0.0, {})
    for anchor in candidates:
        for start in paths:
            shift = anchor["range_km"] - start["delay_km"]
            taken: set[int] = set()
            found: dict[int, dict[str, Any]] = {}
            total = 0.0
            for index, path in enumerate(paths):
                nearest = min(
                    (c for i, c in enumerate(candidates) if i not in taken),
                    key=lambda c: abs(c["range_km"] - shift - path["delay_km"]),
                    default=None,
                )
                if nearest is None:
                    break
                miss = nearest["range_km"] - shift - path["delay_km"]
                if abs(miss) <= MATCH_TOLERANCE_KM:
                    taken.add(candidates.index(nearest))
                    found[index] = {"name": nearest["name"], "code": nearest.get("code"), "miss_km": round(miss, 1)}
                    total += abs(miss)
            if (len(found), -total) > (best[0], -best[1]):
                best = (len(found), total, found)
    return best[2] if best[0] >= 2 else {}


_pool_cache: dict[Any, list[dict[str, Any]]] = {}


def _pool(location: tuple[float, float], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Everything a path could come from: the listed transmitters and the towers around.

    Sorted by range; one entry per site, a listed transmitter before a tower named as
    transmitter site before any other tower.
    """
    key = (location, tuple((r["name"], r["lat"], r["lon"], r.get("range_km")) for r in rows))
    if key in _pool_cache:
        return _pool_cache[key]
    found = [
        {"name": r["name"], "lat": r["lat"], "lon": r["lon"], "kind": "liste", "code": r.get("code"),
         "distance_km": r["distance_km"], "range_km": r["range_km"]}
        for r in rows if r.get("distance_km") is not None and r["distance_km"] <= CANDIDATE_RANGE_KM
    ]  # fmt: skip
    for tower in towers():
        if abs(tower.lat - location[0]) > 1.6:  # cheap pre-filter: 1.6 degrees of latitude are 178 km
            continue
        km = distance_km(location[0], location[1], tower.lat, tower.lon)
        if km <= CANDIDATE_RANGE_KM:
            found.append({"name": tower.name, "lat": tower.lat, "lon": tower.lon, "kind": tower.kind, "code": None,
                          "distance_km": round(km, 1), "range_km": round(km, 2)})  # fmt: skip
    rank = {"liste": 0, "sender": 1, "turm": 2}
    sites: list[dict[str, Any]] = []
    for entry in sorted(found, key=lambda e: (rank[e["kind"]], e["range_km"])):
        if not any(abs(entry["range_km"] - other["range_km"]) <= SAME_SITE_KM
                   and distance_km(entry["lat"], entry["lon"], other["lat"], other["lon"]) <= SAME_SITE_KM for other in sites):  # fmt: skip
            sites.append(entry)
    sites.sort(key=lambda e: e["range_km"])
    _pool_cache.clear()  # one antenna, one list: no need to keep more than the current one
    _pool_cache[key] = sites
    return sites


def _on_ring(pool: list[dict[str, Any]], ranges: list[float], radius: float) -> list[dict[str, Any]]:
    """Sites that stand on the ring of that radius, the most likely first."""
    lo = bisect.bisect_left(ranges, radius - RING_TOLERANCE_KM)
    hi = bisect.bisect_right(ranges, radius + RING_TOLERANCE_KM)
    rank = {"liste": 0, "sender": 1, "turm": 2}
    hits = sorted(pool[lo:hi], key=lambda e: (rank[e["kind"]], abs(e["range_km"] - radius)))
    return [{**e, "miss_km": round(e["range_km"] - radius, 1)} for e in hits[:4]]


def rings(location: tuple[float, float], anchor: tuple[float, float], paths: list[dict[str, Any]],
          pool: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:  # fmt: skip
    """With the strongest transmitter named: where the other paths can come from.

    ``anchor`` is a point on the map; a site of the pool next to it gives it a name.
    """
    near = min(pool, key=lambda e: distance_km(anchor[0], anchor[1], e["lat"], e["lon"]), default=None)
    if near is not None and distance_km(anchor[0], anchor[1], near["lat"], near["lon"]) <= 1.5:
        named = {"name": near["name"], "lat": near["lat"], "lon": near["lon"], "kind": near["kind"], "distance_km": near["range_km"]}
    else:
        named = {"name": None, "lat": anchor[0], "lon": anchor[1], "kind": None,
                 "distance_km": round(distance_km(location[0], location[1], anchor[0], anchor[1]), 2)}  # fmt: skip
    ranges = [e["range_km"] for e in pool]
    out = []
    for path in paths:
        radius = named["distance_km"] + path["delay_km"]
        out.append({
            "delay_km": path["delay_km"], "radius_km": round(radius, 1),
            # A path that would have to start behind the antenna: this transmitter cannot be the strongest.
            "candidates": _on_ring(pool, ranges, radius) if radius > 0.5 else [],
        })  # fmt: skip
    return named, out


def explanations(paths: list[dict[str, Any]], pool: list[dict[str, Any]]) -> int | None:
    """How many transmitter sites, taken as the strongest, would explain every path.

    The honest measure of what the rings alone can tell: with one, the strongest transmitter
    would be found; usually it is around ten, and then nothing is found. ``None``: too few
    paths to say anything. Only sites known as transmitter sites count, on both sides.
    """
    others = [p["delay_km"] for p in paths if p["delay_km"] != 0.0]
    if len(others) < 2:
        return None
    senders = [e for e in pool if e["kind"] != "turm"]
    ranges = [e["range_km"] for e in senders]
    fitting = 0
    for site in senders:
        for delay in others:
            radius = site["range_km"] + delay
            if radius <= 0.5 or bisect.bisect_right(ranges, radius + RING_TOLERANCE_KM) <= bisect.bisect_left(ranges, radius - RING_TOLERANCE_KM):
                break
        else:
            fitting += 1
    return fitting


def picture(
    location: tuple[float, float] | None,
    table: list[Transmitter],
    tii: dict[str, Any] | None,
    paths: list[dict[str, Any]] | None,
    anchor: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Everything the interface shows about transmitters, from whatever is known."""
    codes = {(code["main"], code["sub"]): code for code in (tii or {}).get("codes", [])}
    shared = {entry["sub"]: entry for entry in (tii or {}).get("shared", [])}
    rows: list[dict[str, Any]] = []
    for t in table:
        row: dict[str, Any] = {
            "name": t.name, "code": t.code, "lat": t.lat, "lon": t.lon, "erp_kw": t.erp_kw, "delay_us": t.delay_us,
            # identified: its identifier is received on its own. possible: the identifier is
            # among those that fit a sub identifier shared by several transmitters.
            "received": "identified" if (t.main, t.sub) in codes
            else "possible" if t.sub in shared and t.main in shared[t.sub]["candidates"] else "no",
            "tii_db": codes[(t.main, t.sub)]["db"] if (t.main, t.sub) in codes else None,
        }  # fmt: skip
        if location is not None:
            km = distance_km(location[0], location[1], t.lat, t.lon)
            bearing = _bearing(location[0], location[1], t.lat, t.lon)
            row.update(distance_km=round(km, 1), bearing_deg=round(bearing),
                       direction=direction(location[0], location[1], t.lat, t.lon),
                       range_km=round(km + t.delay_us * KM_PER_US, 2))  # fmt: skip
        rows.append(row)
    rows.sort(key=lambda r: (r.get("distance_km") is None, r.get("distance_km") or 0.0, r["name"]))
    known = {(t.main, t.sub) for t in table}
    result: dict[str, Any] = {
        "location": None if location is None else {"lat": location[0], "lon": location[1]},
        "transmitters": rows,
        # Identifiers that are received but not in the list: worth looking up and adding.
        "unlisted": [f"{main:02d}/{sub:02d}" for (main, sub) in codes if (main, sub) not in known],
        "paths": {},
        "basis": None,
    }
    if location is not None and paths:
        # One transmitter to start from fixes everything else. The strongest listed one that
        # identifies itself comes first: that is measured. What the viewer named is a guess
        # and counts only as long as nothing is measured - otherwise a click into the map, or
        # a choice a browser still remembers, would move every ring away from the transmitter
        # the gateway has recognised.
        pool = _pool(location, rows)
        strongest = max((r for r in rows if r["received"] == "identified"), key=lambda r: r["tii_db"], default=None)
        if strongest is not None:
            anchor = (strongest["lat"], strongest["lon"])
        named_by_viewer = strongest is None and anchor is not None
        if anchor is not None:
            result["anchor"], result["rings"] = rings(location, anchor, paths, pool)
            result["anchor"]["by"] = "viewer" if named_by_viewer else "tii"
            # A listed transmitter on the ring of a path is that path's transmitter - each
            # transmitter once, the best fit first. A path left over gets the transmitters
            # that miss its ring by a kilometre or two, named as possible: the usual reason
            # is a position of the antenna that is not exact (a town centre is no antenna).
            start = result["anchor"]["distance_km"]
            ranged = [r for r in rows if r.get("range_km") is not None]
            claims = sorted(
                (abs(r["range_km"] - start - path["delay_km"]), index, r["name"])
                for index, path in enumerate(paths) for r in ranged
                if abs(r["range_km"] - start - path["delay_km"]) <= RING_TOLERANCE_KM
            )  # fmt: skip
            by_name = {r["name"]: r for r in ranged}
            taken: set[str] = set()
            for _, index, name in claims:
                if index in result["paths"] or name in taken:
                    continue
                taken.add(name)
                r = by_name[name]
                result["paths"][index] = {"name": name, "code": r["code"], "sure": True,
                                          "miss_km": round(r["range_km"] - start - paths[index]["delay_km"], 1)}  # fmt: skip
            for index, path in enumerate(paths):
                if index in result["paths"]:
                    continue
                radius = start + path["delay_km"]
                near = sorted((r for r in ranged if r["name"] not in taken and abs(r["range_km"] - radius) <= NEAR_MISS_KM),
                              key=lambda r: abs(r["range_km"] - radius))[:2]  # fmt: skip
                if near:
                    # Named in the order of the list, not of the fit: two that fit about
                    # equally well must not swap places from one picture to the next.
                    result["paths"][index] = {"name": " oder ".join(sorted(r["name"] for r in near)), "code": None, "sure": False,
                                              "miss_km": round(near[0]["range_km"] - radius, 1)}  # fmt: skip
            result["basis"] = "anchor" if named_by_viewer else "tii"
        else:
            # Nothing to start from. A common shift under which several paths meet listed
            # transmitters is a hint at best: with two or three paths it is found by chance.
            found = assign(paths, rows) if rows else {}
            if len(found) >= 4:
                result["paths"] = {index: {**match, "sure": False} for index, match in found.items()}
                result["basis"] = "geometry"
            result["explanations"] = explanations(paths, pool)
        # To choose the strongest transmitter from: the known sites around, nearest first.
        result["nearby"] = [
            {"name": e["name"], "lat": e["lat"], "lon": e["lon"], "distance_km": e["distance_km"], "kind": e["kind"]}
            for e in pool if e["kind"] != "turm" and e["distance_km"] <= NEARBY_KM
        ][:40]  # fmt: skip
    return result
