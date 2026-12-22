"""DAB location codes against the worked examples of ETSI TS 104 089."""

import pytest

from dabgw.fic import location
from dabgw.fic.location import LocationCodeError


def test_annex_f_bbc_broadcasting_house():
    # Annex F.4: WGS84 (51.5187412, -0.1434571) -> Z10:B736BB
    assert location.encode(51.5187412, -0.1434571) == (10, "B736BB")


def test_annex_f_svalbard_museum_polar_zone():
    # Annex F.5: WGS84 (78.222609, 15.651605) -> Z0:152FF1
    assert location.encode(78.222609, 15.651605) == (0, "152FF1")


def test_annex_a_presentation_codes():
    assert location.presentation_code(10, "B736BB") == "2366-7443-8484"
    assert location.presentation_code(0, "152FF1") == "1116-3388-7268"
    assert location.parse_presentation_code("DLI://2366-7443-8484") == (10, "B736BB")
    with pytest.raises(LocationCodeError):
        location.parse_presentation_code("2366-7443-8485")  # checksum


def test_annex_c_cardiff_cell_extent():
    # Annex C: Z10:B6 extends from (49.5, -4.5) to (51.75, -2.25).
    lat_s, lon_w, lat_n, lon_e = location.bounds(10, "B6")
    assert (lat_s, lon_w, lat_n, lon_e) == pytest.approx((49.5, -4.5, 51.75, -2.25))


def test_zone_layout():
    # F.3: zone 1 is (36, 0)..(72, 36), zone 10 is (36, -36)..(72, 0), zone 11 is (0, 0)..(36, 36).
    assert location.encode(50.11, 8.68, 1)[0] == 1  # Frankfurt am Main
    assert location.encode(40.0, -10.0, 1)[0] == 10
    assert location.encode(10.0, 10.0, 1)[0] == 11
    assert location.encode(-50.0, -10.0, 1)[0] == 40
    assert location.encode(-80.0, 10.0, 1)[0] == 41


@pytest.mark.parametrize(
    "lat,lon",
    [(50.11, 8.68), (51.31, 9.49), (49.87, 8.65), (-33.86, 151.2), (64.14, -21.9), (85.0, 100.0), (-88.0, -170.0)],
)
def test_encode_decode_round_trip(lat, lon):
    for digits in range(1, 7):
        zone, code = location.encode(lat, lon, digits)
        cell_list = location.cells(zone, code)
        assert any(c.lat_s <= lat <= c.lat_n and c.lon_w <= lon <= c.lon_e for c in cell_list)
        assert location.contains(location.format_code(zone, code), lat, lon)


def test_each_digit_divides_by_four():
    lat_s, lon_w, lat_n, lon_e = location.bounds(1, "9")
    assert lat_n - lat_s == pytest.approx(9.0)
    lat_s, lon_w, lat_n, lon_e = location.bounds(1, "92CB81")
    assert lat_n - lat_s == pytest.approx(36 / 4**6)
    assert lon_e - lon_w == pytest.approx(36 / 4**6)


def test_location_matching_example_of_clause_7_5_4():
    # Receiver Z1:92CB81 matches the alert code Z1:92C and none of the others.
    lat_s, lon_w, lat_n, lon_e = location.bounds(1, "92CB81")
    lat, lon = (lat_s + lat_n) / 2, (lon_w + lon_e) / 2
    assert location.contains("Z1:92C", lat, lon)
    for other in ("Z1:91F", "Z1:953", "Z1:960"):
        assert not location.contains(other, lat, lon)


def test_geometry_is_geojson_multipolygon_lon_lat():
    geometry = location.to_geometry(["Z10:B6"])
    assert geometry["type"] == "MultiPolygon"
    ring = geometry["coordinates"][0][0]
    assert ring[0] == ring[-1] and len(ring) == 5
    assert ring[0] == [-4.5, 49.5]  # lon first
    assert location.to_geometry([]) is None


def test_polar_whole_zone_and_antimeridian():
    assert location.cells(0, "0")[0].lat_s == 72.0
    straddling = location.cells(0, "D")  # 144..216 degrees east
    assert len(straddling) == 2
    assert straddling[0].lon_e == 180.0 and straddling[1].lon_w == -180.0


@pytest.mark.parametrize("bad", ["Z42:1", "Z1:", "Z1:1234567", "Z1:G", "1:AB", "Z0:01"])
def test_invalid_codes_are_rejected(bad):
    with pytest.raises(LocationCodeError):
        location.parse_code(bad)
