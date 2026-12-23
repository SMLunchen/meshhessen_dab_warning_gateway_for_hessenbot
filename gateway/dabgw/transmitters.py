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
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .geo import direction, distance_km

KM_PER_US = 0.299792458
MATCH_TOLERANCE_KM = 1.5  # two samples of the impulse response plus a rounding of coordinates
COLUMNS = ("main", "sub", "name", "lat", "lon", "erp_kw", "delay_us")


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


def picture(
    location: tuple[float, float] | None,
    table: list[Transmitter],
    tii: dict[str, Any] | None,
    paths: list[dict[str, Any]] | None,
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
    if location is not None and paths and rows:
        # By travel time, over all transmitters of the list: the identification shows only
        # the strongest ones, the impulse response also the weak.
        result["paths"] = assign(paths, rows)
        heard = {r["name"] for r in rows if r["received"] != "no"}
        if result["paths"]:
            # "tii": at least one assigned transmitter also identifies itself - the shift
            # between measured and expected travel times is then anchored, not merely fitted.
            result["basis"] = "tii" if any(m["name"] in heard for m in result["paths"].values()) else "geometry"
    return result
