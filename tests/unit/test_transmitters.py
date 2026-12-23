"""Naming the transmitters of the single frequency network (diagnostics for the interface)."""

from __future__ import annotations

import math

from dabgw import transmitters as tx
from dabgw.config import ConfigError, _location, parse_location

import pytest

HERE = (50.0, 9.0)


def away(bearing_deg: float, km: float) -> tuple[float, float]:
    """A point at that distance and direction from HERE."""
    b, p1, l1, d = math.radians(bearing_deg), math.radians(HERE[0]), math.radians(HERE[1]), km / 6371.0
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), math.degrees(l2)


def table() -> list[tx.Transmitter]:
    return [
        tx.Transmitter("Nord", *away(10, 14.0), main=12, sub=5),
        tx.Transmitter("West", *away(280, 20.0), main=12, sub=3),
        tx.Transmitter("Ost", *away(95, 29.0), main=40, sub=7),
        tx.Transmitter("Fern", *away(40, 76.0), main=30, sub=3),
        tx.Transmitter("Stumm", *away(150, 42.0), main=5, sub=11),
    ]


def test_position_is_latitude_and_longitude_in_decimal_degrees():
    assert parse_location("50.5558, 9.6808") == (50.5558, 9.6808)
    assert parse_location("50,5558; 9,6808") == (50.5558, 9.6808)  # German decimal commas
    assert _location(" 50.5558,9.6808 ") == "50.55580, 9.68080" and _location("") == ""
    for wrong in ("95, 8", "Fulda", "50.5", "50.5, 200"):
        assert parse_location(wrong) is None
        with pytest.raises(ConfigError):
            _location(wrong)


def test_list_is_read_from_csv_and_wrong_rows_are_named(tmp_path):
    file = tmp_path / "transmitters.csv"
    file.write_text(
        "# Kommentar\n"
        "main;sub;name;lat;lon;erp_kw;delay_us\n"
        "12;3;Beispielberg;50,2000;8,4500;10;0\n"
        ";;Ohne Kennung;50.1;8.6;;\n"
        "99;1;Falsche Kennung;50.1;8.6;;\n"
        "12;4;;50.1;8.6;;\n"
        "40;7;Nachbarhöhe;49.9;9.3;4;20\n",
        encoding="utf-8",
    )
    found, problems = tx.load(file)
    assert [(t.name, t.code, t.delay_us) for t in found] == [
        ("Beispielberg", "12/03", 0.0), ("Ohne Kennung", None, 0.0), ("Nachbarhöhe", "40/07", 20.0),
    ]  # fmt: skip
    assert found[0].lat == 50.2 and found[0].erp_kw == 10.0
    assert len(problems) == 2 and "Zeile 5" in problems[0] and "Zeile 6" in problems[1]
    # Comma as separator works as well; a missing file is an empty list and no problem.
    file.write_text("name,lat,lon,main,sub\nA,50.1,8.6,1,2\n", encoding="utf-8")
    assert [t.code for t in tx.load(file)[0]] == ["01/02"]
    assert tx.load(tmp_path / "missing.csv") == ([], [])
    file.write_text("name;breite;laenge\nA;50.1;8.6\n", encoding="utf-8")
    assert tx.load(file)[0] == [] and "Spalte fehlt" in tx.load(file)[1][0]


def test_example_list_of_the_repository_is_readable():
    from pathlib import Path

    found, problems = tx.load(Path(__file__).resolve().parents[2] / "config" / "transmitters.example.csv")
    assert len(found) == 3 and problems == []


