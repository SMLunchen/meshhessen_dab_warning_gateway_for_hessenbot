#!/usr/bin/env python3
"""Build the offline geodata that ships inside the gateway image.

The gateway never loads maps or place names from the network. Everything the
map view and the plain-language area description need is generated once by this
script and committed under ``gateway/dabgw/geodata/``:

  basemap.json   country and German state outlines (Natural Earth, public domain);
                 shown when no map tiles are available
  hessen.geojson default region of interest (Natural Earth 1:10m, public domain)
  places.tsv     place names with coordinates (GeoNames, CC BY 4.0)
  towers.tsv     towers and masts in Germany (GeoNames, CC BY 4.0): candidates when the
                 paths of the single frequency network are assigned to transmitters

Inputs (download them into one directory, they are not part of the repository):

  ne_10m_admin_0_countries.geojson         https://github.com/nvkelso/natural-earth-vector (geojson/)
  ne_50m_admin_0_countries.geojson
  ne_10m_admin_1_states_provinces.geojson
  cities1000.zip, cities15000.zip          https://download.geonames.org/export/dump/
  DE.zip                                   same place; optional, towers.tsv is skipped without it

Usage:  python tools/build_geodata.py <input-dir> [output-dir]

Only the standard library is used. The result is deterministic for the same inputs.
"""

from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from pathlib import Path

# Window in which smaller places are listed, and the one in which outlines keep their detail.
EUROPE = (-25.0, 33.0, 45.0, 72.0)  # west, south, east, north
DETAIL = (-12.0, 35.0, 32.0, 62.0)

# GeoNames lists a few places under their English name. The interface is German.
GERMAN_NAMES = {
    "Munich": "München", "Cologne": "Köln", "Nuremberg": "Nürnberg", "Hanover": "Hannover",
    "Brunswick": "Braunschweig", "Vienna": "Wien", "Prague": "Prag", "Warsaw": "Warschau",
    "Brussels": "Brüssel", "Copenhagen": "Kopenhagen", "Milan": "Mailand", "Rome": "Rom",
    "Geneva": "Genf", "Zurich": "Zürich", "Zürich": "Zürich", "Strasbourg": "Straßburg",
    "Moscow": "Moskau", "Lisbon": "Lissabon", "Athens": "Athen", "Venice": "Venedig",
    "Naples": "Neapel", "Florence": "Florenz", "The Hague": "Den Haag", "Luxembourg": "Luxemburg",
    "Bucharest": "Bukarest", "Belgrade": "Belgrad", "Kyiv": "Kiew", "Antwerp": "Antwerpen",
    "Bruges": "Brügge", "Ghent": "Gent", "Liège": "Lüttich", "Basel": "Basel", "Bern": "Bern",
    "Lucerne": "Luzern", "Genoa": "Genua", "Turin": "Turin", "Seville": "Sevilla",
    "Saint Petersburg": "Sankt Petersburg", "Gothenburg": "Göteborg",
}
# The same for places in Germany that GeoNames lists under their Sorbian name.
GERMAN_NAMES_IN_GERMANY = {"Lubnjow": "Lübbenau/Spreewald", "Lubin": "Lübben (Spreewald)"}
# Territories Natural Earth has no country shape (and therefore no German name) for.
EXTRA_COUNTRY_NAMES = {"SJ": "Spitzbergen und Jan Mayen", "XK": "Kosovo", "GI": "Gibraltar",
                       "GF": "Französisch-Guayana", "GP": "Guadeloupe", "MQ": "Martinique", "RE": "Réunion",
                       "YT": "Mayotte", "BQ": "Karibische Niederlande"}
# City districts listed as places of their own ("Paris 15 Vaugirard", "Lyon 03").
DISTRICT = re.compile(r"^\D+ \d{2}( |$)")
GERMAN_STATES = {
    "01": "Baden-Württemberg", "02": "Bayern", "03": "Bremen", "04": "Hamburg", "05": "Hessen",
    "06": "Niedersachsen", "07": "Nordrhein-Westfalen", "08": "Rheinland-Pfalz", "09": "Saarland",
    "10": "Schleswig-Holstein", "11": "Brandenburg", "12": "Mecklenburg-Vorpommern", "13": "Sachsen",
    "14": "Sachsen-Anhalt", "15": "Thüringen", "16": "Berlin",
}


