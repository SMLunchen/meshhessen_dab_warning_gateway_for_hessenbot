"""DAB location codes (ETSI TS 104 089, annexes A and F).

A location code is a zone (0..41) plus one to six hexadecimal digits. Every
digit divides the area of the previous level into a 4 x 4 grid, numbered from
the north-west corner eastwards and southwards. The canonical text form used
throughout the gateway is the notation of the specification: ``Z10:B736BB``.

All conversions are offline and deterministic. Nothing in here guesses: a code
that cannot be interpreted raises ``LocationCodeError`` and the caller keeps
the raw code with area status ``unknown``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_DIGITS = 6
NORTH_POLAR_ZONE = 0
SOUTH_POLAR_ZONE = 41

_CODE_RE = re.compile(r"^Z(\d{1,2}):([0-9A-F]{1,6})$")


class LocationCodeError(ValueError):
    pass


@dataclass(frozen=True)
class Cell:
    """Spherical rectangle in WGS84 degrees. ``lon_w``/``lon_e`` are in -180..180
    except that ``lon_e`` may be 180 for a cell touching the antimeridian."""

    lat_s: float
    lon_w: float
    lat_n: float
    lon_e: float

    def ring(self) -> list[list[float]]:
        """Closed GeoJSON linear ring (lon, lat), counter-clockwise."""
        r = lambda v: round(v, 7)  # noqa: E731 - ~1 cm, keeps payloads compact
        return [
            [r(self.lon_w), r(self.lat_s)],
            [r(self.lon_e), r(self.lat_s)],
            [r(self.lon_e), r(self.lat_n)],
            [r(self.lon_w), r(self.lat_n)],
            [r(self.lon_w), r(self.lat_s)],
        ]


def format_code(zone: int, digits: str) -> str:
    _validate(zone, digits)
    return f"Z{zone}:{digits.upper()}"


def parse_code(text: str) -> tuple[int, str]:
    m = _CODE_RE.match(text.strip().upper())
    if not m:
        raise LocationCodeError(f"not a location code: {text!r}")
    zone, digits = int(m.group(1)), m.group(2)
    _validate(zone, digits)
    return zone, digits


def _validate(zone: int, digits: str) -> None:
    if not 0 <= zone <= 41:
        raise LocationCodeError(f"zone out of range: {zone}")
    if not 1 <= len(digits) <= MAX_DIGITS:
        raise LocationCodeError(f"location code needs 1..6 digits, got {len(digits)}")
    try:
        first = int(digits[0], 16)
        int(digits, 16)
    except ValueError as exc:
        raise LocationCodeError(f"non-hexadecimal digit in {digits!r}") from exc
    if zone in (NORTH_POLAR_ZONE, SOUTH_POLAR_ZONE):
        if first == 0 and len(digits) > 1:
            raise LocationCodeError("polar digit 0 addresses the whole zone and takes no further digits")
    # Banded zones use all sixteen values of every digit.


# --------------------------------------------------------------------------- decoding


def _extent(zone: int, digits: str) -> tuple[float, float, float, float]:
    """Return (se_min, se_max, ee_min, ee_max) in the translated coordinates of
    annex F.2: southerly extent 0..180 from the north pole, easterly extent 0..360."""
    _validate(zone, digits)
    values = [int(d, 16) for d in digits.upper()]

    if 1 <= zone <= 40:
        row, col = divmod(zone - 1, 10)
        se0, ee0, size_s, size_e = 18.0 + 36.0 * row, 36.0 * col, 36.0, 36.0
        rest = values
    else:
        first = values[0]
        base = 0.0 if zone == NORTH_POLAR_ZONE else 162.0
        if first == 0:
            return base, base + 18.0, 0.0, 360.0
        # Annex F.5: digits 1..10 are the ring next to the banded zones (36 deg wide),
        # digits 11..15 the cap around the pole (72 deg wide).
        ring_is_outer = 1 <= first <= 10
        if zone == NORTH_POLAR_ZONE:
            se0 = 9.0 if ring_is_outer else 0.0
        else:
            se0 = 162.0 if ring_is_outer else 171.0
        if ring_is_outer:
            ee0, size_e = 36.0 * (first - 1), 36.0
        else:
            ee0, size_e = 72.0 * (first - 11), 72.0
        size_s = 9.0
        rest = values[1:]

    for v in rest:
        size_s /= 4.0
        size_e /= 4.0
        se0 += (v >> 2) * size_s
        ee0 += (v & 0x3) * size_e
    return se0, se0 + size_s, ee0, ee0 + size_e


def cells(zone: int, digits: str) -> list[Cell]:
    """Cells covered by a code. One cell, except where a polar cell straddles the
    antimeridian or the code addresses a whole polar zone."""
    se_min, se_max, ee_min, ee_max = _extent(zone, digits)
    lat_n, lat_s = 90.0 - se_min, 90.0 - se_max
    if ee_max - ee_min >= 360.0:
        return [Cell(lat_s, -180.0, lat_n, 180.0)]
    if ee_min < 180.0 < ee_max:
        return [Cell(lat_s, ee_min, lat_n, 180.0), Cell(lat_s, -180.0, lat_n, ee_max - 360.0)]
    if ee_min >= 180.0:
        return [Cell(lat_s, ee_min - 360.0, lat_n, ee_max - 360.0)]
    return [Cell(lat_s, ee_min, lat_n, ee_max)]


def bounds(zone: int, digits: str) -> tuple[float, float, float, float]:
    """(lat_s, lon_w, lat_n, lon_e) of the first cell; convenient for banded zones."""
    c = cells(zone, digits)[0]
    return c.lat_s, c.lon_w, c.lat_n, c.lon_e


def to_geometry(codes: list[str]) -> dict | None:
    """GeoJSON MultiPolygon (WGS84, lon/lat) for a list of ``Zn:XXXX`` codes.

    Returns ``None`` for an empty list - the caller decides what an alert
    without location codes means (whole ensemble), this module never invents
    an area.
    """
    polygons: list[list[list[list[float]]]] = []
    for code in codes:
        zone, digits = parse_code(code)
        for cell in cells(zone, digits):
            polygons.append([cell.ring()])
    if not polygons:
        return None
    return {"type": "MultiPolygon", "coordinates": polygons}


# --------------------------------------------------------------------------- encoding


def _interleave(sc: int, ec: int, pairs: int) -> str:
    digits = []
    for i in range(pairs - 1, -1, -1):
        digits.append(f"{(((sc >> (2 * i)) & 0x3) << 2) | ((ec >> (2 * i)) & 0x3):X}")
    return "".join(digits)


def encode(lat: float, lon: float, digits: int = MAX_DIGITS) -> tuple[int, str]:
    """WGS84 position to location code (annex F), truncated to ``digits`` digits."""
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise LocationCodeError("coordinates out of range")
    if not 1 <= digits <= MAX_DIGITS:
        raise LocationCodeError("digits must be 1..6")
    se = 90.0 - lat
    ee = lon + 360.0 if lon < 0 else lon
    if ee >= 360.0:
        ee -= 360.0

    def frac(x: float) -> float:
        return x - int(x)

    if se < 18.0:
        zone = NORTH_POLAR_ZONE
        if se < 9.0:
            first, sc, ec = int(ee / 72.0) + 11, int(se / 9.0 * 1024), int(frac(ee / 72.0) * 1024)
        else:
            first, sc, ec = int(ee / 36.0) + 1, int(frac((se - 9.0) / 9.0) * 1024), int(frac(ee / 36.0) * 1024)
        code = f"{first:X}" + _interleave(min(sc, 1023), ec, 5)
    elif se >= 162.0:
        zone = SOUTH_POLAR_ZONE
        if se < 171.0:
            first, sc, ec = int(ee / 36.0) + 1, int(frac((se - 162.0) / 9.0) * 1024), int(frac(ee / 36.0) * 1024)
        else:
            first = int(ee / 72.0) + 11
            sc = min(int((se - 171.0) / 9.0 * 1024), 1023)
            ec = int(frac(ee / 72.0) * 1024)
        code = f"{first:X}" + _interleave(sc, ec, 5)
    else:
        zone = 10 * int((se - 18.0) / 36.0) + int(ee / 36.0) + 1
        sc = int(frac((se - 18.0) / 36.0) * 4096)
        ec = int(frac(ee / 36.0) * 4096)
        code = _interleave(sc, ec, 6)
    return zone, code[:digits]


def contains(code: str, lat: float, lon: float) -> bool:
    """Location matching of clause 7.5.4: zone and the digits common to both codes."""
    zone, digits = parse_code(code)
    if zone in (NORTH_POLAR_ZONE, SOUTH_POLAR_ZONE) and digits == "0":
        return encode(lat, lon)[0] == zone
    pzone, pdigits = encode(lat, lon)
    return pzone == zone and pdigits.startswith(digits)


# --------------------------------------------------------------------------- annex A


def presentation_code(zone: int, digits: str) -> str:
    """Human-enterable form of a full-resolution code, e.g. ``2366-7443-8484``."""
    _validate(zone, digits)
    if len(digits) != MAX_DIGITS:
        raise LocationCodeError("the presentation format needs a full six-digit code")
    value30 = (zone << 24) | int(digits, 16)
    value36 = (value30 << 6) | (value30 % 61)
    symbols = "".join(str(((value36 >> (3 * i)) & 0x7) + 1) for i in range(11, -1, -1))
    return f"{symbols[0:4]}-{symbols[4:8]}-{symbols[8:12]}"


def parse_presentation_code(text: str) -> tuple[int, str]:
    cleaned = text.strip().upper()
    if cleaned.startswith("DLI://"):
        cleaned = cleaned[6:]
    symbols = cleaned.replace("-", "").replace(" ", "")
    if len(symbols) != 12 or any(c not in "12345678" for c in symbols):
        raise LocationCodeError("presentation code needs twelve symbols 1..8")
    value36 = 0
    for c in symbols:
        value36 = (value36 << 3) | (int(c) - 1)
    value30, checksum = value36 >> 6, value36 & 0x3F
    if value30 % 61 != checksum:
        raise LocationCodeError("presentation code checksum mismatch")
    zone, digits = value30 >> 24, f"{value30 & 0xFFFFFF:06X}"
    _validate(zone, digits)
    return zone, digits