def test_identifiers_get_names_and_transmitters_get_distance_and_direction():
    tii = {"codes": [{"main": 12, "sub": 3, "db": 6.1}, {"main": 7, "sub": 2, "db": 3.0}],
           "shared": [{"sub": 7, "blocks": [0, 1, 3, 5, 7], "candidates": [20, 40, 56], "db": 3.0}]}  # fmt: skip
    site = tx.picture(HERE, table(), tii, None)
    by_name = {row["name"]: row for row in site["transmitters"]}
    assert by_name["West"]["received"] == "identified" and by_name["West"]["tii_db"] == 6.1
    assert by_name["Ost"]["received"] == "possible"  # its pattern fits the shared sub identifier
    assert by_name["Nord"]["received"] == "no"
    assert site["unlisted"] == ["07/02"]  # received, but not in the list: worth adding
    assert by_name["West"]["distance_km"] == 20.0 and by_name["West"]["direction"] == "westlich"
    assert abs(by_name["West"]["bearing_deg"] - 280) <= 1
    assert [row["name"] for row in site["transmitters"]][:2] == ["Nord", "West"]  # nearest first
    # Without a position there are names, but no distances and no assignment.
    plain = tx.picture(None, table(), tii, [{"delay_km": 0.0, "db": 0.0}])
    assert "distance_km" not in plain["transmitters"][0] and plain["paths"] == {} and plain["location"] is None


def test_paths_are_assigned_from_the_transmitter_that_identifies_itself():
    # Strongest path from "West" (20 km), which is also the one whose identifier is received.
    # The others arrive earlier or later by the difference in distance; one path belongs to
    # no transmitter (a reflection).
    paths = [{"delay_km": -6.0, "db": -6.0}, {"delay_km": 0.0, "db": 0.0}, {"delay_km": 9.2, "db": -5.0},
             {"delay_km": 33.0, "db": -18.0}, {"delay_km": 56.0, "db": -15.0}]  # fmt: skip
    site = tx.picture(HERE, table(), {"codes": [{"main": 12, "sub": 3, "db": 6.0}], "shared": []}, paths)
    assert site["anchor"]["name"] == "West" and site["anchor"]["by"] == "tii" and site["basis"] == "tii"
    assert {index: match["name"] for index, match in site["paths"].items()} == {0: "Nord", 1: "West", 2: "Ost", 4: "Fern"}
    assert all(match["sure"] and abs(match["miss_km"]) <= 0.3 for match in site["paths"].values())
    # A deliberate delay of a transmitter moves its path: 20 us are 6 km.
    late = [t if t.name != "Ost" else tx.Transmitter("Ost", t.lat, t.lon, 40, 7, None, 20.0) for t in table()]
    shifted = [dict(p) for p in paths]
    shifted[2]["delay_km"] = 9.0 + 6.0
    assert tx.picture(HERE, late, {"codes": [{"main": 12, "sub": 3, "db": 6.0}], "shared": []}, shifted)["paths"][2]["name"] == "Ost"


def test_a_transmitter_is_assigned_once_and_a_near_miss_is_only_called_possible():
    tii = {"codes": [{"main": 12, "sub": 3, "db": 6.0}], "shared": []}
    # Two paths near the ring of "Ost" (9 km behind "West"): the better one gets it, the
    # other one stays without. A path 1.8 km off the ring of "Fern" is named as possible.
    paths = [{"delay_km": 0.0, "db": 0.0}, {"delay_km": 8.6, "db": -9.0}, {"delay_km": 9.1, "db": -5.0}, {"delay_km": 54.2, "db": -15.0}]
    site = tx.picture(HERE, table(), tii, paths)
    assert site["paths"][2]["name"] == "Ost" and site["paths"][2]["sure"] and 1 not in site["paths"]
    assert site["paths"][3] == {"name": "Fern", "code": None, "sure": False, "miss_km": 1.8}
    # Two transmitters that miss a ring about equally are both named, in a fixed order.
    between = [{"delay_km": 0.0, "db": 0.0}, {"delay_km": 22.0 - 20.0 + 0.0, "db": -8.0}]
    pair = [tx.Transmitter("West", *away(280, 20.0), main=12, sub=3), tx.Transmitter("Berta", *away(100, 23.7)), tx.Transmitter("Anton", *away(200, 20.4))]
    assert tx.picture(HERE, pair, tii, between)["paths"][1]["name"] == "Anton oder Berta"