def simplify(ring: list[list[float]], tolerance: float) -> list[list[float]]:
    """Douglas-Peucker on a closed ring, iterative."""
    if len(ring) < 5:
        return ring
    keep = [False] * len(ring)
    keep[0] = keep[-1] = True
    # A closed ring starts and ends in the same point; anchor the farthest point as well.
    far = max(range(len(ring)), key=lambda i: (ring[i][0] - ring[0][0]) ** 2 + (ring[i][1] - ring[0][1]) ** 2)
    keep[far] = True
    stack = [(0, far), (far, len(ring) - 1)]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        (x1, y1), (x2, y2) = ring[first], ring[last]
        dx, dy = x2 - x1, y2 - y1
        length2 = dx * dx + dy * dy
        best, index = -1.0, -1
        for i in range(first + 1, last):
            px, py = ring[i]
            if length2 == 0:
                d2 = (px - x1) ** 2 + (py - y1) ** 2
            else:
                t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length2))
                d2 = (px - x1 - t * dx) ** 2 + (py - y1 - t * dy) ** 2
            if d2 > best:
                best, index = d2, i
        if best > tolerance * tolerance:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [p for p, k in zip(ring, keep) if k]


def outer_rings(geometry: dict) -> list[list[list[float]]]:
    if geometry["type"] == "Polygon":
        return [geometry["coordinates"][0]]
    if geometry["type"] == "MultiPolygon":
        return [poly[0] for poly in geometry["coordinates"]]
    return []


def bbox(ring: list[list[float]]) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def centred_in(box: tuple[float, float, float, float], window: tuple[float, float, float, float]) -> bool:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return window[0] <= x <= window[2] and window[1] <= y <= window[3]


def shape(rings: list[list[list[float]]], tolerance: float, min_size: float, digits: int) -> list[list[list[float]]]:
    out = []
    for ring in rings:
        w, s, e, n = bbox(ring)
        if max(e - w, n - s) < min_size:
            continue
        reduced = simplify([[float(x), float(y)] for x, y, *_ in ring], tolerance)
        rounded = []
        for x, y in reduced:
            point = [round(x, digits), round(y, digits)]
            if not rounded or rounded[-1] != point:
                rounded.append(point)
        if len(rounded) >= 4:
            out.append(rounded)
    return out


def build_basemap(source: Path) -> tuple[dict, dict]:
    detailed = json.loads((source / "ne_10m_admin_0_countries.geojson").read_text(encoding="utf-8"))
    coarse = json.loads((source / "ne_50m_admin_0_countries.geojson").read_text(encoding="utf-8"))
    states = json.loads((source / "ne_10m_admin_1_states_provinces.geojson").read_text(encoding="utf-8"))

    def iso(props: dict) -> str:
        for key in ("ISO_A2_EH", "ISO_A2", "WB_A2"):
            value = props.get(key)
            if value and value != "-99":
                return value
        return props.get("ADM0_A3", "??")[:2]

    names: dict[str, str] = {}
    countries = []
    # Detailed outlines where the gateway is used, coarse ones for the rest of the world.
    for feature in detailed["features"]:
        props = feature["properties"]
        code = iso(props)
        names.setdefault(code, props.get("NAME_DE") or props.get("NAME") or code)
        rings = [r for r in outer_rings(feature["geometry"]) if centred_in(bbox(r), DETAIL)]
        shaped = shape(rings, 0.01, 0.08, 3)
        if shaped:
            countries.append({"id": code, "name": names[code], "detail": True, "rings": shaped})
    for feature in coarse["features"]:
        props = feature["properties"]
        code = iso(props)
        names.setdefault(code, props.get("NAME_DE") or props.get("NAME") or code)
        rings = [r for r in outer_rings(feature["geometry"]) if not centred_in(bbox(r), DETAIL)]
        shaped = shape(rings, 0.1, 1.0, 2)
        if shaped:
            countries.append({"id": code, "name": names[code], "detail": False, "rings": shaped})
    countries.sort(key=lambda c: (c["id"], not c["detail"]))

    german_states, hessen = [], None
    for feature in states["features"]:
        props = feature["properties"]
        if props.get("adm0_a3") != "DEU":
            continue
        name = props.get("name_de") or props.get("name")
        code = props.get("iso_3166_2") or name
        german_states.append({"id": code, "name": name, "rings": shape(outer_rings(feature["geometry"]), 0.003, 0.01, 4)})
        if code == "DE-HE":
            hessen = {
                "type": "Feature",
                "properties": {
                    "name": "Hessen",
                    "source": "Natural Earth 1:10m Admin 1 (public domain)",
                    "precision": "outline",
                    # The outline is generalised. Cells closer than this to it count as touching.
                    "tolerance_km": 2.0,
                },
                "geometry": {
                    "type": "MultiPolygon",
                    "coordinates": [[ring] for ring in shape(outer_rings(feature["geometry"]), 0.001, 0.005, 4)],
                },
            }
    german_states.sort(key=lambda s: s["id"])
    if hessen is None or len(german_states) != 16:
        raise SystemExit(f"expected 16 German states including Hessen, found {len(german_states)}")
    basemap = {
        "source": "Natural Earth (naturalearthdata.com), public domain",
        "countries": countries,
        "states": german_states,
        "country_names": dict(sorted({**EXTRA_COUNTRY_NAMES, **names}.items())),
    }
    return basemap, hessen


