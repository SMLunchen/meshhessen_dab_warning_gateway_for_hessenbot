"""Web interface and runtime: access control, settings with audit, replay isolation, exports (D11, D15, D16)."""

from __future__ import annotations

import re

import io
import json
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from dabgw.config import Settings
from dabgw.runtime import Runtime
from dabgw.web.app import create_app

ROOT = Path(__file__).resolve().parents[2]
ADMIN, VIEWER, BOT_TOKEN = "admin-pass-123", "viewer-pass-456", "bot-token-do-not-leak"
CSRF = {"X-Requested-With": "dabgw"}


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DABGW_ADMIN_PASSWORD", ADMIN)
    monkeypatch.setenv("DABGW_VIEWER_PASSWORD", VIEWER)
    monkeypatch.setenv("DABGW_BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("DABGW_TIME_SYNCED", "1")
    settings = Settings(
        {
            "gateway": {"data_dir": str(tmp_path), "gateway_id": "mh-dab-web"},
            "decoder": {"backend": "none"},
            "bot": {"url": "https://hessenbot.invalid:8443"},
        }
    )
    runtime = Runtime(settings)
    with TestClient(create_app(runtime)) as client:
        yield client, runtime


def login(client, role="admin", password=ADMIN):
    return client.post("/api/ui/login", json={"role": role, "password": password}, headers=CSRF)


def wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def test_health_is_public_everything_else_needs_a_login(app_client):
    client, _ = app_client
    health = client.get("/healthz")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert set(health.json()) == {"status", "core_loop_age_s", "receiver_state", "asa_state", "database"}
    for path in ("/api/ui/status", "/api/ui/alerts", "/api/ui/settings", "/api/ui/outbox", "/api/ui/audit",
                 "/api/ui/export/diagnostics", "/api/ui/rf/series", "/api/ui/rf/signal", "/api/ui/events",
                 "/api/ui/replay/fixtures"):  # fmt: skip
        assert client.get(path).status_code == 401, path
    assert client.get("/").status_code == 200
    assert client.get("/api/ui/session").json()["role"] is None


def test_security_headers_and_static_files(app_client):
    client, _ = app_client
    page = client.get("/")
    csp = page.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
    assert page.headers["x-content-type-options"] == "nosniff"
    for name in ("app.js", "app.css", "chart.js"):
        assert client.get(f"/static/{name}").status_code == 200
    assert client.get("/static/..%2f..%2fconfig.py").status_code == 404
    assert client.get("/static/nope.js").status_code == 404


def test_interface_loads_nothing_from_outside():
    """Offline requirement: no CDN, external font or other remote reference in the page.

    Map tiles are no exception: the browser asks the gateway (/map/tiles/...), never the
    tile server. The policy sent with every page enforces this in the browser as well.
    """
    static = ROOT / "gateway" / "dabgw" / "web" / "static"
    vendored = {"leaflet.js", "leaflet.css", "leaflet.LICENSE.txt"}  # unchanged third-party files
    for path in static.iterdir():
        text = path.read_text(encoding="utf-8")
        if path.name in vendored:
            # Links in comments and in the attribution text are no requests. What must not
            # occur is anything the browser would fetch from elsewhere.
            assert "@import" not in text and "//cdn" not in text, path.name
            # Only relative images and the fragment reference of an old Internet Explorer rule.
            assert all(m.startswith(("images/", "#")) for m in re.findall(r"url\(([^)]*)\)", text)), path.name
            continue
        for needle in ("http://", "https://", "//cdn", "@import", "url("):
            hits = [line for line in text.splitlines() if needle in line and "www.w3.org/2000/svg" not in line]
            assert not hits, f"{path.name}: {hits[:2]}"
    html = (static / "index.html").read_text(encoding="utf-8")
    assert not re.search(r'(src|href)="(https?:)?//', html)


def test_page_policy_keeps_the_browser_on_the_gateway(app_client):
    client, _runtime = app_client
    csp = client.get("/").headers["content-security-policy"]
    assert "img-src 'self' data:;" in csp and "connect-src 'self'" in csp and "http" not in csp


def test_login_roles_and_lockout(app_client):
    client, runtime = app_client
    assert login(client, password="wrong").status_code == 401
    assert login(client, role="root").status_code == 401
    assert login(client, role="viewer", password=VIEWER).status_code == 200
    assert client.get("/api/ui/status").status_code == 200
    assert client.get("/api/ui/audit").status_code == 403
    assert client.put("/api/ui/settings", json={"values": {"aux.mode": "enabled"}}, headers=CSRF).status_code == 403
    assert client.post("/api/ui/replay/start", json={"fixture": "x"}, headers=CSRF).status_code == 403
    assert client.post("/api/ui/simulate", json={"text": "x"}, headers=CSRF).status_code == 403
    assert client.post("/api/ui/decoder/restart", json={}, headers=CSRF).status_code == 403
    client.post("/api/ui/logout", json={}, headers=CSRF)
    assert client.get("/api/ui/status").status_code == 401
    for _ in range(5):
        login(client, password="wrong")
    assert login(client, password=ADMIN).status_code == 429  # locked even with the right password
    actions = [r["action"] for r in runtime.db.query("SELECT action FROM audit_events")]
    assert actions.count("login_failed") >= 5 and "login" in actions


def test_state_changes_need_the_request_header(app_client):
    client, _ = app_client
    assert client.post("/api/ui/login", json={"role": "admin", "password": ADMIN}).status_code == 403
    login(client)
    assert client.put("/api/ui/settings", json={"values": {"aux.mode": "enabled"}}).status_code == 403


def test_settings_are_validated_persisted_and_audited(app_client, tmp_path):
    client, runtime = app_client
    login(client)
    bad = client.put(
        "/api/ui/settings",
        json={"values": {"decoder.channel": "99Z", "aux.max_utf8_bytes": 500, "bot.url": "ftp://x"}},
        headers=CSRF,
    )
    assert bad.status_code == 422 and set(bad.json()["errors"]) == {"decoder.channel", "aux.max_utf8_bytes", "bot.url"}
    assert runtime.settings.get("decoder.channel") == "5C"  # nothing applied when anything is invalid
    # How many radio messages a shortened warning may have, and how many it should have.
    aim = client.put("/api/ui/settings", json={"values": {"aux.max_parts": 2, "aux.target_parts": 3}}, headers=CSRF)
    assert aim.status_code == 422 and set(aim.json()["errors"]) == {"aux.target_parts"}
    assert client.put("/api/ui/settings", json={"values": {"aux.max_parts": 11}}, headers=CSRF).status_code == 422
    assert runtime.settings.get("aux.max_parts") == 4 and runtime.settings.get("aux.target_parts") == 2
    assert client.put("/api/ui/settings", json={"values": {"gateway.data_dir": "/"}}, headers=CSRF).status_code == 400
    assert client.put("/api/ui/settings", json={"values": {"bot.allow_insecure_http": True}}, headers=CSRF).status_code == 400

    ok = client.put(
        "/api/ui/settings",
        json={"values": {"aux.mode": "enabled_shadow", "retention.alerts_days": 400, "ui.timezone": "UTC"}},
        headers=CSRF,
    )
    assert ok.status_code == 200 and sorted(ok.json()["changed"]) == ["aux.mode", "retention.alerts_days", "ui.timezone"]
    assert runtime.settings.get("aux.mode") == "enabled_shadow"
    audit = client.get("/api/ui/audit").json()["items"]
    change = next(a for a in audit if a["action"] == "settings_changed")
    assert change["detail"]["aux.mode"] == {"old": "disabled", "new": "enabled_shadow"} and change["role"] == "admin"
    # Survives a restart: stored in the database, applied on top of the file.
    again = Settings({"gateway": {"data_dir": str(tmp_path)}, "decoder": {"backend": "none"}})
    from dabgw import store

    for key, value in store.load_overrides(runtime.db).items():
        again.set_override(key, value)
    assert again.get("retention.alerts_days") == 400


def test_insecure_bot_url_is_refused_unless_explicitly_allowed(app_client):
    client, runtime = app_client
    login(client)
    client.put("/api/ui/settings", json={"values": {"bot.url": "http://192.168.1.20:8080"}}, headers=CSRF)
    status = client.get("/api/ui/status").json()
    assert "unverschlüsseltes HTTP" in status["bot"]["problem"]
    assert runtime._live_transport()[0] is None  # noqa: SLF001
    client.put("/api/ui/settings", json={"values": {"bot.url": "http://127.0.0.1:8090"}}, headers=CSRF)
    assert client.get("/api/ui/status").json()["bot"]["problem"] is None  # loopback is allowed


def test_secrets_never_appear_in_any_response_or_export(app_client):
    client, runtime = app_client
    login(client)
    runtime.audit("admin", "admin", "note", {"text": f"token={BOT_TOKEN}"})
    collected = []
    for path in ("/api/ui/status", "/api/ui/settings", "/api/ui/session", "/api/ui/outbox", "/api/ui/audit",
                 "/api/ui/events", "/api/ui/processor"):  # fmt: skip
        response = client.get(path)
        assert response.status_code == 200, path
        collected.append(response.text)
    export = client.get("/api/ui/export/diagnostics")
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        names = archive.namelist()
        assert {"status.json", "settings.json", "README.txt", "decoder-events.json"} <= set(names)
        for name in names:
            collected.append(archive.read(name).decode("utf-8"))
    blob = "\n".join(collected)
    for secret in (BOT_TOKEN, ADMIN, VIEWER):
        assert secret not in blob
    export_text = "\n".join(collected[-len(names):])
    assert "mh-dab-web" not in export_text and "hessenbot.invalid" not in export_text  # anonymised
    settings = client.get("/api/ui/settings").json()
    assert settings["secrets"] == {"bot_token": True, "admin_password": True, "viewer_password": True}


def test_replay_runs_in_the_test_namespace_only(app_client):
    """D11/D15/D16: replay without SDR, internet or bot; strictly separated from live data."""
    client, runtime = app_client
    login(client)
    fixtures = client.get("/api/ui/replay/fixtures").json()["items"]
    names = [f["name"] for f in fixtures]
    assert "01-test-stage-with-text.jsonl" in names and all(f.get("synthetic") for f in fixtures)
    assert client.post("/api/ui/replay/start", json={"fixture": "../../etc/passwd"}, headers=CSRF).status_code == 409

    started = client.post("/api/ui/replay/start", json={"fixture": "03-text-arrives-later-multi-label.jsonl", "speed": 0},
                          headers=CSRF)  # fmt: skip
    assert started.status_code == 200
    assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["state"] == "finished")
    assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["outbox"]["pending"] == 0)

    test_alerts = client.get("/api/ui/alerts?ns=test").json()
    assert test_alerts["total"] == 1 and test_alerts["items"][0]["mode"] == "replay"
    assert client.get("/api/ui/alerts?ns=live").json()["total"] == 0  # nothing leaked into live data
    assert runtime.db.scalar("SELECT COUNT(*) FROM outbox") == 0

    alert_id = test_alerts["items"][0]["alert_id"]
    detail = client.get(f"/api/ui/alerts/{alert_id}?ns=test").json()
    assert [r["event_type"] for r in detail["revisions"]][0] == "warning.observed"
    assert all(r["envelope"]["mode"] == "replay" for r in detail["revisions"])
    assert detail["revisions"][-1]["envelope"]["warning"]["content_status"] == "complete"
    assert len(detail["revisions"][0]["envelope"]["warning"]["area"]["location_codes"]) == 17  # annex C example
    assert detail["raw_frames"] and detail["artifacts"][0]["kind"] == "fic"
    assert all(o["state"] == "delivered" for o in detail["outbox"])

    received = client.get("/api/ui/replay/bot").json()["items"]
    assert {e["mode"] for e in received} == {"replay"} and len(received) == len(detail["outbox"])
    assert client.get(f"/api/ui/alerts/{alert_id}?ns=live").status_code == 404

    # Same fixture again: identical identifiers and content (deterministic replay).
    client.post("/api/ui/replay/start", json={"fixture": "03-text-arrives-later-multi-label.jsonl", "speed": 0}, headers=CSRF)
    assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["state"] == "finished")
    again = client.get(f"/api/ui/alerts/{alert_id}?ns=test").json()
    assert [r["envelope"] for r in again["revisions"]] == [r["envelope"] for r in detail["revisions"]]

    # What became of the text for the radio: the interface is told the limits it explains the
    # result with, and the list says how many messages a warning has and whether that is all.
    assert again["aux"] == {"mode": "disabled", "part_utf8_bytes": 180, "max_utf8_bytes": 200, "reserved_utf8_bytes": 20,
                            "max_parts": 4, "target_parts": 2}  # fmt: skip
    assert client.get("/api/ui/alerts?ns=test").json()["items"][0]["processor_result"] is None
    answer = {"status": "over_budget", "summary": "Erste Nachricht.", "parts": ["Erste Nachricht.", "Zweite Nachricht."],
              "parts_needed": 5, "incomplete": True}  # fmt: skip
    with runtime.testbench.db.write() as conn:
        conn.execute("INSERT INTO processor_jobs (job_id, alert_id, revision, input_sha256, aux_mode, state, created_at, updated_at)"
                     " VALUES ('job-1', ?, 99, '', 'enabled', 'done', '2026-12-26T10:00:00Z', '2026-12-26T10:00:00Z')", (alert_id,))  # fmt: skip
        conn.execute("INSERT INTO processor_results (job_id, received_at, response, status, valid, disposition, summary)"
                     " VALUES ('job-1', '2026-12-26T10:00:01Z', ?, 'over_budget', 1, 'forwarded', 'Erste Nachricht.')",
                     (json.dumps(answer),))  # fmt: skip
    assert client.get("/api/ui/alerts?ns=test").json()["items"][0]["processor_result"] == {"status": "over_budget", "parts": 2, "parts_needed": 5}
    listed = client.get("/api/ui/processor?ns=test").json()
    assert listed["limits"]["max_parts"] == 4 and listed["limits"]["target_parts"] == 2
    assert listed["jobs"][0]["parts"] == ["Erste Nachricht.", "Zweite Nachricht."] and listed["jobs"][0]["parts_needed"] == 5

    # Debug bundle: complete, replayable, anonymised.
    bundle = client.get(f"/api/ui/export/alert/{alert_id}?ns=test")
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        exported = archive.read("alert.json").decode("utf-8")
        assert "mh-dab-web" not in exported and "gateway-redacted" in exported
        assert any(n.startswith("artifacts/") and n.endswith(".fic") for n in archive.namelist())
        assert len(json.loads(exported)["revisions"]) == len(detail["revisions"])

    client.post("/api/ui/replay/reset", json={}, headers=CSRF)
    assert client.get("/api/ui/alerts?ns=test").status_code == 404


