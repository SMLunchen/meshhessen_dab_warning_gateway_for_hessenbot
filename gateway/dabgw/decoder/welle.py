"""Live decoder adapter for welle-cli (web server mode).

Interfaces used (verified against upstream welle.io ``src/welle-cli``):

``GET /fic``             continuous stream of FIBs with valid CRC, 32 bytes each.
                         welle-cli hands every FIB to exactly one reader, so the
                         gateway must be the only consumer of this endpoint.
``GET /mux.json``        demodulator and service status: SNR, frequency
                         correction, counter of FIBs with failed CRC, hardware
                         and software identification, per service the last
                         dynamic label with its reception time.
``GET /mp3/<SId>``       audio of one service. Keeping this stream open is what
                         makes welle-cli decode the service (and its dynamic
                         label) "on demand".
``POST /restart``        welle-cli terminates; its supervisor starts it again.
``GET /journaline.json`` only in backends that have a Journaline decoder (the
                         WarnBridge fork). Optional, probed at runtime.

All ASA signalling is decoded by the gateway itself from the FIC stream; no
alert state of the backend is used. This keeps short state changes from being
lost between two polls and makes the same code path testable from recordings.

Tuning, gain, frequency correction and device selection are start parameters
of welle-cli. They are written to the control file, which the decoder
supervisor watches; applying them restarts welle-cli and interrupts reception
for a few seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections import deque
from pathlib import Path
from typing import Any

import httpx

from ..artifacts import ArtifactStore
from ..config import Settings
from ..fic.crc import FIB_LEN, fib_crc_ok
from ..lifecycle import AlertState
from ..pipeline import Pipeline
from ..util import rfc3339_ms
from .. import signalview, store

log = logging.getLogger(__name__)

TICK_S = 0.5
RESYNC_AFTER_BAD_FIBS = 8
STALL_RESTART_AFTER_S = 60.0
NO_SIGNAL_RESTART_AFTER_S = 600.0
MAX_RESTARTS_PER_HOUR = 3
# Live picture of the signal (diagnostics): however many browsers ask, the decoder is asked
# at most this often, and a slow answer is given up on quickly.
SIGNAL_MIN_INTERVAL_S = 0.7
SIGNAL_TIMEOUT_S = 2.0
SIGNAL_HISTORY_ROWS = 720  # one hour at the default step of five seconds


class _ServiceStream:
    """Open audio stream of one service: keeps it decoded and buffers the audio."""

    def __init__(self, sid: int, pre_s: float) -> None:
        self.sid = sid
        self.pre_s = pre_s
        self.ring: deque[tuple[float, bytes]] = deque()
        self.last_data_mono = 0.0
        self.connected_since: float | None = None
        self.task: asyncio.Task | None = None
        self.recordings: dict[str, dict] = {}  # alert_id -> recording

    def add(self, chunk: bytes) -> None:
        now = time.monotonic()
        self.last_data_mono = now
        self.ring.append((now, chunk))
        while self.ring and now - self.ring[0][0] > self.pre_s:
            self.ring.popleft()
        for rec in self.recordings.values():
            rec["fh"].write(chunk)
            rec["bytes"] += len(chunk)

    def alive(self) -> bool:
        return time.monotonic() - self.last_data_mono < 3.0


class WelleAdapter:
    def __init__(self, pipeline: Pipeline, settings: Settings, artifacts: ArtifactStore | None,
                 httpx_transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.pipeline = pipeline
        self.settings = settings
        self.artifacts = artifacts
        self._httpx_transport = httpx_transport  # tests only
        self._client: httpx.AsyncClient | None = None
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._streams: dict[int, _ServiceStream] = {}
        self._dls_seen: dict[int, tuple[str, int]] = {}
        self._journaline_supported: bool | None = None
        self._journaline_retry_at = 0.0
        self._mux: dict[str, Any] = {}
        self._mux_ok_mono = 0.0
        self._restarts: deque[float] = deque()
        self._last_restart_mono = 0.0
        self._maintenance_until = 0.0
        self.watchdog_state = "ok"
        self.last_watchdog_action: str | None = None
        self.suspend_recordings = False  # set while free space is low
        self._signal: dict[str, Any] | None = None
        self._signal_mono = 0.0
        self._signal_lock = asyncio.Lock()
        self.signal_rounds = 0  # how often the decoder was actually asked
        self._tii_pictures: deque[list[list[float]]] = deque(maxlen=signalview.TII_PICTURES)
        self._impulse_average = signalview.ImpulseAverage()
        self._impulse_mono = 0.0
        # Spectra of the last hour for the waterfall: (unix time, one byte per bin).
        self.signal_history: deque[tuple[float, bytes]] = deque(maxlen=SIGNAL_HISTORY_ROWS)
        self._history_mono = 0.0

        pipeline.lifecycle.on_open.append(self._alert_opened)
        pipeline.lifecycle.on_end.append(self._alert_ended)

    # ================================================================== lifecycle

    @property
    def base_url(self) -> str:
        return str(self.settings.get("decoder.url")).rstrip("/")

    async def run(self) -> None:
        self._running = True
        timeout = float(self.settings.get("decoder.http_timeout_s"))
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0)), trust_env=False, follow_redirects=False,
            transport=self._httpx_transport,
        )
        self._tasks = [
            asyncio.create_task(self._fic_loop(), name="welle-fic"),
            asyncio.create_task(self._mux_loop(), name="welle-mux"),
            asyncio.create_task(self._tick_loop(), name="welle-tick"),
            asyncio.create_task(self._signal_history_loop(), name="welle-signal-history"),
        ]
        try:
            await asyncio.gather(*self._tasks)
        finally:
            await self.stop()

    async def stop(self) -> None:
        self._running = False
        for task in [*self._tasks, *(s.task for s in self._streams.values() if s.task)]:
            task.cancel()
        for stream in self._streams.values():
            for alert_id in list(stream.recordings):
                self._finish_recording(stream, alert_id, "gateway_stopped")
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.aclose()
            self._client = None

    # ================================================================== FIC stream

    async def _fic_loop(self) -> None:
        backoff = 1.0
        while self._running:
            assert self._client is not None
            buffer = b""
            bad = 0
            try:
                # No overall timeout: the stream is endless. A read timeout means that no
                # valid FIB arrived, which is a reception state, not an error of the backend.
                async with self._client.stream(
                    "GET", f"{self.base_url}/fic", timeout=httpx.Timeout(None, connect=3.0, read=8.0)
                ) as response:
                    if response.status_code != 200:
                        raise httpx.HTTPError(f"/fic answered HTTP {response.status_code}")
                    connected = time.monotonic()
                    async for chunk in response.aiter_bytes():
                        if backoff > 1.0 and time.monotonic() - connected > 30:
                            backoff = 1.0
                        buffer += chunk
                        while len(buffer) >= FIB_LEN:
                            fib, buffer = buffer[:FIB_LEN], buffer[FIB_LEN:]
                            # The backend only sends FIBs with valid CRC. A failing check here
                            # means the 32 byte framing was lost; reconnect to realign.
                            if not fib_crc_ok(fib):
                                bad += 1
                                if bad >= RESYNC_AFTER_BAD_FIBS:
                                    raise httpx.HTTPError("FIC stream lost its 32 byte alignment")
                                continue
                            bad = 0
                            self.pipeline.feed_fib(fib)
            except asyncio.CancelledError:
                raise
            except httpx.ReadTimeout:
                await asyncio.sleep(0)
                continue
            except (httpx.HTTPError, OSError) as exc:
                log.debug("FIC stream: %s", exc)
            # The stream ended (backend restarting, connection closed) or failed: wait before
            # reconnecting, longer each time, so a refusing backend is never hammered.
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10.0)

    # ================================================================== status polling

    async def _mux_loop(self) -> None:
        while self._running:
            interval = float(self.settings.get("decoder.mux_poll_s"))
            if self.pipeline.lifecycle.alert_active():
                interval = min(interval, 0.5)
            try:
                await self._poll_mux()
                await self._poll_journaline()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # keep polling whatever the backend answers
                self.pipeline.feed_backend(None, error=f"{type(exc).__name__}: {exc}"[:200])
            await asyncio.sleep(interval)

    async def _poll_mux(self) -> None:
        assert self._client is not None
        response = await self._client.get(f"{self.base_url}/mux.json")
        if response.status_code != 200:
            raise httpx.HTTPError(f"/mux.json answered HTTP {response.status_code}")
        mux = response.json()
        self._mux = mux
        self._mux_ok_mono = time.monotonic()

        demod = mux.get("demodulator") or {}
        receiver = mux.get("receiver") or {}
        hardware = receiver.get("hardware") or {}
        software = receiver.get("software") or {}
        gain = hardware.get("gain")
        self.pipeline.feed_backend(
            {
                "snr_db": _number(demod.get("snr")),
                "frequency_offset_hz": _number(demod.get("frequencycorrection")),
                "gain_db": _number(gain),
                "synced": bool(demod.get("synced")) if "synced" in demod else None,
                # welle-cli reports no level; an uncalibrated RTL-SDR has no absolute one anyway.
                "signal_dbfs": None,
                "hardware": str(hardware.get("name") or "")[:100] or None,
                "tii": [
                    {"comb": t.get("comb"), "pattern": t.get("pattern"), "delay_km": t.get("delay_km")}
                    for t in (mux.get("tii") or [])[:8]
                    if isinstance(t, dict)
                ],
            }
        )
        crc_errors = (demod.get("fic") or {}).get("numcrcerrors")
        if isinstance(crc_errors, int):
            self.pipeline.feed_crc_errors(crc_errors)
        self.pipeline.set_backend_identity(
            str(software.get("name") or "welle-cli")[:40], str(software.get("version") or "unknown")[:40],
            str(hardware.get("name") or "")[:100] or None,
        )  # fmt: skip

        for service in mux.get("services") or []:
            try:
                sid = int(str(service.get("sid")), 16)
            except (TypeError, ValueError):
                continue
            stream = self._streams.get(sid)
            if stream is None or not stream.alive():
                continue  # only labels of services we are actually decoding
            dls = service.get("dls") or {}
            label, stamp = dls.get("label"), dls.get("time")
            if not isinstance(label, str) or not isinstance(stamp, int) or stamp <= 0:
                continue
            if self._dls_seen.get(sid) != (label, stamp):
                # A new reception: welle-cli reports a label once per toggle of the DLS toggle bit.
                self._dls_seen[sid] = (label, stamp)
                language = service.get("language")
                self.pipeline.feed_dls(sid, label, language if isinstance(language, int) else None)

    async def _poll_journaline(self) -> None:
        if str(self.settings.get("decoder.journaline")) == "off" or self._journaline_supported is False:
            if self._journaline_supported is False and time.monotonic() >= self._journaline_retry_at:
                self._journaline_supported = None
            return
        assert self._client is not None
        response = await self._client.get(f"{self.base_url}/journaline.json")
        if response.status_code == 404:
            self._journaline_supported = False
            self._journaline_retry_at = time.monotonic() + 300
            return
        if response.status_code != 200:
            return
        try:
            data = response.json()
        except ValueError:
            return
        self._journaline_supported = True
        if data.get("present") and data.get("service_type") == "journaline":
            objects = [o for o in data.get("objects") or [] if isinstance(o, dict)]
            self.pipeline.feed_journaline(objects[:500])

    # ================================================================== timers, services, watchdog

    async def _tick_loop(self) -> None:
        while self._running:
            await asyncio.sleep(TICK_S)
            try:
                self.pipeline.tick()
                self._manage_streams()
                self._tick_recordings()
                await self._watchdog()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - the ticker must not die
                log.exception("adapter tick failed")

    def _manage_streams(self) -> None:
        wanted = set(self.pipeline.lifecycle.wanted_services())
        monitored = self.pipeline.monitored_service()
        if monitored is not None:
            wanted.add(monitored)
        for sid in wanted:
            stream = self._streams.get(sid)
            if stream is None:
                stream = self._streams[sid] = _ServiceStream(sid, float(self.settings.get("recording.audio_pre_s")))
            if stream.task is None or stream.task.done():
                stream.task = asyncio.create_task(self._service_loop(stream), name=f"welle-svc-{sid:04x}")
        for sid, stream in list(self._streams.items()):
            if sid not in wanted and not stream.recordings:
                if stream.task:
                    stream.task.cancel()
                del self._streams[sid]
                self._dls_seen.pop(sid, None)
        # Only a service that has been delivering data provides a label baseline.
        self.pipeline.note_monitoring({sid for sid, s in self._streams.items() if s.alive()})

    async def _service_loop(self, stream: _ServiceStream) -> None:
        backoff = 1.0
        while self._running:
            assert self._client is not None
            try:
                async with self._client.stream(
                    "GET", f"{self.base_url}/mp3/0x{stream.sid:04x}",
                    timeout=httpx.Timeout(None, connect=3.0, read=10.0),
                ) as response:  # fmt: skip
                    if response.status_code != 200:
                        raise httpx.HTTPError(f"HTTP {response.status_code}")
                    started = time.monotonic()
                    async for chunk in response.aiter_bytes():
                        stream.add(chunk)
                    if time.monotonic() - started > 30:
                        backoff = 1.0  # it ran for a while: start over with a short delay
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, OSError):
                pass
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15.0)

    # ---------------------------------------------------------------- audio recording

    def _alert_opened(self, state: AlertState) -> None:
        if not self.settings.get("recording.audio_enabled") or self.artifacts is None or state.service_id is None:
            return
        if self.suspend_recordings:
            return
        stream = self._streams.get(state.service_id)
        if stream is None:
            stream = self._streams[state.service_id] = _ServiceStream(
                state.service_id, float(self.settings.get("recording.audio_pre_s"))
            )
        if state.alert_id in stream.recordings:
            return
        try:
            artifact_id, path = self.artifacts.begin(state.alert_id, "audio", "mp3")
            fh = open(path, "wb")
        except OSError as exc:
            log.error("cannot start audio recording: %s", exc)
            return
        pre = b"".join(chunk for _, chunk in stream.ring)
        fh.write(pre)
        stream.recordings[state.alert_id] = {
            "id": artifact_id, "path": path, "fh": fh, "bytes": len(pre),
            "started": time.monotonic(), "stop_at": None,
        }  # fmt: skip

    def _alert_ended(self, state: AlertState) -> None:
        for stream in self._streams.values():
            rec = stream.recordings.get(state.alert_id)
            if rec is not None and rec["stop_at"] is None:
                rec["stop_at"] = time.monotonic() + float(self.settings.get("recording.audio_post_s"))

    def _tick_recordings(self) -> None:
        now = time.monotonic()
        limit = float(self.settings.get("recording.audio_max_s"))
        for stream in self._streams.values():
            for alert_id, rec in list(stream.recordings.items()):
                too_long = now - rec["started"] > limit
                if too_long or (rec["stop_at"] is not None and now >= rec["stop_at"]):
                    self._finish_recording(stream, alert_id, "max_duration" if too_long else None)

    def _finish_recording(self, stream: _ServiceStream, alert_id: str, note: str | None) -> None:
        rec = stream.recordings.pop(alert_id)
        with contextlib.suppress(OSError):
            rec["fh"].close()
        if self.artifacts is not None:
            self.artifacts.finish(rec["id"], rec["path"], note or f"service={stream.sid:04X};format=mp3")

    # ---------------------------------------------------------------- watchdog

    async def _watchdog(self) -> None:
        """Detect a decoder that is reachable but no longer delivers data.

        Escalation: the FIC reader reconnects on its own; if the backend claims to
        be synchronised but no FIB arrives, welle-cli is restarted, at most three
        times per hour. After that the state is reported and nothing more is tried.
        """
        now = time.monotonic()
        self.pipeline.maintenance = now < self._maintenance_until
        if self.pipeline.maintenance or self.pipeline.fic_flowing():
            self.watchdog_state = "ok"
            return
        backend_ok = now - self._mux_ok_mono < 10.0
        last_fib = self.pipeline.last_fib_mono
        silent_for = now - (last_fib if last_fib is not None else self.pipeline.started_mono)
        if not backend_ok:
            self.watchdog_state = "backend_unreachable"
            return
        synced = bool((self._mux.get("demodulator") or {}).get("synced"))
        threshold = STALL_RESTART_AFTER_S if synced else NO_SIGNAL_RESTART_AFTER_S
        self.watchdog_state = "decoder_stalled" if synced else "no_signal"
        if silent_for < threshold or now - self._last_restart_mono < threshold:
            return
        while self._restarts and now - self._restarts[0] > 3600:
            self._restarts.popleft()
        if len(self._restarts) >= MAX_RESTARTS_PER_HOUR:
            self.watchdog_state = "gave_up_restarting"
            return
        await self.restart_backend(f"watchdog: {self.watchdog_state} for {int(silent_for)} s")

    async def restart_backend(self, reason: str) -> bool:
        assert self._client is not None
        now = time.monotonic()
        self._restarts.append(now)
        self._last_restart_mono = now
        self.last_watchdog_action = f"{rfc3339_ms(self.pipeline.clock.now())} restart: {reason}"
        log.warning("restarting decoder backend (%s)", reason)
        with self.pipeline.db.write() as conn:
            store.add_decoder_event(
                conn, self.pipeline.receiver_id, rfc3339_ms(self.pipeline.clock.now()), "decoder_restart",
                {"reason": reason},
            )  # fmt: skip
        try:
            await self._client.post(f"{self.base_url}/restart", timeout=5.0)
            return True
        except httpx.HTTPError:
            return False  # an exiting welle-cli usually drops the connection

    # ================================================================== operator control

    def apply_reception_settings(self, actor: str) -> str | None:
        """Write the control file for the decoder supervisor. Returns an error text or None."""
        control = Path(str(self.settings.get("decoder.control_file")))
        payload = {
            "channel": self.settings.get("decoder.channel"),
            "gain": self.settings.get("decoder.gain"),
            "ppm": self.settings.get("decoder.ppm"),
            "device": self.settings.get("decoder.device"),
            "written_at": rfc3339_ms(self.pipeline.clock.now()),
            "written_by": actor,
        }
        try:
            control.parent.mkdir(parents=True, exist_ok=True)
            tmp = control.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, control)
        except OSError as exc:
            return f"Steuerdatei konnte nicht geschrieben werden: {exc}"
        self._maintenance_until = time.monotonic() + 45.0
        self.pipeline.retune(str(self.settings.get("decoder.channel")))
        return None

    def status(self) -> dict[str, Any]:
        return {
            "backend": "welle",
            "url": self.base_url,
            "watchdog_state": self.watchdog_state,
            "last_watchdog_action": self.last_watchdog_action,
            "restarts_last_hour": len(self._restarts),
            "journaline_endpoint": self._journaline_supported,
            "services_decoding": [f"{sid:04X}" for sid, s in self._streams.items() if s.alive()],
            "audio_recordings": sum(len(s.recordings) for s in self._streams.values()),
            "mux_age_s": round(time.monotonic() - self._mux_ok_mono, 1) if self._mux_ok_mono else None,
        }

    async def signal_snapshot(self) -> dict[str, Any]:
        """Spectrum, impulse response and constellation as the decoder has them right now.

        Diagnostics for the interface only: nothing of it reaches the pipeline, and no
        failure here is a failure of reception. Requests are short, have their own tight
        timeout and are answered from the last result while that is fresh, so an open
        browser tab (or ten) cannot keep the decoder busy.
        """
        async with self._signal_lock:
            now = time.monotonic()
            if self._signal is not None and now - self._signal_mono < SIGNAL_MIN_INTERVAL_S:
                return self._signal
            if self._client is None:
                return {"available": False, "reason": "Die Verbindung zum Decoder ist noch nicht aufgebaut."}
            self.signal_rounds += 1
            parts = await asyncio.gather(
                *(self._signal_part(name) for name in ("spectrum", "nullspectrum", "impulseresponse", "constellation"))
            )
            raw = dict(parts)
            spectrum = signalview.spectrum(signalview.floats(raw["spectrum"], signalview.T_U))
            self._remember(spectrum, raw["nullspectrum"])
            if now - self._impulse_mono > 30.0:
                self._impulse_average.reset()  # nobody looked for a while: do not mix in what was then
            self._impulse_mono = now
            snapshot: dict[str, Any] = {
                "available": True,
                "at": rfc3339_ms(self.pipeline.clock.now()),
                "sample_rate_hz": signalview.SAMPLE_RATE_HZ,
                "spectrum": spectrum,
                "impulse": signalview.impulse(signalview.floats(raw["impulseresponse"], signalview.T_U), self._impulse_average),
                "constellation": signalview.constellation(signalview.floats(raw["constellation"])),
                # Our own reading of the null symbol. What welle-cli reports as TII is kept for
                # comparison only: it names every pattern once two transmitters share a sub
                # identifier, and is not shown.
                "tii": signalview.tii(list(self._tii_pictures)),
                "decoder_tii": [
                    {"comb": t.get("comb"), "pattern": t.get("pattern"), "delay_km": _number(t.get("delay_km")), "error": _number(t.get("error"))}
                    for t in (self._mux.get("tii") or [])[:16]
                    if isinstance(t, dict)
                ],
            }  # fmt: skip
            if not any(snapshot[key] for key in ("spectrum", "impulse", "constellation")):
                snapshot = {"available": False, "reason": "Der Decoder liefert gerade kein Signalbild (kein Empfang oder gerade gestartet)."}
            self._signal, self._signal_mono = snapshot, time.monotonic()
            return snapshot

    def _remember(self, spectrum: dict[str, Any] | None, null_symbol: bytes | None) -> None:
        """Keep what the pictures over time are made of: waterfall rows and null symbols."""
        cells = signalview.tii_cells(signalview.floats(null_symbol, signalview.T_U))
        if cells is not None:
            self._tii_pictures.append(cells)
        step = float(self.settings.get("decoder.signal_history_step_s"))
        now = time.monotonic()
        if spectrum is not None and step > 0 and now - self._history_mono >= step * 0.9:
            self._history_mono = now
            self.signal_history.append((self.pipeline.clock.now().timestamp(), signalview.waterfall_row(spectrum["db"])))

    async def _signal_history_loop(self) -> None:
        """A spectrum every few seconds, so that the waterfall has a past when the page opens.

        Two short requests per step, and none at all while somebody is looking anyway (their
        pictures are remembered too). Switched off with decoder.signal_history_step_s = 0.
        """
        while self._running:
            step = float(self.settings.get("decoder.signal_history_step_s"))
            await asyncio.sleep(max(1.0, step) if step > 0 else 30.0)
            if step <= 0 or self._client is None or time.monotonic() - self._history_mono < step * 0.9:
                continue
            try:
                async with self._signal_lock:
                    parts = dict(await asyncio.gather(self._signal_part("spectrum"), self._signal_part("nullspectrum")))
                    self._remember(signalview.spectrum(signalview.floats(parts["spectrum"], signalview.T_U)), parts["nullspectrum"])
            except asyncio.CancelledError:
                raise
            except Exception:  # diagnostics only: never let it end the adapter
                log.debug("signal history: picture skipped", exc_info=True)

    async def _signal_part(self, name: str) -> tuple[str, bytes | None]:
        assert self._client is not None
        try:
            response = await self._client.get(f"{self.base_url}/{name}", timeout=SIGNAL_TIMEOUT_S)
        except (httpx.HTTPError, OSError):
            return name, None
        return name, response.content if response.status_code == 200 else None

    def services(self) -> list[dict[str, Any]]:
        """Service table as reported by the backend (diagnostics only)."""
        return [s for s in (self._mux.get("services") or []) if isinstance(s, dict)][:64]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return float(value)
