"""Local relevance annotation (does the signalled area touch the region of interest?).

This is a diagnostic statement for the operator. It never filters what is
archived or handed over: every received event goes to the bot, which owns the
geographic decision.

``intersects``  at least one signalled cell overlaps the region
``outside``     location codes were signalled and none overlaps the region
``ensemble``    alert for the whole coverage area of the ensemble
``unknown``     no usable area information - neither "all of the region" nor
                "not affected" may be concluded
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from .fic.location import LocationCodeError, cells, parse_code

# Fallback when the bundled outline is missing: a bounding box of the state of Hessen
# (WGS84). It is larger than the state itself, so it can produce "intersects" for areas
# just outside the border, never "outside" for an area inside.
FALLBACK_REGION = {
    "type": "Feature",
    "properties": {"name": "Hessen (Umschliessendes Rechteck, konservativ)", "precision": "bbox"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[7.77, 49.39], [10.24, 49.39], [10.24, 51.66], [7.77, 51.66], [7.77, 49.39]]],
    },
}
BUNDLED_REGION = Path(__file__).resolve().parent / "geodata" / "hessen.geojson"


def _default_region() -> dict:
    """Outline of Hessen (Natural Earth 1:10m). It is generalised, so its
    ``tolerance_km`` widens every cell: a cell next to the border counts as touching."""
    try:
        return json.loads(BUNDLED_REGION.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return FALLBACK_REGION


DEFAULT_REGION = _default_region()

Ring = list[tuple[float, float]]


def _rings(geojson: dict) -> list[Ring]:
    """Outer rings of all polygons (holes are ignored: conservative)."""
    kind = geojson.get("type")
    if kind == "FeatureCollection":
        return [r for f in geojson.get("features", []) for r in _rings(f)]
    if kind == "Feature":
        return _rings(geojson.get("geometry") or {})
    if kind == "Polygon":
        return [[(float(x), float(y)) for x, y, *_ in geojson["coordinates"][0]]]
    if kind == "MultiPolygon":
        return [[(float(x), float(y)) for x, y, *_ in poly[0]] for poly in geojson["coordinates"]]
    if kind == "GeometryCollection":
        return [r for g in geojson.get("geometries", []) for r in _rings(g)]
    return []


def _point_in_ring(x: float, y: float, ring: Ring) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _segments_cross(p1, p2, p3, p4) -> bool:
    def orient(a, b, c) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    d1, d2 = orient(p3, p4, p1), orient(p3, p4, p2)
    d3, d4 = orient(p1, p2, p3), orient(p1, p2, p4)
    return (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0)


def _rect_intersects_ring(w: float, s: float, e: float, n: float, ring: Ring) -> bool:
    if any(w <= x <= e and s <= y <= n for x, y in ring):
        return True
    corners = [(w, s), (e, s), (e, n), (w, n)]
    if any(_point_in_ring(x, y, ring) for x, y in corners):
        return True
    rect_edges = list(zip(corners, corners[1:] + corners[:1]))
    for a, b in zip(ring, ring[1:] + ring[:1]):
        if any(_segments_cross(a, b, c, d) for c, d in rect_edges):
            return True
    return False


FUNCTION_TEST_NOTE = "asa_function_test"


def is_function_test_area(codes: tuple[str, ...] | list[str], test_codes: list[str] | tuple[str, ...]) -> bool:
    """True when an alert addresses nothing but a known test location.

    Every signalled code has to lie in the same parent cell as the test location
    (one digit coarser: a few kilometres around it). An alert for a wider area
    that merely contains the test location is not a function test.
    """
    if not codes or not test_codes:
        return False
    for test_code in test_codes:
        try:
            test_zone, test_digits = parse_code(test_code)
        except LocationCodeError:
            continue
        if len(test_digits) < 4:
            continue  # too coarse to be a test spot
        parent = test_digits[:-1]
        try:
            parsed = [parse_code(code) for code in codes]
        except LocationCodeError:
            continue
        if all(zone == test_zone and digits.startswith(parent) and len(digits) >= len(test_digits) for zone, digits in parsed):
            return True
    return False


class Region:
    def __init__(self, geojson: dict | None = None, name: str = "Hessen") -> None:
        self.geojson = geojson or DEFAULT_REGION
        self.name = name
        self.rings = _rings(self.geojson)
        if not self.rings:
            raise ValueError("region of interest has no polygon")
        properties = self.geojson.get("properties") if isinstance(self.geojson.get("properties"), dict) else {}
        try:
            self.tolerance_km = max(0.0, min(50.0, float(properties.get("tolerance_km", 0.0))))
        except (TypeError, ValueError):
            self.tolerance_km = 0.0
        self.precision = str(properties.get("precision") or "outline")

    @classmethod
    def load(cls, path: str, name: str) -> "Region":
        if not path:
            return cls(None, name)
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), name)

    def evaluate(self, scope: str, codes: tuple[str, ...] | list[str]) -> str:
        if scope == "ensemble":
            return "ensemble"
        if scope != "coded" or not codes:
            return "unknown"
        undecodable = False
        for code in codes:
            try:
                zone, digits = parse_code(code)
                for cell in cells(zone, digits):
                    # Widen the cell by the uncertainty of the outline: rather "touches" than "outside".
                    dy = self.tolerance_km / 110.574
                    dx = self.tolerance_km / (111.32 * max(0.05, math.cos(math.radians((cell.lat_s + cell.lat_n) / 2))))
                    if any(
                        _rect_intersects_ring(cell.lon_w - dx, cell.lat_s - dy, cell.lon_e + dx, cell.lat_n + dy, ring)
                        for ring in self.rings
                    ):
                        return "intersects"
            except LocationCodeError:
                undecodable = True
        return "unknown" if undecodable else "outside"