def test_simulation_from_pasted_text_is_marked_as_simulation(app_client):
    client, runtime = app_client
    login(client)
    text = "Simulierte Meldung für die Entwicklung. Bitte nicht weitergeben."
    assert client.post("/api/ui/simulate", json={"text": text, "stage": 0, "codes": ["nonsense"]}, headers=CSRF).status_code == 409
    assert client.post("/api/ui/simulate", json={"text": text, "stage": 9}, headers=CSRF).status_code == 409
    ok = client.post("/api/ui/simulate", json={"text": text, "stage": 0, "codes": ["Z1:92C"]}, headers=CSRF)
    assert ok.status_code == 200
    assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["state"] == "finished")
    alerts = client.get("/api/ui/alerts?ns=test").json()["items"]
    assert len(alerts) == 1 and alerts[0]["mode"] == "simulation"
    detail = client.get(f"/api/ui/alerts/{alerts[0]['alert_id']}?ns=test").json()
    last = detail["revisions"][-1]["envelope"]
    assert last["mode"] == "simulation" and last["warning"]["original_text"] == text
    assert last["source"]["channel"] is None  # nothing about a real channel is claimed
    assert client.get("/api/ui/alerts?ns=live").json()["total"] == 0
    assert runtime.db.scalar("SELECT COUNT(*) FROM alert_instances") == 0