def read_cities(path: Path) -> list[list[str]]:
    with zipfile.ZipFile(path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".txt"))
        with archive.open(name) as handle:
            return [line.rstrip("\n").split("\t") for line in io.TextIOWrapper(handle, encoding="utf-8")]


def build_places(source: Path) -> list[tuple]:
    seen: dict[str, tuple] = {}
    for row in read_cities(source / "cities1000.zip") + read_cities(source / "cities15000.zip"):
        if len(row) < 15:
            continue
        geoname_id, name, lat, lon, code, country, admin1 = row[0], row[1], row[4], row[5], row[7], row[8], row[10]
        if code in ("PPLX", "PPLH", "PPLQ", "PPLW", "PPLCH") or DISTRICT.match(name):
            continue  # sections of places, historical or abandoned ones
        try:
            population, lat_f, lon_f = int(row[14] or 0), float(lat), float(lon)
        except ValueError:
            continue
        in_europe = EUROPE[0] <= lon_f <= EUROPE[2] and EUROPE[1] <= lat_f <= EUROPE[3]
        if country == "DE":
            wanted = population >= 1000
        elif in_europe:
            wanted = population >= 15000
        else:
            wanted = population >= 100000
        if not (wanted or code == "PPLC"):
            continue
        if country == "DE":
            name = GERMAN_NAMES_IN_GERMANY.get(name, name)
        name = GERMAN_NAMES.get(name, name).replace("\t", " ")
        region = GERMAN_STATES.get(admin1, "") if country == "DE" else ""
        seen[geoname_id] = (name, round(lat_f, 4), round(lon_f, 4), country, region, population)
    return sorted(seen.values(), key=lambda p: (-p[5], p[0], p[1], p[2]))


# Names that mark a tower as one that carries transmitters. The others (office towers,
# look-outs) stay in the list - some of them do - but are offered after these.
BROADCAST_NAME = re.compile(r"Fernmelde|Fernseh|Sendeturm|Sendemast|Sender|Funkturm|Sendeanlage|Rundfunk|Funkmast", re.I)


def build_towers(source: Path) -> list[tuple] | None:
    """Towers and masts of Germany from the GeoNames country file (feature S.TOWR)."""
    archive_path = source / "DE.zip"
    if not archive_path.is_file():
        return None
    towers = []
    with zipfile.ZipFile(archive_path) as archive, archive.open("DE.txt") as handle:
        for line in io.TextIOWrapper(handle, encoding="utf-8"):
            row = line.rstrip("\n").split("\t")
            if row[6] != "S" or row[7] != "TOWR":
                continue
            name = row[1].strip()
            if not name:
                continue
            kind = "sender" if BROADCAST_NAME.search(name) else "turm"
            towers.append((name, round(float(row[4]), 5), round(float(row[5]), 5), row[16] or row[15] or "", kind))
    return sorted(set(towers), key=lambda t: (t[0], t[1], t[2]))


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    source = Path(sys.argv[1])
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent.parent / "gateway/dabgw/geodata"
    target.mkdir(parents=True, exist_ok=True)

    basemap, hessen = build_basemap(source)
    compact = {"separators": (",", ":"), "ensure_ascii": False}
    (target / "basemap.json").write_text(json.dumps(basemap, **compact), encoding="utf-8", newline="\n")
    (target / "hessen.geojson").write_text(json.dumps(hessen, **compact), encoding="utf-8", newline="\n")

    places = build_places(source)
    lines = ["name\tlat\tlon\tcountry\tstate\tpopulation"]
    lines += ["\t".join(str(v) for v in place) for place in places]
    (target / "places.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    towers = build_towers(source)
    if towers is not None:
        lines = ["name\tlat\tlon\televation_m\tkind"] + ["\t".join(str(v) for v in tower) for tower in towers]
        (target / "towers.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        print(f"towers: {len(towers)} ({sum(1 for t in towers if t[4] == 'sender')} named as transmitter sites)")

    points = sum(len(r) for c in basemap["countries"] for r in c["rings"])
    state_points = sum(len(r) for s in basemap["states"] for r in s["rings"])
    print(f"basemap: {len(basemap['countries'])} country shapes, {points} points; 16 states, {state_points} points")
    print(f"hessen: {sum(len(p[0]) for p in hessen['geometry']['coordinates'])} points")
    print(f"places: {len(places)} ({sum(1 for p in places if p[3] == 'DE')} in Germany)")
    for name in ("basemap.json", "hessen.geojson", "places.tsv"):
        print(f"  {name}: {(target / name).stat().st_size / 1024:.0f} kB")


if __name__ == "__main__":
    main()
