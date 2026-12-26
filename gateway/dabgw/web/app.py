"""HTTP API and static files of the diagnostic interface.

Everything here reads state and the database; the only writers are settings
(with audit), the outbox requeue and the test namespace. There is no endpoint
that could make anything transmit, no shell, and no way for a viewer to make
the gateway call arbitrary URLs.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

import base64

from .. import __version__, geo, signalview, store, transmitters
from ..config import DEFAULTS, EDITABLE, PRIVATE, RECEPTION_AFFECTING, Settings, parse_location
from ..db import Database
from ..fic import location
from ..fic.location import LocationCodeError
from ..runtime import Runtime
from ..settings_help import HELP as SETTINGS_HELP
from ..util import BAND_III_HZ, redact, rfc3339
from .auth import COOKIE, CSRF_HEADER, CSRF_VALUE, Auth

STATIC_DIR = Path(__file__).parent / "static"
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
MAX_BODY = 64 * 1024


def create_app(runtime: Runtime, manage_runtime: bool = True, loop_watchdog: bool = False) -> FastAPI:
    settings = runtime.settings
    auth = Auth(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if manage_runtime:
            await runtime.start(loop_watchdog=loop_watchdog)
        try:
            yield
        finally:
            if manage_runtime:
                await runtime.stop()

    app = FastAPI(title="MeshHessen DAB+ Warning Gateway", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)  # fmt: skip
    app.state.runtime = runtime
    app.state.auth = auth

    # ------------------------------------------------------------------ plumbing

    @app.middleware("http")
    async def security(request: Request, call_next):
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
                return JSONResponse({"detail": "missing request header"}, status_code=403)
            length = request.headers.get("content-length")
            if length is not None and length.isdigit() and int(length) > MAX_BODY:
                return JSONResponse({"detail": "request too large"}, status_code=413)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def remote(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def need(request: Request, admin: bool = False) -> str:
        role = auth.role(request.cookies.get(COOKIE))
        if role is None:
            raise HTTPException(401, "Anmeldung erforderlich")
        if admin and role != "admin":
            raise HTTPException(403, "nur für Administratoren")
        return role

    def namespace(ns: str) -> Database:
        if ns == "live":
            return runtime.db
        if ns == "test":
            if runtime.testbench.db is None:
                raise HTTPException(404, "Test-Namespace ist leer")
            return runtime.testbench.db
        raise HTTPException(400, "ns muss live oder test sein")

    async def body(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "request too large")
        try:
            data = json.loads(raw or b"{}")
        except ValueError as exc:
            raise HTTPException(400, "JSON erwartet") from exc
        if not isinstance(data, dict):
            raise HTTPException(400, "JSON-Objekt erwartet")
        return data

    def rows(result) -> list[dict[str, Any]]:
        return [dict(r) for r in result]

    # ------------------------------------------------------------------ health, static

    @app.get("/healthz")
    async def healthz():
        """Process *and* data flow. Used by the container health check; no details, no secrets."""
        status = runtime.pipeline.status()
        tick_age = runtime.pipeline.clock.monotonic() - runtime.pipeline.last_tick_mono
        healthy = runtime.integrity == "ok" and tick_age < 15
        payload = {
            "status": "ok" if healthy else "unhealthy",
            "core_loop_age_s": round(tick_age, 1),
            "receiver_state": status["receiver_state"],
            "asa_state": status["asa_state"],
            "database": runtime.integrity == "ok",
        }
        return JSONResponse(payload, status_code=200 if healthy else 503)

    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/static/{name}")
    async def static(name: str):
        path = (STATIC_DIR / name).resolve()
        if path.parent != STATIC_DIR.resolve() or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    # ------------------------------------------------------------------ map background

    @app.get("/map/tiles/{style}/{z}/{x}/{y}")
    async def map_tile(request: Request, style: str, z: int, x: int, y: int):
        """Background tile from the gateway's own cache; the gateway asks the tile server."""
        need(request)
        tile = await runtime.tiles.get(style, z, x, y)
        if tile is None:
            # "No map data here" is a normal answer, not a fault: the outlines show instead.
            return Response(status_code=204, headers={"Cache-Control": "private, max-age=600"})
        return Response(tile[0], media_type=tile[1], headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/map/basemap.json")
    async def map_basemap(request: Request):
        """Bundled outlines (countries, German states). Shown where no tile is available."""
        need(request)
        data = geo.basemap_bytes()
        if data is None:
            raise HTTPException(404, "keine Umrisse vorhanden")
        return Response(data, media_type="application/json", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/ui/places")
    async def map_places(request: Request, s: float, w: float, n: float, e: float, limit: int = 14):
        """Largest places in a map section; labels for the map where no tile is available."""
        need(request)
        if not (-90 <= s < n <= 90 and -180 <= w < e <= 180):
            raise HTTPException(400, "ungültiger Kartenausschnitt")
        found = geo.default_gazetteer().within(s, w, n, e, limit=max(1, min(limit, 40)))
        return {"items": [p.to_json() for p in found]}

    @app.get("/api/ui/map")
    async def map_config(request: Request):
        need(request)
        reg = runtime.pipeline.lifecycle.region
        return {
            "tiles": runtime.tiles.enabled(),
            "tile_status": runtime.tiles.status(),
            "attribution": str(settings.get("ui.map_attribution") or ""),
            "max_zoom": int(settings.get("ui.map_max_zoom")),
            "region": {"name": reg.name, "geojson": reg.geojson, "precision": reg.precision,
                       "tolerance_km": reg.tolerance_km},
        }

    # ------------------------------------------------------------------ session

    @app.get("/api/ui/session")
    async def session(request: Request):
        return {
            "role": auth.role(request.cookies.get(COOKIE)),
            "logged_in": auth.session(request.cookies.get(COOKIE)) is not None,
            "roles_available": auth.roles_available(),
            "version": __version__,
            "gateway_id": runtime.pipeline.gateway_id,
            "timezone": settings.get("ui.timezone"),
        }

    @app.post("/api/ui/login")
    async def login(request: Request):
        data = await body(request)
        who = remote(request)
        wait = auth.locked(who)
        if wait > 0:
            raise HTTPException(429, f"zu viele Fehlversuche, bitte {int(wait) + 1} s warten")
        role = str(data.get("role") or "")
        created = auth.login(role, str(data.get("password") or ""), who)
        if created is None:
            runtime.audit("unknown", role or "-", "login_failed", {}, who)
            await asyncio.sleep(0.5)
            raise HTTPException(401, "Anmeldung fehlgeschlagen")
        runtime.audit(role, role, "login", {}, who)
        response = JSONResponse({"role": created.role})
        response.set_cookie(
            COOKIE, created.token, httponly=True, samesite="strict", secure=bool(settings.get("ui.secure_cookie")),
            max_age=int(float(settings.get("ui.session_hours")) * 3600), path="/",
        )  # fmt: skip
        return response

    @app.post("/api/ui/logout")
    async def logout(request: Request):
        auth.logout(request.cookies.get(COOKIE))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    # ------------------------------------------------------------------ dashboard, live data

    @app.get("/api/ui/status")
    async def status(request: Request):
        need(request)
        return runtime.status()

    @app.get("/api/ui/live")
    async def live(request: Request):
        """Server-sent events, one sample per second. Built from memory only."""
        need(request)

        async def stream():
            last_ts = None
            while True:
                if await request.is_disconnected():
                    break
                sample = runtime.metrics.live[-1] if runtime.metrics.live else None
                if sample is not None and sample["ts"] != last_ts:
                    last_ts = sample["ts"]
                    receiver = runtime.pipeline.status()
                    event = {
                        "sample": sample,
                        "receiver_state": receiver["receiver_state"],
                        "asa_state": receiver["asa_state"],
                        "fib_crc_error_ratio": receiver["fib_crc_error_ratio"],
                        "open_alerts": len(receiver["open_alerts"]),
                        "outbox_pending": store.outbox_counts(runtime.db)[store.OUTBOX_PENDING],
                    }
                    yield f"data: {json.dumps(event)}\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.get("/api/ui/rf/series")
    async def rf_series(request: Request, range: str = "15m", format: str = "json"):  # noqa: A002
        need(request)
        data = runtime.metrics.series(range)
        if format == "csv":
            buffer = io.StringIO()
            fields = ["time_utc", "ts", "snr_db", "snr_min", "snr_max", "snr_median", "signal_dbfs",
                      "freq_offset_hz", "gain_db", "fib_ok", "fib_crc_failed", "rf_locked", "ews_seen"]  # fmt: skip
            writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for point in data["points"]:
                writer.writerow({"time_utc": rfc3339(datetime.fromtimestamp(point["ts"], timezone.utc)), **point})
            return Response(
                buffer.getvalue(), media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="rf-{range}.csv"'},
            )  # fmt: skip
        return data

    @app.get("/api/ui/rf/signal")
    async def rf_signal(request: Request, anchor: str = ""):
        """Live picture of the signal (spectrum, impulse response, constellation). Diagnostics.

        ``anchor`` ("latitude, longitude"): where the viewer takes the strongest transmitter
        to stand; the answer then says which towers the other paths can come from. It counts
        only while no listed transmitter identifies itself (``site.anchor.by`` says which of
        the two the answer rests on: "tii" or "viewer").
        """
        need(request)
        if runtime.adapter is None:
            return {"available": False, "reason": "Kein Decoder angeschlossen (Betrieb ohne Empfänger)."}
        try:
            snapshot = dict(await runtime.adapter.signal_snapshot())
        except Exception as exc:  # a picture that cannot be drawn must never become an error of the service
            return {"available": False, "reason": redact(f"Signalbild nicht lesbar: {type(exc).__name__}")}
        receiver = runtime.pipeline.status()
        snapshot.update(channel=receiver["channel"], frequency_hz=receiver["frequency_hz"])
        if snapshot.get("available"):
            # Names, distances and the assignment of paths, as far as list and position allow.
            table, problems, source = transmitter_table()
            snapshot["site"] = transmitters.picture(
                parse_location(str(settings.get("receiver.location"))), table, snapshot.get("tii"),
                (snapshot.get("impulse") or {}).get("paths"), parse_location(anchor[:60]),
            )
            snapshot["site"]["problems"] = problems
            snapshot["site"]["listed"] = len(table)
            snapshot["site"]["list"] = source
        return snapshot

    _table_cache: dict[str, Any] = {"key": None, "value": ([], [])}

    def transmitter_table() -> tuple[list, list, str | None]:
        """The list of transmitters, read again only when its file changed.

        The operator's own list wins. Without one, the list that ships with the gateway for
        the received channel is used (transmitters, source); source says which it was.
        """
        own = Path(str(settings.get("receiver.transmitters_file")))
        path, source = (own, "eigene") if own.is_file() else (transmitters.bundled(str(settings.get("decoder.channel"))), "mitgelieferte")
        if path is None:
            return [], [], None
        try:
            key = (str(path), path.stat().st_mtime_ns)
        except OSError:
            key = (str(path), None)
        if _table_cache["key"] != key:
            _table_cache["key"], _table_cache["value"] = key, transmitters.load(path)
        found, problems = _table_cache["value"]
        return found, problems, source

    @app.get("/api/ui/rf/waterfall")
    async def rf_waterfall(request: Request):
        """Spectra kept over the last hour, oldest first: the past of the waterfall."""
        need(request)
        rows = list(runtime.adapter.signal_history) if runtime.adapter is not None else []
        return {
            "bins": signalview.SPECTRUM_BINS,
            "db_min": signalview.WATERFALL_MIN_DB,
            "db_max": signalview.WATERFALL_MAX_DB,
            "step_s": float(settings.get("decoder.signal_history_step_s")),
            "rows": [[round(at, 1), base64.b64encode(row).decode("ascii")] for at, row in rows],
        }

    @app.get("/api/ui/ensemble")
    async def ensemble(request: Request):
        need(request)
        return {
            "fic": runtime.pipeline.fic.ensemble.to_json(),
            "journaline_services": [f"{s:04X}" for s in runtime.pipeline.fic.ensemble.journaline_services()],
            "backend_services": runtime.adapter.services() if runtime.adapter else [],
            "tii": (runtime.pipeline.backend or {}).get("tii"),
            "note": "TII nennt empfangene Senderkennungen; das ist keine Standortbestimmung.",
        }

    # ------------------------------------------------------------------ warnings

    @app.get("/api/ui/alerts")
    async def alerts(
        request: Request, ns: str = "live", q: str = "", phase: str = "", test: str = "", content: str = "",
        relevance: str = "", scope: str = "", since: str = "", until: str = "", limit: int = 100, offset: int = 0,
        function_test: str = "all", category: str = "",
    ):  # fmt: skip
        """List of warning instances.

        ``category`` is what an operator means by "test or live". The nationwide ASA function
        test is signalled as a real alert, yet it is a test: it counts as test here.

        ``default``        everything but the function test
        ``live``           signalled as real, without the function test
        ``test``           signalled as test (stage 7), or the function test
        ``function_test``  the function test only
        ``unknown``        test status unknown
        ``all`` or empty   no restriction

        ``test`` filters on the signalled status as it is (``actual`` includes the function
        test); ``function_test`` (all | hide | only) can be combined with it.
        """
        need(request)
        db = namespace(ns)
        if function_test not in ("all", "hide", "only"):
            raise HTTPException(400, "function_test: all, hide oder only")
        if category not in ("", "all", "default", "live", "test", "function_test", "unknown"):
            raise HTTPException(400, "category: default, live, test, function_test, unknown oder all")
        where, params = ["1=1"], []
        for column, value in (("i.phase", phase), ("i.test_status", test), ("i.content_status", content),
                              ("i.relevance", relevance), ("i.scope", scope)):  # fmt: skip
            if value:
                where.append(f"{column} = ?")
                params.append(value)
        if since:
            where.append("i.first_seen_at >= ?")
            params.append(since)
        if until:
            where.append("i.first_seen_at <= ?")
            params.append(until)
        if q:
            like = f"%{q[:200]}%"
            where.append(
                "(i.alert_id LIKE ? OR i.runtime LIKE ? OR EXISTS (SELECT 1 FROM alert_revisions r"
                " WHERE r.alert_id = i.alert_id AND r.original_text LIKE ?))"
            )
            params += [like, like, like]
        function_tests = db.scalar(
            f"SELECT COUNT(*) FROM alert_instances i WHERE {' AND '.join(where)} AND i.flags LIKE ?",
            (*params, store.FUNCTION_TEST_LIKE),
        )
        if function_test != "all":
            where.append("i.flags LIKE ?" if function_test == "only" else "i.flags NOT LIKE ?")
            params.append(store.FUNCTION_TEST_LIKE)
        category_sql = {
            "default": "i.flags NOT LIKE ?",
            "live": "(i.test_status = 'actual' AND i.flags NOT LIKE ?)",
            "test": "(i.test_status = 'test' OR i.flags LIKE ?)",
            "function_test": "i.flags LIKE ?",
            "unknown": "(i.test_status = 'unknown' AND i.flags NOT LIKE ?)",
        }.get(category)
        if category_sql:
            where.append(category_sql)
            params.append(store.FUNCTION_TEST_LIKE)
        hides_function_tests = function_test == "hide" or category in ("default", "live", "unknown")
        limit, offset = max(1, min(limit, 500)), max(0, offset)
        sql = (
            "SELECT i.*, (SELECT r.original_text FROM alert_revisions r WHERE r.alert_id = i.alert_id"
            " ORDER BY r.revision DESC LIMIT 1) AS original_text,"
            " (SELECT COUNT(*) FROM outbox o WHERE o.alert_id = i.alert_id AND o.state = 'pending') AS pending,"
            " (SELECT COUNT(*) FROM outbox o WHERE o.alert_id = i.alert_id AND o.state = 'delivered') AS delivered,"
            " (SELECT COUNT(*) FROM outbox o WHERE o.alert_id = i.alert_id AND o.state IN ('dead_letter','conflict'))"
            " AS failed,"
            " (SELECT COUNT(*) FROM outbox o WHERE o.alert_id = i.alert_id AND o.state = 'set_aside') AS set_aside,"
            " (SELECT j.state FROM processor_jobs j WHERE j.alert_id = i.alert_id ORDER BY j.revision DESC LIMIT 1)"
            " AS processor_state,"
            # The newest result of the processor for this alert: how many radio messages, complete or not.
            " (SELECT r.response FROM processor_results r JOIN processor_jobs j ON j.job_id = r.job_id"
            " WHERE j.alert_id = i.alert_id AND r.valid = 1 ORDER BY r.id DESC LIMIT 1) AS processor_response"
            f" FROM alert_instances i WHERE {' AND '.join(where)} ORDER BY i.first_seen_at DESC LIMIT ? OFFSET ?"
        )
        items = []
        for row in db.query(sql, (*params, limit, offset)):
            item = dict(row)
            runtime_info = store.loads(item.pop("runtime"), {})
            item["flags"] = store.loads(item["flags"], [])
            answer = store.loads(item.pop("processor_response", None), None)
            item["processor_result"] = None
            if isinstance(answer, dict):
                parts = [p for p in answer.get("parts") or [] if isinstance(p, str)]
                item["processor_result"] = {
                    "status": answer.get("status"),
                    "parts": len(parts) or (1 if answer.get("summary") else 0),
                    "parts_needed": answer.get("parts_needed") if isinstance(answer.get("parts_needed"), int) else None,
                }
            item["service_label"] = runtime_info.get("service_label")
            item["ensemble_label"] = runtime_info.get("ensemble_label")
            item["location_codes"] = len(runtime_info.get("codes") or [])
            item["area_scope"] = runtime_info.get("area_scope")
            item["area"] = describe(runtime_info.get("codes") or [], item.get("relevance"))
            items.append(item)
        total = db.scalar(f"SELECT COUNT(*) FROM alert_instances i WHERE {' AND '.join(where)}", tuple(params))
        return {"ns": ns, "total": total, "items": items, "region_name": runtime.pipeline.lifecycle.region.name,
                "function_tests": int(function_tests or 0),
                "function_tests_hidden": int(function_tests or 0) if hides_function_tests else 0}

    def describe(codes: list[str], relevance: str | None) -> dict[str, Any] | None:
        """Plain-language reading aid for a list of location codes (never part of an event)."""
        if not codes:
            return None
        try:
            return geo.describe_codes(codes, runtime.pipeline.lifecycle.region.rings, relevance)
        except Exception:  # a reading aid must never break a page
            return None

    def alert_detail(db: Database, alert_id: str) -> dict[str, Any]:
        instance = db.query_one("SELECT * FROM alert_instances WHERE alert_id = ?", (alert_id,))
        if instance is None:
            raise HTTPException(404, "Warninstanz nicht gefunden")
        info = dict(instance)
        info["flags"] = store.loads(info["flags"], [])
        info["runtime"] = store.loads(info["runtime"], {})
        info["area"] = describe(info["runtime"].get("codes") or [], info.get("relevance"))
        revisions = []
        for row in db.query("SELECT * FROM alert_revisions WHERE alert_id = ? ORDER BY revision", (alert_id,)):
            item = dict(row)
            item["envelope"] = store.loads(item["envelope"], {})
            item["raw"] = store.loads(item["raw"], {})
            revisions.append(item)
        frames = []
        for row in db.query("SELECT * FROM raw_frames WHERE alert_key = ? ORDER BY first_seen_at", (alert_id,)):
            item = dict(row)
            item["decoded"] = store.loads(item["decoded"], {})
            frames.append(item)
        outbox = rows(
            db.query(
                "SELECT seq, event_id, revision, event_type, state, attempts, created_at, delivered_at,"
                " last_http_status, last_error, payload_sha256 FROM outbox WHERE alert_id = ? ORDER BY seq",
                (alert_id,),
            )
        )
        attempts = rows(
            db.query(
                "SELECT a.* FROM delivery_attempts a JOIN outbox o ON o.event_id = a.event_id"
                " WHERE o.alert_id = ? ORDER BY a.id DESC LIMIT 200",
                (alert_id,),
            )
        )
        jobs = rows(db.query("SELECT * FROM processor_jobs WHERE alert_id = ? ORDER BY revision", (alert_id,)))
        results = []
        for row in db.query(
            "SELECT r.* FROM processor_results r JOIN processor_jobs j ON j.job_id = r.job_id"
            " WHERE j.alert_id = ? ORDER BY r.id",
            (alert_id,),
        ):
            item = dict(row)
            item["response"] = store.loads(item["response"])
            item["errors"] = store.loads(item["errors"], [])
            results.append(item)
        return {
            "instance": info,
            "revisions": revisions,
            "raw_frames": frames,
            "artifacts": rows(db.query("SELECT * FROM raw_artifact_refs WHERE alert_id = ? ORDER BY id", (alert_id,))),
            "outbox": outbox,
            "delivery_attempts": attempts,
            "processor_jobs": jobs,
            "processor_results": results,
            "decoder_events": rows(
                db.query("SELECT at, kind, detail FROM decoder_events WHERE alert_id = ? ORDER BY id", (alert_id,))
            ),
        }

    @app.get("/api/ui/alerts/{alert_id}")
    async def alert(request: Request, alert_id: str, ns: str = "live"):
        need(request)
        detail = alert_detail(namespace(ns), alert_id)
        detail["ns"] = ns
        detail["aux"] = aux_limits()
        detail["reception"] = []
        if ns == "live":
            started = detail["instance"]["trigger_at"] or detail["instance"]["first_seen_at"]
            try:
                ts = int(datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp())
                detail["reception"] = runtime.metrics.around(ts)
            except ValueError:
                pass
        return detail

    @app.get("/api/ui/events")
    async def events(request: Request, ns: str = "live", kind: str = "", unassigned: int = 0, limit: int = 200):
        need(request)
        db = namespace(ns)
        where, params = ["1=1"], []
        if kind:
            where.append("kind LIKE ?")
            params.append(f"{kind[:60]}%")
        if unassigned:
            where.append("alert_id IS NULL")
        items = rows(
            db.query(
                f"SELECT id, at, kind, alert_id, detail FROM decoder_events WHERE {' AND '.join(where)}"
                " ORDER BY id DESC LIMIT ?",
                (*params, max(1, min(limit, 1000))),
            )
        )
        for item in items:
            item["detail"] = store.loads(item["detail"], {})
        frames = rows(
            db.query("SELECT * FROM raw_frames WHERE alert_key = '' ORDER BY last_seen_at DESC LIMIT 100")
        )
        return {"ns": ns, "items": items, "unassigned_frames": frames}

    # ------------------------------------------------------------------ delivery, processor

    @app.get("/api/ui/outbox")
    async def outbox(request: Request, ns: str = "live", state: str = "", limit: int = 200):
        need(request)
        db = namespace(ns)
        where, params = "1=1", []
        if state:
            where, params = "state = ?", [state]
        items = rows(
            db.query(
                "SELECT seq, event_id, alert_id, revision, event_type, state, attempts, created_at, delivered_at,"
                f" last_http_status, last_error, LENGTH(payload) AS bytes FROM outbox WHERE {where}"
                " ORDER BY seq DESC LIMIT ?",
                (*params, max(1, min(limit, 1000))),
            )
        )
        worker = runtime.outbox if ns == "live" else runtime.testbench.outbox
        return {"ns": ns, "items": items, "worker": worker.status() if worker else None}

    @app.post("/api/ui/outbox/{event_id}/requeue")
    async def requeue(request: Request, event_id: str):
        role = need(request, admin=True)
        done = runtime.outbox.requeue(event_id)
        runtime.audit(role, role, "outbox_requeue", {"event_id": event_id, "done": done}, remote(request))
        if not done:
            raise HTTPException(409, "Ereignis ist nicht im Zustand dead_letter/conflict")
        return {"ok": True}

    @app.post("/api/ui/outbox/set-aside")
    async def set_aside(request: Request):
        """Mark rejected events as dealt with (one by ``event_id``, or all). Nothing is deleted."""
        role = need(request, admin=True)
        data = await body(request)
        event_id = data.get("event_id")
        if event_id is not None and not isinstance(event_id, str):
            raise HTTPException(400, "event_id: Text erwartet")
        changed = runtime.outbox.set_aside(event_id)
        runtime.audit(role, role, "outbox_set_aside", {"event_id": event_id or "all", "changed": changed}, remote(request))
        if event_id is not None and not changed:
            raise HTTPException(409, "Ereignis ist nicht im Zustand dead_letter/conflict")
        return {"ok": True, "changed": changed}

    def aux_limits() -> dict[str, Any]:
        """What a shortened warning may look like just now - the interface explains results with it."""
        aux = settings.section("aux")
        return {
            "mode": aux["mode"],
            "part_utf8_bytes": int(aux["max_utf8_bytes"]) - int(aux["reserved_utf8_bytes"]),
            "max_utf8_bytes": int(aux["max_utf8_bytes"]),
            "reserved_utf8_bytes": int(aux["reserved_utf8_bytes"]),
            "max_parts": int(aux["max_parts"]),
            "target_parts": min(int(aux["max_parts"]), int(aux["target_parts"])),
        }

    @app.get("/api/ui/processor")
    async def processor(request: Request, ns: str = "live", limit: int = 100):
        need(request)
        db = namespace(ns)
        jobs = rows(
            db.query(
                "SELECT j.*, (SELECT r.disposition FROM processor_results r WHERE r.job_id = j.job_id"
                " ORDER BY r.id DESC LIMIT 1) AS disposition,"
                " (SELECT r.summary FROM processor_results r WHERE r.job_id = j.job_id ORDER BY r.id DESC LIMIT 1)"
                " AS summary,"
                " (SELECT r.summary_utf8_bytes FROM processor_results r WHERE r.job_id = j.job_id"
                " ORDER BY r.id DESC LIMIT 1) AS summary_utf8_bytes,"
                " (SELECT r.status FROM processor_results r WHERE r.job_id = j.job_id ORDER BY r.id DESC LIMIT 1)"
                " AS result_status,"
                " (SELECT r.response FROM processor_results r WHERE r.job_id = j.job_id ORDER BY r.id DESC LIMIT 1)"
                " AS response"
                " FROM processor_jobs j ORDER BY j.created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            )
        )
        for job in jobs:
            # A result may consist of several radio messages; the list shows them all.
            answer = store.loads(job.pop("response", None), None)
            parts = answer.get("parts") if isinstance(answer, dict) else None
            job["parts"] = [p for p in parts if isinstance(p, str)] if isinstance(parts, list) else []
            needed = answer.get("parts_needed") if isinstance(answer, dict) else None
            job["parts_needed"] = needed if isinstance(needed, int) else None
        worker = runtime.aux if ns == "live" else runtime.testbench.aux
        return {"ns": ns, "jobs": jobs, "worker": worker.status() if worker else runtime.aux.status(), "limits": aux_limits()}

    @app.post("/api/ui/processor/test")
    async def processor_test(request: Request):
        role = need(request, admin=True)
        data = await body(request)
        text = str(data.get("text") or "")
        if not text.strip() or len(text) > 4000:
            raise HTTPException(400, "Text mit 1 bis 4000 Zeichen erwartet")
        runtime.audit(role, role, "processor_test", {"chars": len(text)}, remote(request))
        return await runtime.test_processor(text)

    @app.post("/api/ui/bot/test")
    async def bot_test(request: Request):
        role = need(request, admin=True)
        result = await runtime.test_bot_connection()
        runtime.audit(role, role, "bot_connection_test", {"ok": result.get("ok")}, remote(request))
        return result

    # ------------------------------------------------------------------ settings, audit

    @app.get("/api/ui/settings")
    async def get_settings(request: Request):
        role = need(request)
        return {
            "values": settings.editable_snapshot(),
            # What the software would use if nothing had been set, to show next to a changed value.
            "defaults": {key: DEFAULTS[key.split(".", 1)[0]][key.split(".", 1)[1]] for key in EDITABLE},
            "channels": [{"id": name, "hz": hz} for name, hz in BAND_III_HZ.items()],
            "help": SETTINGS_HELP,
            "reception_affecting": sorted(RECEPTION_AFFECTING),
            "editable": role == "admin",
            "secrets": {
                "bot_token": bool(Settings.bot_token()),
                "admin_password": bool(Settings.admin_password()),
                "viewer_password": bool(Settings.viewer_password()),
            },
            "fixed": {
                "decoder.url": settings.get("decoder.url"),
                "decoder.backend": settings.get("decoder.backend"),
                "bot.allow_insecure_http": settings.get("bot.allow_insecure_http"),
                "bot.local_http_hosts": ", ".join(settings.get("bot.local_http_hosts")),
                "replay.target_url": settings.get("replay.target_url") or "(simulierter Bot im Gateway)",
                "bot.max_request_bytes": settings.get("bot.max_request_bytes"),
                "asa.confirmations": settings.get("asa.confirmations"),
                "asa.content_hint_policy": settings.get("asa.content_hint_policy"),
                "relevance.region_name": settings.get("relevance.region_name"),
                "receiver.transmitters_file": settings.get("receiver.transmitters_file"),
                "decoder.signal_history_step_s": settings.get("decoder.signal_history_step_s"),
            },
        }

    @app.put("/api/ui/settings")
    async def put_settings(request: Request):
        role = need(request, admin=True)
        data = await body(request)
        changes = data.get("values")
        if not isinstance(changes, dict) or not changes:
            raise HTTPException(400, "values erwartet")
        unknown = [k for k in changes if k not in EDITABLE]
        if unknown:
            raise HTTPException(400, f"nicht änderbar: {', '.join(unknown[:5])}")
        result = runtime.update_settings(changes, role, role, remote(request))
        return JSONResponse(result, status_code=200 if result["ok"] else 422)

    @app.get("/api/ui/audit")
    async def audit(request: Request, limit: int = 200):
        need(request, admin=True)
        items = rows(runtime.db.query("SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (max(1, min(limit, 1000)),)))
        for item in items:
            item["detail"] = store.loads(item["detail"], {})
        return {"items": items}

    @app.post("/api/ui/decoder/restart")
    async def decoder_restart(request: Request):
        role = need(request, admin=True)
        if runtime.adapter is None:
            raise HTTPException(409, "kein Decoder-Backend konfiguriert")
        runtime.audit(role, role, "decoder_restart", {}, remote(request))
        await runtime.adapter.restart_backend(f"operator ({role})")
        return {"ok": True, "detail": "Neustart angefordert; der Empfang ist kurz unterbrochen"}

    # ------------------------------------------------------------------ replay, simulation

    @app.get("/api/ui/replay/fixtures")
    async def fixtures(request: Request):
        need(request)
        return {"items": runtime.testbench.fixtures(), "status": runtime.testbench.status()}

    @app.post("/api/ui/replay/start")
    async def replay_start(request: Request):
        role = need(request, admin=True)
        data = await body(request)
        speed = data.get("speed")
        result = await runtime.testbench.start_replay(
            str(data.get("fixture") or ""), float(speed) if isinstance(speed, (int, float)) else None
        )
        if not result["ok"]:
            raise HTTPException(409, result["detail"])
        runtime.audit(role, role, "replay_start", {"fixture": data.get("fixture")}, remote(request))
        return result

    @app.post("/api/ui/replay/stop")
    async def replay_stop(request: Request):
        need(request, admin=True)
        await runtime.testbench.stop()
        return runtime.testbench.status()

    @app.post("/api/ui/replay/reset")
    async def replay_reset(request: Request):
        role = need(request, admin=True)
        await runtime.testbench.reset()
        runtime.audit(role, role, "test_namespace_reset", {}, remote(request))
        return runtime.testbench.status()

    @app.post("/api/ui/simulate")
    async def simulate(request: Request):
        role = need(request, admin=True)
        data = await body(request)
        codes = data.get("codes") or []
        if not isinstance(codes, list) or len(codes) > 20 or not all(isinstance(c, str) for c in codes):
            raise HTTPException(400, "codes: Liste von höchstens 20 Location Codes")
        try:
            stage, iid = int(data.get("stage", 7)), int(data.get("iid", 1))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "stage und iid müssen Zahlen sein") from exc
        result = await runtime.testbench.simulate(str(data.get("text") or ""), stage, codes, iid)
        if not result["ok"]:
            raise HTTPException(409, result["detail"])
        runtime.audit(role, role, "simulation_start", {"stage": stage, "codes": len(codes)}, remote(request))
        return result

    @app.get("/api/ui/replay/bot")
    async def replay_bot(request: Request):
        need(request)
        bot = runtime.testbench.bot
        if bot is None:
            return {"items": [], "conflicts": []}
        return {"items": bot.event_rows(), "conflicts": [c["reason"] for c in bot.conflicts()]}

    # ------------------------------------------------------------------ tools

    _COORDINATES = re.compile(r"^\s*(-?\d{1,3}(?:[.,]\d+)?)\s*°?\s*[NS]?\s*[;,\s]\s*(-?\d{1,3}(?:[.,]\d+)?)\s*°?\s*[EOW]?\s*$",
                              re.IGNORECASE)  # fmt: skip
    _LOCATION_CODE = re.compile(r"^\s*Z\s*\d{1,2}\s*:\s*[0-9A-F]{1,6}\s*$", re.IGNORECASE)
    _PRESENTATION = re.compile(r"^\s*(DLI://)?[1-8]{4}[-\s]?[1-8]{4}[-\s]?[1-8]{4}\s*$", re.IGNORECASE)

    @app.get("/api/ui/location")
    async def location_tool(request: Request, q: str = "", code: str = "", lat: float | None = None,
                            lon: float | None = None):  # fmt: skip
        """Place, coordinates or location code - answered offline (ETSI TS 104 089, annexes A and F).

        ``q`` takes whatever the operator typed: a place name, "50.11, 8.68", ``Z1:87BDAB``
        or the entry format ``1252-8477-6411``.
        """
        need(request)
        gazetteer = geo.default_gazetteer()
        kind, place, alternatives, point = "code", None, [], None
        text = (q or code).strip()[:120]
        try:
            if text and _LOCATION_CODE.match(text):
                zone, digits = location.parse_code(re.sub(r"\s+", "", text))
            elif text and (_PRESENTATION.match(text) or text.upper().startswith("DLI")):
                zone, digits = location.parse_presentation_code(text)
            else:
                match = _COORDINATES.match(text) if text else None
                if match:
                    lat, lon = float(match.group(1).replace(",", ".")), float(match.group(2).replace(",", "."))
                elif text:
                    found = gazetteer.search(text)
                    if not found:
                        raise HTTPException(404, f"Kein Ort, keine Koordinate und kein Standortcode erkannt: {text}")
                    place, alternatives = found[0], found[1:]
                    lat, lon = place.lat, place.lon
                    kind = "place"
                if lat is None or lon is None:
                    raise HTTPException(400, "Ort, Koordinaten oder Standortcode angeben")
                if kind != "place":
                    kind = "coordinates"
                point = {"lat": lat, "lon": lon}
                zone, digits = location.encode(lat, lon)
            canonical = location.format_code(zone, digits)
            relevance = runtime.pipeline.lifecycle.region.evaluate("coded", [canonical])
            return {
                "kind": kind,
                "query": text,
                "code": canonical,
                "zone": zone,
                "digits": digits,
                "presentation": location.presentation_code(zone, digits) if len(digits) == 6 else None,
                "cells": [vars(c) for c in location.cells(zone, digits)],
                "geometry": location.to_geometry([canonical]),
                "relevance": relevance,
                "area": describe([canonical], relevance),
                "point": point,
                "place": place.to_json() if place else None,
                "alternatives": [p.to_json() for p in alternatives],
            }
        except LocationCodeError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/ui/region")
    async def region(request: Request):
        need(request)
        reg = runtime.pipeline.lifecycle.region
        return {"name": reg.name, "geojson": reg.geojson}

    # ------------------------------------------------------------------ artefacts, export

    @app.get("/api/ui/artifacts/{artifact_id}")
    async def artifact(request: Request, artifact_id: int, ns: str = "live"):
        need(request)
        db = namespace(ns)
        row = db.query_one("SELECT * FROM raw_artifact_refs WHERE id = ? AND deleted_at IS NULL", (artifact_id,))
        pipeline = runtime.pipeline if ns == "live" else runtime.testbench.pipeline
        store_ = pipeline.artifacts if pipeline else None
        if row is None or store_ is None:
            raise HTTPException(404)
        path = store_.path_of(row["rel_path"])
        if path is None:
            raise HTTPException(404)
        media = {"audio": "audio/mpeg", "fic": "application/octet-stream"}.get(row["kind"], "application/octet-stream")
        return FileResponse(path, media_type=media, filename=path.name)

    def build_alert_bundle(db: Database, alert_id: str, artifacts_root: Path | None, anonymise: bool) -> bytes:
        detail = alert_detail(db, alert_id)
        text = json.dumps(detail, ensure_ascii=False, indent=2, default=str)
        gateway_id = runtime.pipeline.gateway_id
        if anonymise:
            text = redact(text).replace(gateway_id, "gateway-redacted")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("alert.json", text)
            archive.writestr(
                "README.txt",
                "Debug-Bundle einer Warninstanz des MeshHessen DAB+ Warning Gateway.\n"
                f"Erstellt: {rfc3339(datetime.now(timezone.utc))}  Software: {__version__}\n"
                "alert.json   Instanz, alle Revisionen (Envelopes), Roh-FIGs, Zustell- und Processor-Protokoll\n"
                "artifacts/   FIC-Mitschnitt (*.fic, 32-Byte-FIBs, per Replay abspielbar) und Audio, soweit vorhanden\n"
                "Die Empfangsqualitaet ist keine Aussage ueber die Echtheit des Inhalts.\n"
                + ("Gateway-ID und Zugangsdaten wurden entfernt.\n" if anonymise else ""),
            )
            if artifacts_root is not None:
                for ref in detail["artifacts"]:
                    if ref["deleted_at"]:
                        continue
                    path = (artifacts_root / ref["rel_path"]).resolve()
                    if path.is_file() and path.stat().st_size <= 64 * 1024 * 1024:
                        archive.write(path, f"artifacts/{path.name}")
        return buffer.getvalue()

    @app.get("/api/ui/export/alert/{alert_id}")
    async def export_alert(request: Request, alert_id: str, ns: str = "live", anonymise: int = 1):
        need(request)
        db = namespace(ns)
        pipeline = runtime.pipeline if ns == "live" else runtime.testbench.pipeline
        root = pipeline.artifacts.root if pipeline and pipeline.artifacts else None
        data = await asyncio.to_thread(build_alert_bundle, db, alert_id, root, bool(anonymise))
        return Response(
            data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="alert-{alert_id[:8]}.zip"'},
        )  # fmt: skip

    def build_diagnostics(status_snapshot: dict[str, Any], series: dict[str, Any]) -> bytes:
        buffer = io.BytesIO()
        gateway_id = runtime.pipeline.gateway_id
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:

            def add(name: str, obj: Any) -> None:
                text = redact(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
                archive.writestr(name, text.replace(gateway_id, "gateway-redacted"))

            status_snapshot["bot"]["url"] = "(entfernt)" if status_snapshot["bot"]["url"] else ""
            add("status.json", status_snapshot)
            add("settings.json", settings.editable_snapshot() | {"bot.url": "(entfernt)"} | {key: "(entfernt)" for key in PRIVATE})
            add("ensemble.json", runtime.pipeline.fic.ensemble.to_json())
            add("rf-24h.json", series)
            add(
                "decoder-events.json",
                rows(runtime.db.query("SELECT at, kind, alert_id, detail FROM decoder_events ORDER BY id DESC LIMIT 2000")),
            )
            add(
                "outbox.json",
                rows(
                    runtime.db.query(
                        "SELECT seq, event_id, alert_id, revision, event_type, state, attempts, created_at,"
                        " delivered_at, last_http_status, last_error FROM outbox ORDER BY seq DESC LIMIT 1000"
                    )
                ),
            )
            add(
                "alerts.json",
                rows(runtime.db.query("SELECT * FROM alert_instances ORDER BY first_seen_at DESC LIMIT 500")),
            )
            archive.writestr(
                "README.txt",
                f"Diagnose-Export, erstellt {rfc3339(datetime.now(timezone.utc))}, Software {__version__}.\n"
                "Gateway-ID, Bot-Adresse und Zugangsdaten wurden entfernt.\n",
            )
        return buffer.getvalue()

    @app.get("/api/ui/export/diagnostics")
    async def export_diagnostics(request: Request):
        need(request)
        snapshot = runtime.status()
        series = runtime.metrics.series("24h")
        data = await asyncio.to_thread(build_diagnostics, snapshot, series)
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        return Response(
            data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="dab-gateway-diagnose-{stamp}.zip"'},
        )  # fmt: skip

    return app