def test_location_tool_and_region(app_client):
    client, _ = app_client
    login(client, role="viewer", password=VIEWER)
    by_code = client.get("/api/ui/location?code=Z10:B736BB").json()
    assert by_code["presentation"] == "2366-7443-8484" and by_code["relevance"] == "outside"
    assert client.get("/api/ui/location?code=2366-7443-8484").json()["code"] == "Z10:B736BB"
    frankfurt = client.get("/api/ui/location?lat=50.11&lon=8.68").json()
    assert frankfurt["zone"] == 1 and frankfurt["relevance"] == "intersects"
    assert client.get("/api/ui/location?code=Z99:1").status_code == 422
    assert client.get("/api/ui/region").json()["name"] == "Hessen"


def test_one_search_field_takes_place_coordinates_or_code(app_client):
    """The operator types what he knows; location codes are translated in both directions."""
    client, _ = app_client
    login(client, role="viewer", password=VIEWER)
    place = client.get("/api/ui/location", params={"q": "kassel"}).json()
    assert place["kind"] == "place" and place["place"]["name"] == "Kassel" and place["place"]["state"] == "Hessen"
    assert place["relevance"] == "intersects" and place["code"].startswith("Z1:") and len(place["digits"]) == 6
    several = client.get("/api/ui/location", params={"q": "Frankfurt"}).json()
    assert several["place"]["name"] == "Frankfurt am Main"
    assert "Frankfurt (Oder)" in [p["name"] for p in several["alternatives"]]

    for text in ("50.11, 8.68", "50,11 8,68", "50.11;8.68", "50.11° N 8.68° O"):
        point = client.get("/api/ui/location", params={"q": text}).json()
        assert point["kind"] == "coordinates" and point["point"] == {"lat": 50.11, "lon": 8.68}, text
        assert point["area"]["label"] == "Raum Frankfurt am Main (Hessen)", text

    for text in ("Z10:B736BB", "z10:b736bb", " Z 10 : B736BB ", "2366-7443-8484", "236674438484"):
        code = client.get("/api/ui/location", params={"q": text}).json()
        assert code["kind"] == "code" and code["code"] == "Z10:B736BB", text
        assert code["area"]["label"] == "Raum London (Vereinigtes Königreich)" and code["relevance"] == "outside"
        assert code["area"]["region_distance_km"] > 400

    assert client.get("/api/ui/location", params={"q": "qqzzqq"}).status_code == 404
    assert client.get("/api/ui/location", params={"q": "99.0, 8.0"}).status_code == 422
    assert client.get("/api/ui/location").status_code == 400


