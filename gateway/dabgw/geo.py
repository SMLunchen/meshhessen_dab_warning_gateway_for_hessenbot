"""Location codes in plain language, fully offline.

A DAB location code names a rectangle on the globe. An operator wants to read
"Raum Kassel (Hessen), etwa 1,3 x 2 km" instead of ``Z1:87BDAB``. This module
derives that from the cells and a bundled list of places (GeoNames).

The result is a reading aid for the operator. It is derived from the centre of
the cells and a list of place coordinates, it is not an official area name and
it is never sent to the bot as part of the warning.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .fic.location import Cell, LocationCodeError, cells, parse_code

DATA_DIR = Path(__file__).resolve().parent / "geodata"
KM_PER_DEG_LAT = 110.574
_GRID = 0.5  # degrees per index bucket
_DIRECTIONS = ("nördlich", "nordöstlich", "östlich", "südöstlich", "südlich", "südwestlich", "westlich", "nordwestlich")


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float
    country: str
    state: str
    population: int
    key: str

    def to_json(self) -> dict:
        return {"name": self.name, "lat": self.lat, "lon": self.lon, "country": self.country,
                "state": self.state or None, "population": self.population}  # fmt: skip


def normalise(text: str) -> str:
    """Comparison key: case, accents, umlauts and punctuation do not matter."""
    text = text.casefold().replace("ß", "ss")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance; exact enough for 'how far is the next town'."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def direction(from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> str:
    """Compass direction of the second point as seen from the first, in German."""
    dx = (to_lon - from_lon) * math.cos(math.radians((from_lat + to_lat) / 2))
    dy = to_lat - from_lat
    bearing = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    return _DIRECTIONS[int((bearing + 22.5) // 45) % 8]


def _reach_km(population: int) -> float:
    """Rough radius within which a position is said to be 'in the area of' a place."""
    return max(1.5, min(30.0, 0.6 * math.sqrt(max(population, 0) / 1000.0)))


class Gazetteer:
    def __init__(self, places: list[Place], country_names: dict[str, str] | None = None) -> None:
        self.places = places  # sorted by population, largest first
        self.country_names = country_names or {}
        self._grid: dict[tuple[int, int], list[Place]] = {}
        for place in places:
            self._grid.setdefault(self._bucket(place.lat, place.lon), []).append(place)

    @staticmethod
    def _bucket(lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / _GRID), math.floor(lon / _GRID)

    @classmethod
    def load(cls, directory: Path | None = None) -> "Gazetteer":
        directory = directory or DATA_DIR
        places: list[Place] = []
        path = directory / "places.tsv"
        if path.is_file():
            with path.open(encoding="utf-8") as handle:
                next(handle, None)
                for line in handle:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) != 6:
                        continue
                    try:
                        places.append(Place(parts[0], float(parts[1]), float(parts[2]), parts[3], parts[4],
                                            int(parts[5]), normalise(parts[0])))  # fmt: skip
                    except ValueError:
                        continue
        names: dict[str, str] = {}
        basemap = directory / "basemap.json"
        if basemap.is_file():
            names = json.loads(basemap.read_text(encoding="utf-8")).get("country_names", {})
        places.sort(key=lambda p: -p.population)
        return cls(places, names)

    def country(self, code: str) -> str:
        return self.country_names.get(code, code)

    # ---------------------------------------------------------------- lookups

    def within(self, lat_s: float, lon_w: float, lat_n: float, lon_e: float, limit: int = 2000) -> list[Place]:
        """Places inside a rectangle, largest first."""
        if lat_n - lat_s > 40 or lon_e - lon_w > 80:  # a continent: scanning the list is cheaper
            found = [p for p in self.places if lat_s <= p.lat <= lat_n and lon_w <= p.lon <= lon_e]
            return found[:limit]
        found = []
        for by in range(math.floor(lat_s / _GRID), math.floor(lat_n / _GRID) + 1):
            for bx in range(math.floor(lon_w / _GRID), math.floor(lon_e / _GRID) + 1):
                for place in self._grid.get((by, bx), ()):
                    if lat_s <= place.lat <= lat_n and lon_w <= place.lon <= lon_e:
                        found.append(place)
        found.sort(key=lambda p: -p.population)
        return found[:limit]

    def around(self, lat: float, lon: float, radius_km: float) -> list[tuple[float, Place]]:
        dlat = radius_km / KM_PER_DEG_LAT
        dlon = radius_km / (111.32 * max(0.05, math.cos(math.radians(lat))))
        out = []
        for place in self.within(lat - dlat, lon - dlon, lat + dlat, lon + dlon, limit=100000):
            d = distance_km(lat, lon, place.lat, place.lon)
            if d <= radius_km:
                out.append((d, place))
        out.sort(key=lambda item: item[0])
        return out

    def reference(self, lat: float, lon: float) -> tuple[Place, float, bool] | None:
        """The place a position is best described by: (place, distance, within its area)."""
        candidates = self.around(lat, lon, 60.0)
        if candidates:
            d, place = min(candidates, key=lambda item: item[0] / _reach_km(item[1].population))
            return place, d, d <= _reach_km(place.population)
        # Open country or sea: name the nearest larger town, however far away it is.
        for radius in (200.0, 600.0, 2000.0):
            far = [(d, p) for d, p in self.around(lat, lon, radius) if p.population >= 50000]
            if far:
                d, place = far[0]
                return place, d, False
        return None

    def search(self, query: str, limit: int = 8) -> list[Place]:
        wanted = normalise(query)
        if len(wanted) < 2:
            return []
        variants = [wanted]
        folded = wanted.replace("ae", "a").replace("oe", "o").replace("ue", "u")
        if folded != wanted:
            variants.append(folded)
        for key in variants:
            tiers: tuple[list[Place], list[Place], list[Place]] = ([], [], [])
            for place in self.places:
                if place.key == key:
                    tiers[0].append(place)
                elif place.key.startswith(key):
                    tiers[1].append(place)
                elif f" {key}" in place.key:
                    tiers[2].append(place)
            found = tiers[0] + tiers[1] + tiers[2]
            if found:
                return found[:limit]
        return []


@lru_cache(maxsize=1)
def default_gazetteer() -> Gazetteer:
    return Gazetteer.load()


@lru_cache(maxsize=1)
def basemap_bytes() -> bytes | None:
    path = DATA_DIR / "basemap.json"
    return path.read_bytes() if path.is_file() else None


# --------------------------------------------------------------------------- description


def _suffix(places: list[Place], gazetteer: Gazetteer) -> str:
    """'(Hessen)' for German places, '(Frankreich)' for places abroad."""
    labels: list[str] = []
    for place in places:
        label = place.state if place.country == "DE" and place.state else gazetteer.country(place.country)
        if label and label not in labels:
            labels.append(label)
    if not labels:
        return ""
    return f" ({', '.join(labels[:3])}{' u. a.' if len(labels) > 3 else ''})"


def _region_distance_km(lat: float, lon: float, rings: list[list[tuple[float, float]]]) -> float | None:
    """Distance from a point to the outline of the region (0 is not detected here)."""
    if not rings:
        return None
    kx = 111.32 * math.cos(math.radians(lat))
    best = math.inf
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            ax, ay = (x1 - lon) * kx, (y1 - lat) * KM_PER_DEG_LAT
            bx, by = (x2 - lon) * kx, (y2 - lat) * KM_PER_DEG_LAT
            dx, dy = bx - ax, by - ay
            length2 = dx * dx + dy * dy
            t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
            best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def describe_cells(area: list[Cell], gazetteer: Gazetteer | None = None) -> dict | None:
    """Plain-language description of a set of cells, or ``None`` without cells."""
    if not area:
        return None
    gazetteer = gazetteer or default_gazetteer()
    lat_s, lat_n = min(c.lat_s for c in area), max(c.lat_n for c in area)
    lon_w, lon_e = min(c.lon_w for c in area), max(c.lon_e for c in area)
    lat_c, lon_c = (lat_s + lat_n) / 2, (lon_w + lon_e) / 2
    width_km = (lon_e - lon_w) * 111.32 * math.cos(math.radians(lat_c))
    height_km = (lat_n - lat_s) * KM_PER_DEG_LAT
    area_km2 = sum(
        (c.lon_e - c.lon_w) * 111.32 * math.cos(math.radians((c.lat_s + c.lat_n) / 2)) * (c.lat_n - c.lat_s) * KM_PER_DEG_LAT
        for c in area
    )
    result: dict = {
        "label": None,
        "detail": None,
        "places": [],
        "places_total": 0,
        "center": {"lat": round(lat_c, 5), "lon": round(lon_c, 5)},
        "bbox": {"lat_s": lat_s, "lon_w": lon_w, "lat_n": lat_n, "lon_e": lon_e},
        "width_km": round(width_km, 2),
        "height_km": round(height_km, 2),
        "area_km2": round(area_km2, 2),
        "cells": len(area),
        "basis": "Ortsangabe aus Zellmitte und Ortsliste abgeleitet (GeoNames); keine amtliche Gebietsbezeichnung",
    }
    if width_km > 3000 or height_km > 3000:
        result["label"] = "sehr großes Gebiet"
        result["detail"] = "Das signalisierte Gebiet umfasst mehrere Länder oder eine ganze Zone."
        return result

    inside = [
        p for p in gazetteer.within(lat_s, lon_w, lat_n, lon_e, limit=5000)
        if any(c.lat_s <= p.lat <= c.lat_n and c.lon_w <= p.lon <= c.lon_e for c in area)
    ]  # fmt: skip
    if inside:
        shown = inside[:3]
        names = ", ".join(p.name for p in shown)
        more = len(inside) - len(shown)
        if more == 1:
            names += " und 1 weiterer Ort"
        elif more > 1:
            names += f" und {more} weitere Orte"
        result["label"] = names + _suffix(inside[:40], gazetteer)
        result["places"] = [p.to_json() for p in inside[:12]]
        result["places_total"] = len(inside)
        result["detail"] = "Orte, deren Ortsmitte im signalisierten Gebiet liegt."
        return result

    reference = gazetteer.reference(lat_c, lon_c)
    if reference is None:
        return result
    place, d, close = reference
    where = _suffix([place], gazetteer)
    if close:
        result["label"] = f"Raum {place.name}{where}"
        result["detail"] = (
            f"Die Gebietsmitte liegt {_km(d)} {direction(place.lat, place.lon, lat_c, lon_c)} der Ortsmitte von {place.name}."
            if d >= 0.5 else f"Die Gebietsmitte liegt in der Ortsmitte von {place.name}."
        )  # fmt: skip
    else:
        result["label"] = f"{_km(d)} {direction(place.lat, place.lon, lat_c, lon_c)} von {place.name}{where}"
        result["detail"] = "Im signalisierten Gebiet liegt keine Ortsmitte aus der Ortsliste."
    result["places"] = [{**place.to_json(), "distance_km": round(d, 1)}]
    result["places_total"] = 1
    return result


def _km(value: float) -> str:
    if value < 10:
        return f"{value:.1f}".replace(".", ",") + " km"
    return f"{round(value):d} km"


@lru_cache(maxsize=1024)
def _describe_cached(codes: tuple[str, ...]) -> str | None:
    area: list[Cell] = []
    for code in codes:
        try:
            zone, digits = parse_code(code)
            area.extend(cells(zone, digits))
        except LocationCodeError:
            continue
    described = describe_cells(area)
    return json.dumps(described) if described else None


def describe_codes(codes: list[str] | tuple[str, ...], region_rings: list | None = None, relevance: str | None = None) -> dict | None:
    """Description of the area a list of ``Zn:XXXX`` codes addresses."""
    cached = _describe_cached(tuple(codes))
    if cached is None:
        return None
    described = json.loads(cached)
    if region_rings is not None and relevance == "outside":
        d = _region_distance_km(described["center"]["lat"], described["center"]["lon"], region_rings)
        described["region_distance_km"] = round(d) if d is not None else None
    return described
