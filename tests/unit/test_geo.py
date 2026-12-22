"""Location codes in plain language, the bundled geodata and the default region."""

from __future__ import annotations

import json

from dabgw import geo
from dabgw.fic.location import encode, format_code
from dabgw.relevance import BUNDLED_REGION, FALLBACK_REGION, Region

# The alert that "ASA DE" repeats on the national multiplex: four cells at the Eiffel Tower.
PARIS = ["Z1:894090", "Z1:894091", "Z1:894094", "Z1:894095"]


def code_at(lat: float, lon: float, digits: int = 6) -> str:
    return format_code(*encode(lat, lon, digits))


def test_bundled_data_is_present_and_plausible():
    gazetteer = geo.default_gazetteer()
    assert len(gazetteer.places) > 15000
    hessen = [p for p in gazetteer.places if p.state == "Hessen"]
    assert len(hessen) > 300 and {"Kassel", "Fulda", "Frankfurt am Main", "Bad Hersfeld"} <= {p.name for p in hessen}
    assert gazetteer.country("FR") == "Frankreich"
    basemap = json.loads(geo.basemap_bytes())
    assert len(basemap["states"]) == 16 and any(s["name"] == "Hessen" for s in basemap["states"])
    assert "public domain" in basemap["source"]


def test_small_area_is_named_after_the_place_it_belongs_to():
    region = Region()
    described = geo.describe_codes(PARIS, region.rings, region.evaluate("coded", PARIS))
    assert described["label"] == "Raum Paris (Frankreich)"
    assert described["cells"] == 4 and 1.0 < described["width_km"] < 1.6 and 1.7 < described["height_km"] < 2.2
    assert 380 < described["region_distance_km"] < 470  # Paris - Hessen
    assert "keine amtliche" in described["basis"]

    frankfurt = geo.describe_codes([code_at(50.1109, 8.6821)])
    assert frankfurt["label"] == "Raum Frankfurt am Main (Hessen)"
    assert "region_distance_km" not in frankfurt


def test_large_area_lists_the_biggest_places_inside():
    described = geo.describe_codes([code_at(50.3, 8.7, digits=3)])
    assert described["label"].startswith("Frankfurt am Main, ") and described["label"].endswith("(Hessen)")
    assert "weitere Orte" in described["label"] and described["places_total"] > 20
    assert described["places"][0]["name"] == "Frankfurt am Main"


def test_open_country_is_described_relative_to_the_next_town():
    # North Sea, far from any listed place.
    described = geo.describe_codes([code_at(55.5, 4.0)])
    assert " von " in described["label"] and " km " in described["label"]


def test_undecodable_and_empty_code_lists_give_no_description():
    assert geo.describe_codes([]) is None
    assert geo.describe_codes(["Z99:FFFF"]) is None
    assert geo.describe_codes(["Z99:FFFF", *PARIS])["label"] == "Raum Paris (Frankreich)"


def test_place_search_ignores_case_umlauts_and_prefers_large_places():
    gazetteer = geo.default_gazetteer()
    assert gazetteer.search("kassel")[0].name == "Kassel"
    assert gazetteer.search("Muenchen")[0].name == "München"
    assert gazetteer.search("GIESSEN")[0].name == "Gießen"
    assert gazetteer.search("frankfurt")[0].name == "Frankfurt am Main"
    assert gazetteer.search("bad hersf")[0].name == "Bad Hersfeld"
    assert gazetteer.search("x") == [] and gazetteer.search("qqqzzzqqq") == []


def test_direction_words():
    assert geo.direction(50.0, 8.0, 51.0, 8.0) == "nördlich"
    assert geo.direction(50.0, 8.0, 50.0, 9.0) == "östlich"
    assert geo.direction(50.0, 8.0, 49.0, 7.0) == "südwestlich"


def test_default_region_is_the_outline_of_hessen_not_a_rectangle():
    region = Region()
    assert BUNDLED_REGION.is_file() and region.precision == "outline" and region.tolerance_km > 0
    inside = {"Kassel": (51.3127, 9.4797), "Frankfurt": (50.1109, 8.6821), "Fulda": (50.5558, 9.6808),
              "Darmstadt": (49.8728, 8.6512), "Bad Karlshafen": (51.6431, 9.4541)}  # fmt: skip
    for name, (lat, lon) in inside.items():
        assert region.evaluate("coded", [code_at(lat, lon)]) == "intersects", name
    # Inside the old bounding box, but clearly in another state.
    outside = {"Würzburg": (49.7913, 9.9534), "Göttingen": (51.5413, 9.9158), "Köln": (50.9375, 6.9603),
               "Siegen": (50.8748, 8.0243), "Erfurt": (50.9848, 11.0299)}  # fmt: skip
    for name, (lat, lon) in outside.items():
        assert region.evaluate("coded", [code_at(lat, lon)]) == "outside", name
    assert region.evaluate("coded", PARIS) == "outside"


def test_cells_next_to_a_generalised_outline_count_as_touching():
    square = {"type": "Polygon", "coordinates": [[[9.0, 50.0], [9.5, 50.0], [9.5, 50.5], [9.0, 50.5], [9.0, 50.0]]]}
    near = code_at(50.25, 9.52)  # about 1.4 km east of the square, cell about 0.6 km wide
    exact = Region({"type": "Feature", "properties": {}, "geometry": square}, "Quadrat")
    tolerant = Region({"type": "Feature", "properties": {"tolerance_km": 3}, "geometry": square}, "Quadrat")
    assert exact.evaluate("coded", [near]) == "outside"
    assert tolerant.evaluate("coded", [near]) == "intersects"
    assert tolerant.evaluate("coded", [code_at(50.25, 9.7)]) == "outside"


def test_fallback_region_still_covers_hessen():
    region = Region(FALLBACK_REGION)
    assert region.precision == "bbox" and region.evaluate("coded", [code_at(51.3127, 9.4797)]) == "intersects"