def test_map_data_comes_from_the_gateway_only(app_client):
    client, runtime = app_client
    for path in ("/api/ui/map", "/map/basemap.json", "/map/tiles/light/8/134/86", "/api/ui/places?s=50&w=8&n=51&e=9"):
        assert client.get(path).status_code == 401, path
    login(client, role="viewer", password=VIEWER)

    config = client.get("/api/ui/map").json()
    assert config["tiles"] is True and config["region"]["name"] == "Hessen" and config["region"]["precision"] == "outline"
    basemap = client.get("/map/basemap.json")
    assert basemap.status_code == 200 and len(basemap.json()["states"]) == 16
    assert "max-age" in basemap.headers["cache-control"]
    places = client.get("/api/ui/places?s=50.0&w=8.5&n=50.2&e=8.8").json()["items"]
    assert places[0]["name"] == "Frankfurt am Main"
    assert client.get("/api/ui/places?s=51&w=8&n=50&e=9").status_code == 400

    requested = []
    image = b"\x89PNG\r\n\x1a\n" + b"\x00" * 4000

    def tile_server(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=image if "/8/134/86" in str(request.url) else b"\x89PNG\r\n\x1a\n" + b"\x00" * 90)

    runtime.tiles._httpx_transport = httpx.MockTransport(tile_server)
    tile = client.get("/map/tiles/light/8/134/86")
    assert tile.status_code == 200 and tile.content == image and tile.headers["content-type"] == "image/png"
    assert client.get("/map/tiles/light/8/134/86").content == image and len(requested) == 1  # second one from disk
    assert requested == ["https://tile.meshhessenclient.de/osm/8/134/86.png"]
    assert client.get("/map/tiles/light/13/4148/2817").status_code == 204  # flat tile: outlines instead
    assert client.get("/map/tiles/light/3/99/0").status_code == 204 and len(requested) == 2
    assert client.get("/map/tiles/light/x/1/1").status_code == 422