def test_without_a_starting_point_little_is_claimed():
    paths = [{"delay_km": -6.0, "db": -6.0}, {"delay_km": 0.0, "db": 0.0}, {"delay_km": 9.2, "db": -5.0},
             {"delay_km": 33.0, "db": -18.0}, {"delay_km": 56.0, "db": -15.0}]  # fmt: skip
    # No identifier received, nobody named the strongest transmitter: four paths meeting
    # four listed transmitters under one shift are shown as a hint, not as a finding.
    site = tx.picture(HERE, table(), None, paths)
    assert site["basis"] == "geometry" and "anchor" not in site
    assert {m["name"] for m in site["paths"].values()} == {"Nord", "West", "Ost", "Fern"} and not any(m["sure"] for m in site["paths"].values())
    # Two or three paths meet some pair of transmitters by chance: nothing is claimed.
    assert tx.picture(HERE, table(), None, paths[:3])["paths"] == {} and tx.picture(HERE, table(), None, paths[:3])["basis"] is None
    assert tx.picture(HERE, table(), None, [{"delay_km": 0.0, "db": 0.0}])["paths"] == {}
    # Named by the viewer instead: the same assignment, and it says on what it rests.
    west = next(t for t in table() if t.name == "West")
    named = tx.picture(HERE, table(), None, paths, (west.lat, west.lon))
    assert named["basis"] == "anchor" and named["anchor"]["by"] == "viewer" and named["paths"][0]["name"] == "Nord"


def test_a_transmitter_that_identifies_itself_is_not_clicked_away():
    paths = [{"delay_km": -6.0, "db": -6.0}, {"delay_km": 0.0, "db": 0.0}, {"delay_km": 9.2, "db": -5.0}]
    tii = {"codes": [{"main": 12, "sub": 3, "db": 6.0}], "shared": []}
    measured = tx.picture(HERE, table(), tii, paths)
    # The viewer points somewhere else - a click into the map, or a choice a browser still
    # remembers from before. What is measured stays: same starting point, same rings, same names.
    elsewhere = tx.picture(HERE, table(), tii, paths, away(140, 47.0))
    assert elsewhere["anchor"] == measured["anchor"] and elsewhere["anchor"]["by"] == "tii" and elsewhere["basis"] == "tii"
    assert [ring["radius_km"] for ring in elsewhere["rings"]] == [ring["radius_km"] for ring in measured["rings"]]
    assert elsewhere["paths"] == measured["paths"]
    # Only without an identifier the viewer's point is what the rings hang on.
    guessed = tx.picture(HERE, table(), None, paths, away(140, 47.0))
    assert guessed["anchor"]["by"] == "viewer" and abs(guessed["anchor"]["distance_km"] - 47.0) < 0.2
    # An identifier that is received but not in the list fixes nothing: there is no place to it.
    unlisted = tx.picture(HERE, table(), {"codes": [{"main": 7, "sub": 2, "db": 6.0}], "shared": []}, paths, away(140, 47.0))
    assert unlisted["anchor"]["by"] == "viewer"


def test_the_list_for_5c_ships_with_the_gateway():
    path = tx.bundled("5C")
    found, problems = tx.load(path)
    assert problems == [] and len(found) == 16 and tx.bundled("7B") is None and tx.bundled("../5C") is None
    by_code = {t.code: t for t in found}
    assert by_code["17/03"].name == "Großer Feldberg (Taunus)" and by_code["21/02"].name == "Koblenz/Kühkopf"
    assert len(by_code) == 16 and all(t.erp_kw and t.delay_us == 0.0 for t in found)
    # Every site but one stands where the bundled towers have a tower (a check of the coordinates).
    close = sum(1 for t in found if any(tx.distance_km(t.lat, t.lon, w.lat, w.lon) < 0.2 for w in tx.towers()))
    assert close == 15


# ---------------------------------------------------------------- towers as candidates

FELDBERG = "Fernmeldeturm Grosser Feldberg"
NETWORK = [FELDBERG, "Europaturm", "Fernmeldeturm Hoherodskopf", "Fernmeldeturm Dünsberg", "Sendemast Würzberg", "Sendeturm Hardberg"]
SOMEWHERE = (50.30, 8.90)  # a made-up position between them


