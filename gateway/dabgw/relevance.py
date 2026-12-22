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
from pathlib import Path

from .fic.location import LocationCodeError, cells, parse_code

# Conservative bounding box of the state of Hessen (WGS84). It is larger than the
# state itself, so it can produce "intersects" for areas just outside the border,
# never "outside" for an area inside. Replace it with an official boundary
# (relevance.region_file) for an exact answer.
DEFAULT_REGION = {
    "type": "Feature",
    "properties": {"name": "Hessen (Umschliessendes Rechteck, konservativ)", "precision": "bbox"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[7.77, 49.39], [10.24, 49.39], [10.24, 51.66], [7.77, 51.66], [7.77, 49.39]]],
    },
}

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


class Region:
    def __init__(self, geojson: dict | None = None, name: str = "Hessen") -> None:
        self.geojson = geojson or DEFAULT_REGION
        self.name = name
        self.rings = _rings(self.geojson)
        if not self.rings:
            raise ValueError("region of interest has no polygon")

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
                    if any(
                        _rect_intersects_ring(cell.lon_w, cell.lat_s, cell.lon_e, cell.lat_n, ring)
                        for ring in self.rings
                    ):
                        return "intersects"
            except LocationCodeError:
                undecodable = True
        return "unknown" if undecodable else "outside"