def test_every_setting_comes_with_its_explanation_and_its_preset(app_client):
    """The settings page explains itself: no value without a word on what it does."""
    client, _ = app_client
    login(client)
    data = client.get("/api/ui/settings").json()
    for key in data["values"]:
        assert len(data["help"].get(key, "")) > 40, key
        assert key in data["defaults"], key
    for key in data["fixed"]:
        assert data["help"].get(key), key
    assert data["defaults"]["decoder.channel"] == "5C" and data["defaults"]["receiver.location"] == ""
    assert {"id": "5C", "hz": 178_352_000} in data["channels"] and len(data["channels"]) == 38
    # Examples of addresses belong into these texts, not into the scripts of the page.
    assert "https://" in data["help"]["bot.url"]


def test_position_of_the_antenna_stays_inside_the_gateway(app_client):
    """It is validated like any setting, but neither logged nor exported."""
    client, runtime = app_client
    login(client)

    def put(value):
        return client.put("/api/ui/settings", json={"values": {"receiver.location": value}}, headers=CSRF)

    assert put("Fulda").status_code == 422 and put("95, 8").status_code == 422
    assert put("50,5558; 9,6808").status_code == 200
    assert client.get("/api/ui/settings").json()["values"]["receiver.location"] == "50.55580, 9.68080"
    audit = json.dumps(client.get("/api/ui/audit").json(), ensure_ascii=False)
    assert "receiver.location" in audit and "50.55" not in audit and "9.68" not in audit
    export = client.get("/api/ui/export/diagnostics")
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        everything = "".join(archive.read(name).decode("utf-8", "replace") for name in archive.namelist())
    assert "50.55" not in everything and "9.6808" not in everything
    status = json.dumps(client.get("/api/ui/status").json())
    assert "50.55" not in status
    # Nothing of it reaches the events either: the envelope has no place for it.
    assert put("").status_code == 200