def network_paths() -> tuple[dict[str, tx.Tower], list[dict]]:
    """Paths as an antenna at SOMEWHERE would see them if these six towers sent the same signal."""
    by_name = {tower.name: tower for tower in tx.towers()}
    km = {name: tx.distance_km(SOMEWHERE[0], SOMEWHERE[1], by_name[name].lat, by_name[name].lon) for name in NETWORK}
    paths = sorted(({"delay_km": round(value - km[FELDBERG], 1), "db": 0.0} for value in km.values()), key=lambda p: p["delay_km"])
    return by_name, paths


def test_bundled_towers_are_there_and_name_known_transmitter_sites():
    found = tx.towers()
    assert len(found) > 900 and all(-90 < t.lat < 90 and t.kind in ("sender", "turm") for t in found)
    by_name = {tower.name: tower for tower in found}
    assert by_name[FELDBERG].kind == "sender" and abs(by_name[FELDBERG].lat - 50.232) < 0.01
    assert by_name["Europaturm"].kind == "turm"  # a tower all the same; such ones are offered after the named sites


def test_rings_alone_do_not_name_the_strongest_transmitter():
    """The reason why the interface asks: many sites explain all paths equally well."""
    _, paths = network_paths()
    site = tx.picture(SOMEWHERE, [], None, paths)
    assert site["explanations"] >= 5 and "rings" not in site and "anchor" not in site
    names = [entry["name"] for entry in site["nearby"]]
    assert "Sendemast Grosser Feldberg" in names or FELDBERG in names  # one mast field counts once
    assert [e["distance_km"] for e in site["nearby"]] == sorted(e["distance_km"] for e in site["nearby"])
    # Too few paths to say anything at all.
    assert tx.picture(SOMEWHERE, [], None, paths[:2])["explanations"] is None


def test_with_the_strongest_transmitter_named_each_path_keeps_a_few_towers():
    by_name, paths = network_paths()
    tower = by_name[FELDBERG]
    site = tx.picture(SOMEWHERE, [], None, paths, (tower.lat + 0.002, tower.lon))  # a click next to it
    assert "Feldberg" in site["anchor"]["name"] and abs(site["anchor"]["distance_km"] - 32.3) < 0.3
    assert [ring["delay_km"] for ring in site["rings"]] == [p["delay_km"] for p in paths]
    for ring, name in zip(site["rings"], ["Europaturm", None, "Fernmeldeturm Hoherodskopf", "Fernmeldeturm Dünsberg", "Sendemast Würzberg", "Sendeturm Hardberg"]):
        candidates = [c["name"] for c in ring["candidates"]]
        assert 1 <= len(candidates) <= 4
        if name:
            assert name in candidates, (ring["delay_km"], candidates)
        assert all(abs(c["miss_km"]) <= tx.RING_TOLERANCE_KM for c in ring["candidates"])
    assert abs(site["rings"][1]["radius_km"] - site["anchor"]["distance_km"]) < 0.1  # the strongest path is the anchor's ring
    # A point with no tower near is taken as it is; a path that would start behind the antenna has no candidates.
    free = tx.picture(SOMEWHERE, [], None, paths, (50.31, 8.93))
    assert free["anchor"]["name"] is None and free["anchor"]["distance_km"] < 3
    assert free["rings"][0]["candidates"] == [] and free["rings"][0]["radius_km"] < 0


def test_a_listed_transmitter_that_identifies_itself_is_the_starting_point():
    by_name, paths = network_paths()
    tower = by_name[FELDBERG]
    listed = [tx.Transmitter("Feldberg (Liste)", tower.lat, tower.lon, main=12, sub=3)]
    site = tx.picture(SOMEWHERE, listed, {"codes": [{"main": 12, "sub": 3, "db": 6.0}], "shared": []}, paths)
    assert site["anchor"]["name"] == "Feldberg (Liste)" and site["anchor"]["kind"] == "liste" and site["anchor"]["by"] == "tii"
    assert site["rings"][3]["candidates"][0]["name"] == "Fernmeldeturm Dünsberg"
    # Without a position there is nothing to draw rings around.
    assert "rings" not in tx.picture(None, listed, None, paths) and "nearby" not in tx.picture(None, listed, None, paths)
