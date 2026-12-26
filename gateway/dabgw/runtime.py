"""Wiring of the gateway process.

One asyncio loop runs everything. The receive pipeline is synchronous code
called from the decoder adapter; delivery, AUX processing, telemetry, metrics
and the web interface are separate tasks that only meet at the database. A
slow or dead bot or processor therefore cannot hold up reception.

Two namespaces exist side by side:

``live``  ``gateway.sqlite``, fed by the SDR decoder, delivered to the bot.
``test``  ``test/test.sqlite``, fed by replay fixtures or simulated input,
          always ``mode = replay`` or ``simulation``, delivered to a bot
          simulated inside the gateway (or an explicitly configured test
          target). Nothing from here can reach the live bot or a radio.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import ssl
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__, store
from .auxproc import AuxWorker, build_constraints, build_request, validate_response
from .botmock.core import BotIngest
from .clock import Clock, DeterministicIds, IdGenerator, VirtualClock
from .config import PRIVATE, RECEPTION_AFFECTING, ConfigError, Settings, bot_url_security
from .contracts import PROCESSOR_REQUEST, Contracts, load_contracts
from .db import Database, open_gateway_db, open_metrics_db
from .decoder.replay import Fixture, FixtureError, apply_event, load_fixture, parse_fixture, timeline
from .decoder.scenario import Alert, Scenario
from .decoder.welle import WelleAdapter
from .fic.location import LocationCodeError, parse_code
from .metrics import MetricsRecorder
from .outbox import OutboxWorker
from .pipeline import Pipeline
from .retention import Retention
from .telemetry import TelemetrySender
from .tiles import TileProxy
from .transport import HEALTH_PATH, HttpTransport, SimulatedBotTransport, Transport
from .util import redact, rfc3339, rfc3339_ms, sha256_hex

import httpx

log = logging.getLogger(__name__)

SIMULATED_TOKEN = "simulated-bot-token"


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.data_dir = settings.data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.contracts: Contracts = load_contracts(str(settings.contracts_dir))
        self.started_at = datetime.now(timezone.utc)
        self.started_mono = time.monotonic()

        self.db: Database = open_gateway_db(self.data_dir / "gateway.sqlite")
        self.integrity = self.db.integrity_check()
        if self.integrity != "ok":
            log.error("database integrity check failed: %s", self.integrity)
        for key, value in store.load_overrides(self.db).items():
            settings.set_override(key, value, ignore_invalid=True)
        self.metrics_db: Database | None
        try:
            self.metrics_db = open_metrics_db(self.data_dir / "metrics.sqlite")
        except Exception as exc:  # metrics are expendable, warnings are not
            log.error("metrics database unavailable (%s); continuing without stored metrics", exc)
            self.metrics_db = None

        self.clock = Clock()
        self.ids = IdGenerator()
        backend = str(settings.get("decoder.backend"))
        self.pipeline = Pipeline(
            self.db, self.contracts, settings, self.clock, self.ids, "live", f"live:{backend}", data_dir=self.data_dir
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._transport: Transport | None = None
        self._transport_key: tuple | None = None
        self._stale_transports: list[Transport] = []

        bot = settings.section("bot")
        self.outbox = OutboxWorker(
            self.db, self.contracts, self._live_transport, bot["retry_max_s"], bot["auth_retry_s"],
            bot["parallel_alerts"],
        )  # fmt: skip
        self.aux = AuxWorker(
            self.db, self.contracts, settings, self.ids.new, on_enriched=self.outbox.wake,
            time_quality=self.clock.time_quality,
        )  # fmt: skip
        self.pipeline.lifecycle.in_transaction.append(self.aux.plan)
        self.pipeline.lifecycle.on_committed.append(lambda _state, _event: (self.outbox.wake(), self.aux.wake()))
        self.telemetry = TelemetrySender(
            self.pipeline, self.contracts, self._live_transport,
            lambda: store.outbox_counts(self.db)[store.OUTBOX_PENDING],
            lambda: float(settings.get("bot.status_interval_s")),
        )  # fmt: skip
        self.metrics = MetricsRecorder(self.metrics_db, self.pipeline, self.data_dir, self.db)
        self.retention = Retention(self.db, self.metrics_db, settings, self.pipeline.artifacts, self.data_dir)
        self.adapter: WelleAdapter | None = None
        if backend == "welle":
            self.adapter = WelleAdapter(self.pipeline, settings, self.pipeline.artifacts)
        self.testbench = TestBench(self)
        self.tiles = TileProxy(
            self.data_dir / "tiles",
            template=lambda style: str(settings.get("ui.map_tile_url_dark" if style == "dark" else "ui.map_tile_url") or ""),
            token=Settings.tile_token,
            token_header=lambda: str(settings.get("ui.map_tile_token_header") or ""),
            cache_mb=lambda: float(settings.get("ui.map_cache_mb")),
            cache_days=lambda: float(settings.get("ui.map_cache_days")),
            max_zoom=lambda: int(settings.get("ui.map_max_zoom")),
        )
        self._tasks: list[asyncio.Task] = []
        self._audit("system", "system", "gateway_started", {"version": __version__, "integrity": self.integrity})

    # ================================================================== tasks

    def _start_loop_watchdog(self, limit_s: float = 120.0) -> None:
        """Last line of defence against a hung process.

        The health endpoint reports a stalled processing loop, but a container
        runtime does not restart an unhealthy container. If the loop has not run
        for ``limit_s`` the process dumps its stacks and exits; the restart policy
        of the container (with its own back-off) starts it again and the open
        warning instances are reconstructed from the database.
        """
        import faulthandler
        import os
        import sys
        import threading

        def watch() -> None:
            while True:
                time.sleep(10.0)
                age = time.monotonic() - self.pipeline.last_tick_mono
                if age > limit_s:
                    sys.stderr.write(f"FATAL: processing loop stalled for {int(age)} s - exiting for a restart\n")
                    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
                    sys.stderr.flush()
                    os._exit(70)

        threading.Thread(target=watch, name="loop-watchdog", daemon=True).start()

    async def start(self, loop_watchdog: bool = False) -> None:
        self._loop = asyncio.get_running_loop()
        if loop_watchdog:
            self._start_loop_watchdog()
        runners = [self.outbox.run(), self.aux.run(), self.telemetry.run(), self.metrics.run(), self._housekeeping()]
        if self.adapter is not None:
            runners.append(self.adapter.run())
        else:
            runners.append(self._idle_ticker())
        self._tasks = [asyncio.create_task(r) for r in runners]

    async def stop(self) -> None:
        self.outbox.stop()
        self.aux.stop()
        self.telemetry.stop()
        self.metrics.stop()
        await self.testbench.shutdown()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.adapter is not None:
            await self.adapter.stop()
        await self.aux.close()
        await self.tiles.close()
        for transport in [self._transport, *self._stale_transports]:
            if transport is not None:
                with contextlib.suppress(Exception):
                    await transport.close()
        self.pipeline.close()
        self._audit("system", "system", "gateway_stopped", {})
        self.db.close()
        if self.metrics_db is not None:
            self.metrics_db.close()

    async def _idle_ticker(self) -> None:
        """Without a decoder backend the timers still have to run."""
        while True:
            await asyncio.sleep(0.5)
            self.pipeline.tick()

    async def _housekeeping(self) -> None:
        await asyncio.sleep(20)
        n = 0
        while True:
            try:
                low = self.retention.check_storage()
                if self.pipeline.fic_recorder is not None:
                    self.pipeline.fic_recorder.enabled = bool(self.settings.get("recording.fic_enabled")) and not low
                if self.adapter is not None:
                    self.adapter.suspend_recordings = low
                if n % 720 == 1:  # shortly after the start, then every six hours
                    result = await asyncio.to_thread(self.retention.run_once)
                    log.info("retention: %s", result)
                for transport in self._stale_transports:
                    with contextlib.suppress(Exception):
                        await transport.close()
                self._stale_transports.clear()
            except Exception:  # pragma: no cover
                log.exception("housekeeping failed")
            n += 1
            await asyncio.sleep(30)

    # ================================================================== bot target

    def bot_security(self) -> tuple[str | None, str | None]:
        """How the configured bot URL may be used; cached, because a name has to be resolved."""
        bot = self.settings.section("bot")
        key = (bot["url"], bot["allow_insecure_http"], tuple(bot["local_http_hosts"]))
        cached = getattr(self, "_bot_security_cache", None)
        if cached is None or cached[0] != key or time.monotonic() - cached[1] > 30:
            cached = (key, time.monotonic(), bot_url_security(*key))
            self._bot_security_cache = cached
        return cached[2]

    def bot_target_problem(self) -> str | None:
        bot = self.settings.section("bot")
        if not bot["enabled"]:
            return "disabled"
        problem = self.bot_security()[1]
        if problem:
            return problem
        if not Settings.bot_token():
            return "kein Bot-Token konfiguriert (DABGW_BOT_TOKEN_FILE)"
        if bot["ca_file"] and not Path(bot["ca_file"]).is_file():
            return f"TLS-CA-Datei nicht gefunden: {bot['ca_file']}"
        return None

    def _live_transport(self) -> tuple[Transport | None, str | None]:
        problem = self.bot_target_problem()
        if problem:
            return None, problem
        bot = self.settings.section("bot")
        token = Settings.bot_token()
        key = (bot["url"], bot["ca_file"], sha256_hex(token or ""), bot["connect_timeout_s"], bot["timeout_s"])
        if key != self._transport_key:
            try:
                transport = HttpTransport(
                    bot["url"], token, bot["ca_file"] or None, bot["connect_timeout_s"], bot["timeout_s"]
                )
            except (ssl.SSLError, OSError) as exc:
                return None, f"TLS-Konfiguration fehlerhaft: {exc}"
            if self._transport is not None:
                self._stale_transports.append(self._transport)
            self._transport, self._transport_key = transport, key
        return self._transport, None

    async def test_bot_connection(self) -> dict[str, Any]:
        transport, problem = self._live_transport()
        if transport is None:
            return {"ok": False, "detail": problem}
        reply = await transport.get(HEALTH_PATH)
        if reply.status == 200:
            return {"ok": True, "detail": "Hessenbot-API erreichbar, Token akzeptiert", "duration_ms": reply.duration_ms}
        if reply.status in (401, 403):
            return {"ok": False, "detail": f"HTTP {reply.status}: Token wird abgelehnt"}
        if reply.status is None:
            return {"ok": False, "detail": redact(reply.error or "keine Antwort")}
        return {"ok": False, "detail": f"HTTP {reply.status} auf {HEALTH_PATH}"}

    # ================================================================== settings

    def _audit(self, actor: str, role: str, action: str, detail: dict, remote: str | None = None) -> None:
        with self.db.write() as conn:
            store.audit(conn, rfc3339_ms(datetime.now(timezone.utc)), actor, role, action, detail, remote)

    def audit(self, actor: str, role: str, action: str, detail: dict, remote: str | None = None) -> None:
        self._audit(actor, role, action, detail, remote)

    def update_settings(self, changes: dict[str, Any], actor: str, role: str, remote: str | None) -> dict[str, Any]:
        """Validate everything first, then store and apply. Returns what happened."""
        before = self.settings.editable_snapshot()
        validated: dict[str, Any] = {}
        errors: dict[str, str] = {}
        probe = Settings(dict(self.settings._file), dict(self.settings._overrides))  # noqa: SLF001
        for key, value in changes.items():
            try:
                validated[key] = probe.set_override(key, value)
            except ConfigError as exc:
                errors[key] = str(exc)
        if not errors and probe.get("aux.reserved_utf8_bytes") >= probe.get("aux.max_utf8_bytes"):
            errors["aux.reserved_utf8_bytes"] = "Reserve muss kleiner als das Bytebudget sein"
        if not errors and probe.get("aux.target_parts") > probe.get("aux.max_parts"):
            errors["aux.target_parts"] = "Das Ziel darf nicht über der Höchstzahl der Nachrichten liegen"
        if errors:
            return {"ok": False, "errors": errors}
        changed = {k: v for k, v in validated.items() if before.get(k) != v}
        if not changed:
            return {"ok": True, "changed": [], "reception_interrupted": False}
        now = rfc3339_ms(datetime.now(timezone.utc))
        with self.db.write() as conn:
            for key, value in changed.items():
                store.save_override(conn, key, value, now, actor)
            store.audit(
                conn, now, actor, role, "settings_changed",
                {k: ({"old": "(nicht protokolliert)", "new": "(nicht protokolliert)"} if k in PRIVATE
                     else {"old": before.get(k), "new": v}) for k, v in changed.items()}, remote,
            )  # fmt: skip
        for key, value in changed.items():
            self.settings.set_override(key, value)

        result: dict[str, Any] = {"ok": True, "changed": sorted(changed), "reception_interrupted": False}
        if "gateway.gateway_id" in changed:
            self.pipeline.gateway_id = changed["gateway.gateway_id"]
            self.pipeline.source.gateway_id = changed["gateway.gateway_id"]
        if RECEPTION_AFFECTING.intersection(changed) and self.adapter is not None:
            problem = self.adapter.apply_reception_settings(actor)
            result["reception_interrupted"] = problem is None
            if problem:
                result["warning"] = problem
        if any(k.startswith("bot.") for k in changed):
            self._bot_security_cache = None
            self.outbox.reset_backoff()
        if any(k.startswith("aux.") for k in changed):
            self.aux.wake()
        return result

    # ================================================================== processor test

    async def test_processor(self, text: str) -> dict[str, Any]:
        """Send a synthetic text to the configured processor. Nothing is stored or forwarded."""
        aux = self.settings.section("aux")
        ids = DeterministicIds(f"processor-test:{sha256_hex(text)}")
        envelope = {
            "schema_version": "1.0", "event_id": ids.new("event"), "gateway_id": self.pipeline.gateway_id,
            "event_type": "warning.observed", "mode": "simulation", "observed_at": rfc3339(datetime.now(timezone.utc)),
            "time_quality": "uncertain", "alert_id": ids.new("alert"), "revision": 1,
            "source": {"transport": "dab_asa", "decoder_name": "processor-test", "decoder_version": __version__,
                       "phase": "unknown"},
            "warning": {
                "kind": "unknown", "test_status": "test", "original_text": text, "text_origin": "other",
                "content_status": "complete", "language": aux["language"],
                "area": {"description": None, "location_codes": [], "geometry": None, "scope": "unknown",
                         "status": "unknown"},
            },
        }  # fmt: skip
        constraints = build_constraints(aux)
        job_id = ids.new("job")
        request = build_request(job_id, envelope, constraints)
        problems = self.contracts.errors(PROCESSOR_REQUEST, request)
        if problems:
            return {"ok": False, "detail": f"Anfrage ungültig: {problems[0]}"}
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                response = await client.post(aux["url"], json=request, timeout=float(aux["timeout_s"]))
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:300], "request": request}
        runtime_ms = int((time.monotonic() - started) * 1000)
        try:
            body = response.json()
        except ValueError:
            return {"ok": False, "detail": f"HTTP {response.status_code}: keine JSON-Antwort", "request": request}
        errors = validate_response(self.contracts, body, job_id, 1, text, constraints)
        return {
            "ok": response.status_code == 200 and not errors, "http_status": response.status_code,
            "runtime_ms": runtime_ms, "validation_errors": errors, "request": request, "response": body,
            "budget_utf8_bytes": constraints["max_utf8_bytes"] - constraints["reserved_utf8_bytes"],
            "max_parts": constraints["max_parts"], "target_parts": constraints["target_parts"],
        }  # fmt: skip

    # ================================================================== status

    def alarms(self) -> list[dict[str, str]]:
        """Conditions the operator has to know about, most important first."""
        out: list[dict[str, str]] = []

        def add(level: str, code: str, text: str) -> None:
            out.append({"level": level, "code": code, "text": text})

        status = self.pipeline.status()
        if self.integrity != "ok":
            add("critical", "db_integrity", "Integritätsprüfung der Datenbank fehlgeschlagen - Backup prüfen")
        if self.retention.storage_low:
            add("critical", "storage_low", "Freier Speicher unter Mindestwert - Rohaufzeichnungen sind ausgesetzt")
        if status["receiver_state"] == "error":
            add("critical", "no_reception",
                "Decoder nicht erreichbar (SDR-Stick angeschlossen? Log des Decoder-Containers prüfen) - "
                "über Warnungen ist derzeit keine Aussage möglich")  # fmt: skip
        elif status["receiver_state"] == "no_signal":
            add("critical", "no_reception",
                "Kein gültiger DAB-Empfang - über Warnungen ist derzeit keine Aussage möglich")  # fmt: skip
        elif status["receiver_state"] == "degraded":
            add("warning", "degraded", "Empfang gestört: hohe FIB-CRC-Fehlerquote")
        if status["asa_state"] == "not_detected":
            add("critical", "no_ews", "Ensemble sendet kein FIG 0/15 - keine ASA/EWS-Signalisierung beobachtet")
        if self.outbox.state == "auth_error":
            add("critical", "bot_auth", "Hessenbot lehnt Token oder Gateway-ID ab - Zustellung pausiert")
        elif self.outbox.state == "unreachable":
            add("warning", "bot_unreachable", "Hessenbot nicht erreichbar - Ereignisse werden lokal gepuffert")
        elif self.outbox.state == "misconfigured":
            add("warning", "bot_config", f"Hessenbot-Ziel nicht nutzbar: {self.outbox.state_detail}")
        elif self.outbox.state == "disabled":
            add("info", "bot_disabled", "Übergabe an den Hessenbot ist deaktiviert")
        counts = store.outbox_counts(self.db)
        if counts[store.OUTBOX_DEAD] or counts[store.OUTBOX_CONFLICT]:
            add("warning", "dead_letter",
                f"{counts[store.OUTBOX_DEAD]} abgelehnte und {counts[store.OUTBOX_CONFLICT]} Konflikt-Ereignisse "
                "warten auf Klärung")  # fmt: skip
        if status["time_quality"] == "uncertain":
            add("warning", "time", "Systemzeit weder synchronisiert noch durch DAB-Zeit bestätigt")
        if self.adapter is not None and self.adapter.watchdog_state == "gave_up_restarting":
            add("critical", "decoder_stalled", "Decoder liefert keine Daten; automatische Neustarts ausgeschöpft")
        if not Settings.admin_password():
            add("info", "no_admin", "Kein Admin-Passwort gesetzt - Einstellungen sind gesperrt")
        return out

    def status(self) -> dict[str, Any]:
        bot = self.settings.section("bot")
        return {
            "software_version": __version__,
            "now": rfc3339(datetime.now(timezone.utc)),
            "started_at": rfc3339(self.started_at),
            "uptime_s": int(time.monotonic() - self.started_mono),
            "gateway_id": self.pipeline.gateway_id,
            "receiver": self.pipeline.status(),
            "decoder": self.adapter.status() if self.adapter else {"backend": "none"},
            "settings": {
                "channel": self.settings.get("decoder.channel"),
                "frequency_hz": self.settings.frequency_hz,
                "gain": self.settings.get("decoder.gain"),
                "ppm": self.settings.get("decoder.ppm"),
                "device": self.settings.get("decoder.device"),
                "timezone": self.settings.get("ui.timezone"),
            },
            "bot": {
                "enabled": bot["enabled"],
                "url": bot["url"],
                "token_set": bool(Settings.bot_token()),
                "problem": self.bot_target_problem(),
                # tls | http_loopback | http_local_host | http_allowed | None
                "connection": self.bot_security()[0],
                "outbox": self.outbox.status(),
                "telemetry_last_sent_at": rfc3339(self.telemetry.last_sent_at) if self.telemetry.last_sent_at else None,
                "telemetry_error": self.telemetry.last_error,
            },
            "aux": self.aux.status(),
            "system": {"values": self.metrics.system, "at": self.metrics.system_at},
            "storage": self.retention.disk(),
            "database": {"integrity": self.integrity, "size_mb": round(self.db.size_bytes() / 1048576, 2)},
            "last_restarts": [
                dict(r)
                for r in self.db.query(
                    "SELECT started_at, stopped_at, boot_id FROM receiver_instances WHERE mode = 'live'"
                    " ORDER BY id DESC LIMIT 5"
                )
            ],
            "alarms": self.alarms(),
            "function_test": store.function_test_summary(
                self.db, rfc3339_ms(datetime.now(timezone.utc) - timedelta(hours=24))),
            "testbench": self.testbench.status(),
        }


class TestBench:
    """Replay and simulation in the separate test namespace."""

    __test__ = False  # not a pytest class

    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.dir = runtime.data_dir / "test"
        self.db: Database | None = None
        self.bot: BotIngest | None = None
        self.pipeline: Pipeline | None = None
        self.outbox: OutboxWorker | None = None
        self.aux: AuxWorker | None = None
        self.state = "idle"
        self.info: dict[str, Any] = {}
        self._task: asyncio.Task | None = None
        self._workers: list[asyncio.Task] = []
        self._stop = False
        self._transport: Transport | None = None
        if (self.dir / "test.sqlite").exists():
            with contextlib.suppress(Exception):
                self._open()

    # ------------------------------------------------------------------ fixtures

    @property
    def fixtures_dir(self) -> Path:
        configured = str(self.rt.settings.get("replay.fixtures_dir") or "")
        return Path(configured) if configured else self.rt.settings.contracts_dir / "fixtures" / "replay"

    def fixtures(self) -> list[dict[str, Any]]:
        out = []
        directory = self.fixtures_dir
        if not directory.is_dir():
            return out
        for path in sorted(directory.iterdir()):
            if path.suffix not in (".jsonl", ".fic") or not path.is_file():
                continue
            entry: dict[str, Any] = {"name": path.name, "size_bytes": path.stat().st_size}
            try:
                fixture = load_fixture(path)
                entry.update(
                    description=fixture.meta.get("description"), synthetic=fixture.meta.get("synthetic"),
                    duration_s=round(fixture.duration, 1), events=len(fixture.events),
                    start_time=fixture.meta.get("start_time"),
                )  # fmt: skip
            except (FixtureError, OSError, ValueError) as exc:
                entry["error"] = str(exc)[:200]
            out.append(entry)
        return out

    # ------------------------------------------------------------------ namespace handling

    def _open(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = open_gateway_db(self.dir / "test.sqlite")
        gateway_id = self.rt.pipeline.gateway_id
        self.bot = BotIngest(self.rt.contracts, {SIMULATED_TOKEN: gateway_id}, str(self.dir / "simulated-bot.sqlite"))

    def _provider(self) -> tuple[Transport | None, str | None]:
        if self._transport is None:
            target = str(self.rt.settings.get("replay.target_url") or "")
            if target:
                # An explicitly configured test bot (file or environment only, never the web
                # interface). Events still carry mode = replay/simulation.
                ca_file = str(self.rt.settings.get("bot.ca_file") or "") or None
                self._transport = HttpTransport(target, Settings.bot_token(), ca_file, 3.0, 10.0)
            elif self.bot is not None:
                self._transport = SimulatedBotTransport(self.bot, SIMULATED_TOKEN)
        return (self._transport, None) if self._transport else (None, "Test-Namespace nicht geöffnet")

    async def _close(self) -> None:
        for worker in (self.outbox, self.aux):
            if worker is not None:
                worker.stop()
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []
        if self.aux is not None:
            await self.aux.close()
        if self._transport is not None:
            with contextlib.suppress(Exception):
                await self._transport.close()
        self._transport = None
        self.outbox = self.aux = self.pipeline = None
        if self.bot is not None:
            self.bot.close()
            self.bot = None
        if self.db is not None:
            self.db.close()
            self.db = None

    async def reset(self) -> None:
        """Empty the test namespace (database, simulated bot, artefacts)."""
        await self.stop()
        await self._close()
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        self.state, self.info = "idle", {}

    async def shutdown(self) -> None:
        await self.stop()
        await self._close()

    # ------------------------------------------------------------------ runs

    async def start_replay(self, name: str, speed: float | None = None) -> dict[str, Any]:
        known = {f["name"] for f in self.fixtures()}
        if name not in known:  # only files listed from the fixtures directory, no paths
            return {"ok": False, "detail": "unbekanntes Fixture"}
        try:
            fixture = load_fixture(self.fixtures_dir / name)
        except (FixtureError, OSError, ValueError) as exc:
            return {"ok": False, "detail": str(exc)[:200]}
        return await self._start(fixture, "replay", speed)

    async def simulate(self, text: str | None, stage: int, codes: list[str], iid: int = 1) -> dict[str, Any]:
        """A synthetic alert from pasted text. Runs with ``mode = simulation``."""
        if stage not in range(8) or iid not in range(16):
            return {"ok": False, "detail": "Stage 0..7 und IId 0..15 erwartet"}
        try:
            for code in codes:
                parse_code(code)
        except LocationCodeError as exc:
            return {"ok": False, "detail": f"Location Code ungültig: {exc}"}
        text = (text or "").strip()
        if len(text) > 4000:
            return {"ok": False, "detail": "Text zu lang (maximal 4000 Zeichen)"}
        start = datetime.now(timezone.utc).replace(microsecond=0)
        seed = sha256_hex(f"{text}|{stage}|{iid}|{','.join(codes)}")[:12]
        scenario = Scenario(
            f"simulation-{seed}", "Simulierter Alarm aus der Testseite", start,
            ensemble_label="SIMULATION", services={0xF001: ("SIM ASA", 1)}, channel=None,  # type: ignore[arg-type]
        )
        scenario.meta["channel"] = None
        alert = Alert(stage=stage, iid=iid, subchid=1, codes=[(c.upper(), None) for c in codes])
        scenario.idle(10).trigger(alert, seconds=5)
        if text:
            # DLS labels carry at most 128 bytes; longer text is a sequence of labels.
            for index, label in enumerate(_split_labels(text)):
                scenario.dls(label, at=scenario.t - 3.0 + index * 0.4)
        scenario.sustain(1, 8).end(1).idle(3)
        fixture = parse_fixture(scenario.text(), scenario.name)
        return await self._start(fixture, "simulation", 0.0)

    async def _start(self, fixture: Fixture, mode: str, speed: float | None) -> dict[str, Any]:
        if self.state == "running":
            return {"ok": False, "detail": "es läuft bereits ein Testlauf"}
        # Every run starts from an empty namespace: identifiers are derived from the
        # fixture, so the same fixture always yields the same result.
        await self.reset()
        self._open()
        assert self.db is not None
        rt = self.rt
        clock = VirtualClock(fixture.start_time, str(fixture.meta.get("time_quality") or "uncertain"))
        ids = DeterministicIds(fixture.seed)
        self.pipeline = Pipeline(
            self.db, rt.contracts, rt.settings, clock, ids, mode, f"{mode}:{fixture.name}",
            backend_name="fixture", backend_version=fixture.sha256[:12], data_dir=self.dir,
            channel=str(fixture.meta.get("channel") or ""),
        )  # fmt: skip
        self.outbox = OutboxWorker(self.db, rt.contracts, self._provider, retry_max_s=5.0)
        self.aux = AuxWorker(
            self.db, rt.contracts, rt.settings, ids.new, on_enriched=self.outbox.wake, wall=clock.now,
            time_quality=clock.time_quality,
        )  # fmt: skip
        outbox, aux = self.outbox, self.aux
        self.pipeline.lifecycle.in_transaction.append(aux.plan)
        self.pipeline.lifecycle.on_committed.append(lambda _s, _e: (outbox.wake(), aux.wake()))
        self._workers = [asyncio.create_task(outbox.run()), asyncio.create_task(aux.run())]
        speed = float(rt.settings.get("replay.speed")) if speed is None else max(0.0, min(float(speed), 100.0))
        self._stop = False
        self.state = "running"
        self.info = {
            "mode": mode, "fixture": fixture.name, "sha256": fixture.sha256, "synthetic": fixture.meta.get("synthetic"),
            "description": fixture.meta.get("description"), "duration_s": round(fixture.duration, 1),
            "position_s": 0.0, "speed": speed, "started_at": rfc3339(datetime.now(timezone.utc)), "error": None,
            "target": "simulierter Bot (intern)" if not rt.settings.get("replay.target_url") else "Test-Bot (URL)",
        }  # fmt: skip
        self._task = asyncio.create_task(self._run(fixture, speed))
        rt.audit("system", "system", f"{mode}_started", {"fixture": fixture.name, "sha256": fixture.sha256})
        return {"ok": True, **self.info}

    async def _run(self, fixture: Fixture, speed: float) -> None:
        pipeline = self.pipeline
        assert pipeline is not None
        started = time.monotonic()
        steps = 0
        try:
            for at, event in timeline(fixture):
                if self._stop:
                    break
                if speed > 0:
                    delay = at / speed - (time.monotonic() - started)
                    if delay > 0:
                        await asyncio.sleep(delay)
                pipeline.clock.advance_to(at)  # type: ignore[attr-defined]
                if event is None:
                    pipeline.tick()
                else:
                    apply_event(pipeline, event)
                self.info["position_s"] = round(at, 1)
                steps += 1
                if steps % 100 == 0:
                    await asyncio.sleep(0)  # let delivery and the web interface breathe
            self.state = "stopped" if self._stop else "finished"
        except Exception as exc:
            log.exception("test run failed")
            self.state = "error"
            self.info["error"] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            with contextlib.suppress(Exception):
                pipeline.close()
            if self.outbox is not None:
                self.outbox.wake()

    async def stop(self) -> None:
        self._stop = True
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"state": self.state, **self.info, "open": self.db is not None}
        if self.db is not None:
            out["alerts"] = int(self.db.scalar("SELECT COUNT(*) FROM alert_instances") or 0)
            out["outbox"] = store.outbox_counts(self.db)
        if self.bot is not None:
            out["simulated_bot_events"] = self.bot.count()
        return out


def _split_labels(text: str, limit: int = 128) -> list[str]:
    """Split pasted text into dynamic labels of at most ``limit`` UTF-8 bytes at word borders."""
    labels: list[str] = []
    for paragraph in text.splitlines():
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}".strip()
            if len(candidate.encode("utf-8")) <= limit:
                current = candidate
                continue
            if current:
                labels.append(current)
            while len(word.encode("utf-8")) > limit:  # a single over-long word
                cut = limit
                while len(word[:cut].encode("utf-8")) > limit:
                    cut -= 1
                labels.append(word[:cut])
                word = word[cut:]
            current = word
        if current:
            labels.append(current)
    return labels