def test_bundled_towers_ship_with_the_package():
    from dabgw import transmitters

    assert (ROOT / "gateway" / "dabgw" / "geodata" / "towers.tsv").is_file() and len(transmitters.towers()) > 900


def test_waterfall_has_no_past_without_a_decoder(app_client):
    client, _ = app_client
    login(client)
    past = client.get("/api/ui/rf/waterfall").json()
    assert past["rows"] == [] and past["bins"] == 512 and past["db_min"] == -40.0 and past["step_s"] == 5.0
    assert client.get("/api/ui/rf/waterfall").status_code == 200


def test_tile_address_is_a_validated_setting(app_client):
    client, _ = app_client
    login(client)

    def put(value):
        return client.put("/api/ui/settings", json={"values": {"ui.map_tile_url": value}}, headers=CSRF)

    for bad in ("ftp://tiles/{z}/{x}/{y}.png", "https://tiles.example/{z}/{x}.png", "https://tiles.example/{z}/{x}/{y}/{q}",
                "https://tiles.example/{z}/{x}/{y}.png\nX-Evil: 1", "javascript:alert(1)//{z}{x}{y}"):  # fmt: skip
        assert put(bad).status_code == 422, bad
    assert put("https://tiles.example/osm/{z}/{x}/{y}.png").status_code == 200
    assert client.get("/api/ui/map").json()["tiles"] is True
    assert put("").status_code == 200  # the light address is the switch: outlines only
    assert client.get("/api/ui/map").json()["tiles"] is False
    assert client.get("/map/tiles/dark/8/134/86").status_code == 204  # and nothing is fetched


def test_warnings_carry_a_plain_language_area(app_client):
    client, _ = app_client
    login(client)
    paris = ["Z1:894090", "Z1:894091", "Z1:894094", "Z1:894095"]
    assert client.post("/api/ui/simulate", json={"text": "", "stage": 0, "codes": paris}, headers=CSRF).status_code == 200
    assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["state"] == "finished")
    listing = client.get("/api/ui/alerts?ns=test").json()
    assert listing["region_name"] == "Hessen"
    item = listing["items"][0]
    assert item["area"]["label"] == "Raum Paris (Frankreich)" and item["relevance"] == "outside"
    detail = client.get(f"/api/ui/alerts/{item['alert_id']}?ns=test").json()
    assert detail["instance"]["area"]["cells"] == 4
    # A reading aid of the interface: the event for the bot is unchanged and carries no place name.
    area = detail["revisions"][0]["envelope"]["warning"]["area"]
    assert area["location_codes"] == paris and area["description"] is None and "label" not in area


def test_function_test_alerts_can_be_kept_out_of_the_list(app_client):
    client, _ = app_client
    login(client)
    paris = ["Z1:894090", "Z1:894091", "Z1:894094", "Z1:894095"]
    assert client.post("/api/ui/simulate", json={"text": "", "stage": 0, "codes": paris}, headers=CSRF).status_code == 200
    assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["state"] == "finished")
    everything = client.get("/api/ui/alerts?ns=test").json()
    assert everything["total"] == 1 and everything["function_tests"] == 1 and everything["function_tests_hidden"] == 0
    assert "function_test" in everything["items"][0]["flags"]
    hidden = client.get("/api/ui/alerts?ns=test&function_test=hide").json()
    assert hidden["total"] == 0 and hidden["items"] == [] and hidden["function_tests_hidden"] == 1
    only = client.get("/api/ui/alerts?ns=test&function_test=only").json()
    assert only["total"] == 1
    assert client.get("/api/ui/alerts?ns=test&function_test=maybe").status_code == 400

    # "Test or live" as an operator means it: the function test is signalled as real, but it is a test.
    def listed(category):
        data = client.get(f"/api/ui/alerts?ns=test&category={category}").json()
        return data["total"], data["function_tests_hidden"]

    assert listed("default") == (0, 1)
    assert listed("live") == (0, 1)  # not under "live", although signalled with a real stage
    assert listed("test") == (1, 0)
    assert listed("function_test") == (1, 0)
    assert listed("unknown") == (0, 1)
    assert listed("all") == (1, 0)
    assert client.get("/api/ui/alerts?ns=test&test=actual").json()["total"] == 1  # the signalled status as it is
    assert client.get("/api/ui/alerts?ns=test&category=whatever").status_code == 400
    summary = client.get("/api/ui/status").json()["function_test"]  # the live receiver has seen none
    assert summary == {"last_at": None, "total": 0, "last_24h": 0}


def test_categories_keep_real_and_stage_7_alerts_apart_from_the_function_test(app_client):
    client, _ = app_client
    login(client)

    def simulate(stage, codes):
        assert client.post("/api/ui/simulate", json={"text": "", "stage": stage, "codes": codes}, headers=CSRF).status_code == 200
        assert wait_for(lambda: client.get("/api/ui/replay/fixtures").json()["status"]["state"] == "finished")

    def stages(category):
        items = client.get(f"/api/ui/alerts?ns=test&category={category}").json()["items"]
        return sorted((i["stage_raw"], "function_test" in i["flags"]) for i in items)

    simulate(0, ["Z1:87BDAB"])  # a real alert for Frankfurt
    assert stages("default") == [(0, False)] and stages("live") == [(0, False)] and stages("test") == []
    client.post("/api/ui/replay/reset", json={}, headers=CSRF)
    simulate(7, ["Z1:87BDAB"])  # a signalled test (stage 7)
    assert stages("test") == [(7, False)] and stages("live") == [] and stages("default") == [(7, False)]
    assert stages("function_test") == []


def test_rejected_events_can_be_set_aside_but_are_never_deleted(app_client):
    client, runtime = app_client
    login(client)
    with runtime.db.write() as conn:
        for n in range(3):
            conn.execute(
                "INSERT INTO outbox (event_id, alert_id, revision, event_type, payload, payload_sha256, state, attempts,"
                " created_at, last_error) VALUES (?, ?, 1, 'warning.observed', '{}', 'x', 'dead_letter', 0, ?, 'local schema')",
                (f"00000000-0000-4000-8000-00000000000{n}", f"10000000-0000-4000-8000-00000000000{n}", "2026-12-22T17:15:01.000Z"),
            )
    assert any(a["code"] == "dead_letter" for a in client.get("/api/ui/status").json()["alarms"])
    one = client.post("/api/ui/outbox/set-aside", json={"event_id": "00000000-0000-4000-8000-000000000000"}, headers=CSRF)
    assert one.status_code == 200 and one.json()["changed"] == 1
    assert client.post("/api/ui/outbox/set-aside", json={"event_id": "00000000-0000-4000-8000-000000000000"},
                       headers=CSRF).status_code == 409  # fmt: skip
    rest = client.post("/api/ui/outbox/set-aside", json={}, headers=CSRF)
    assert rest.json()["changed"] == 2
    worker = client.get("/api/ui/outbox").json()["worker"]
    assert worker["dead_letter"] == 0 and worker["set_aside"] == 3
    assert runtime.db.scalar("SELECT COUNT(*) FROM outbox") == 3  # still there
    assert not any(a["code"] == "dead_letter" for a in client.get("/api/ui/status").json()["alarms"])
    assert runtime.db.scalar("SELECT COUNT(*) FROM audit_events WHERE action = 'outbox_set_aside'") == 3

    client.post("/api/ui/logout", json={}, headers=CSRF)
    login(client, role="viewer", password=VIEWER)
    assert client.post("/api/ui/outbox/set-aside", json={}, headers=CSRF).status_code == 403


def test_status_distinguishes_no_reception_from_no_alarm(app_client):
    client, _ = app_client
    login(client)
    status = client.get("/api/ui/status").json()
    assert status["receiver"]["asa_state"] == "unknown"  # no decoder: never "no alarm"
    assert status["receiver"]["receiver_state"] in ("starting", "no_signal")
    assert status["bot"]["token_set"] is True and status["database"]["integrity"] == "ok"
    codes = {a["code"] for a in status["alarms"]}
    assert "no_admin" not in codes
    series = client.get("/api/ui/rf/series?range=15m").json()
    assert series["range"] == "15m" and "points" in series
    csv_export = client.get("/api/ui/rf/series?range=15m&format=csv")
    assert csv_export.status_code == 200 and csv_export.text.startswith("time_utc,ts,snr_db")
    # No decoder, no picture of the signal - said in words, not as an error.
    signal = client.get("/api/ui/rf/signal").json()
    assert signal["available"] is False and "Decoder" in signal["reason"]


def test_processor_test_goes_to_the_configured_processor_only(app_client):
    client, _ = app_client
    login(client)
    result = client.post("/api/ui/processor/test", json={"text": "Gefahr in Musterstadt."}, headers=CSRF).json()
    assert result["ok"] is False and "request" in result  # no processor is running in this test
    assert result["request"]["alert"]["mode"] == "simulation"
    assert client.post("/api/ui/processor/test", json={"text": ""}, headers=CSRF).status_code == 400
