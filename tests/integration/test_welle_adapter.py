"""Live adapter against a simulated welle-cli (D12 as far as it can be tested without hardware).

The fake backend speaks the HTTP interface of welle-cli's web server mode as
read from its source: an endless ``/fic`` stream of 32 byte FIBs, ``/mux.json``,
``/mp3/<SId>`` and ``POST /restart``, and the raw float arrays ``/spectrum``,
``/impulseresponse`` and ``/constellation``. Reception from a real RTL-SDR is not
covered by this test and stays an open acceptance item.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import struct
import time

import httpx
import pytest

from dabgw.clock import Clock, IdGenerator
from dabgw.db import open_gateway_db
from dabgw.decoder import welle
from dabgw.decoder.scenario import Alert
from dabgw.decoder.welle import WelleAdapter
from dabgw.pipeline import Pipeline

from helpers import SID, SUBCH, scenario, settings

TEXT = "Übung: Rauchentwicklung in Musterstadt. Fenster und Türen geschlossen halten."
ALERT = Alert(stage=7, iid=4, subchid=SUBCH, codes=[("Z1:92C", None)])


def fibs(build) -> list[bytes]:
    sc = scenario()
    build(sc)
    return [bytes.fromhex(e["hex"]) for e in sc.events if e["type"] == "fib"]


PHASES = {
    "idle": fibs(lambda s: s.idle(1)),
    "trigger": fibs(lambda s: s.trigger(ALERT, 1)),
    "sustain": fibs(lambda s: s.sustain(SUBCH, 1)),
    "end": fibs(lambda s: s.end(SUBCH, 1)),
    "silent": [],
}


class FakeWelle:
    def __init__(self) -> None:
        self.phase = "idle"
        self.label = "Testprogramm"
        self.label_time = int(time.time()) - 100
        self.crc_errors = 0
        self.synced = True
        self.restarts = 0
        self.journaline: dict | None = None
        self.fic_readers = 0
        self.audio_readers = 0
        self.alive = True
        self.plots: dict[str, bytes] = {"/spectrum": b"", "/nullspectrum": b"", "/impulseresponse": b"", "/constellation": b""}
        self.plot_requests = 0

    def set_label(self, label: str) -> None:
        self.label, self.label_time = label, self.label_time + 1

    async def _fic(self):
        self.fic_readers += 1
        try:
            while self.alive:
                data = b"".join(PHASES[self.phase])
                if data:
                    # Uneven chunks on purpose: the reader has to reassemble 32 byte FIBs.
                    for i in range(0, len(data), 50):
                        yield data[i : i + 50]
                await asyncio.sleep(0.03)
        finally:
            self.fic_readers -= 1

    async def _mp3(self):
        self.audio_readers += 1
        try:
            while self.alive:
                yield b"\xff\xfb\x90\x00" + bytes(60)
                await asyncio.sleep(0.02)
        finally:
            self.audio_readers -= 1

    def mux(self) -> dict:
        return {
            "receiver": {"hardware": {"name": "fake rtl_sdr, serial 00000001", "gain": 28.0},
                         "software": {"name": "welle-cli", "version": "v2.7-test"}},
            "ensemble": {"label": "TEST ENSEMBLE", "id": "0x10bc", "ecc": "0xe0"},
            "demodulator": {"synced": self.synced, "snr": 17.25, "frequencycorrection": -312.0,
                            "fic": {"numcrcerrors": self.crc_errors}},
            "services": [{"sid": f"0x{SID:04x}", "language": 8, "url_mp3": f"/mp3/0x{SID:04x}",
                          "dls": {"label": self.label, "time": self.label_time, "lastchange": 0}}],
            "tii": [{"comb": 3, "pattern": 12, "delay": 4, "delay_km": 1.2, "error": 0.1}],
        }  # fmt: skip

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/fic":
            return httpx.Response(200, content=self._fic())
        if path == "/mux.json":
            return httpx.Response(200, json=self.mux())
        if path == f"/mp3/0x{SID:04x}":
            return httpx.Response(200, content=self._mp3())
        if path == "/journaline.json":
            return httpx.Response(200, json=self.journaline) if self.journaline else httpx.Response(404)
        if path == "/restart" and request.method == "POST":
            self.restarts += 1
            return httpx.Response(200, text="Restarting...")
        if path in self.plots:
            self.plot_requests += 1
            payload = self.plots[path]
            # As welle-cli does it: a snapshot it does not have is "not understood".
            return httpx.Response(200, content=payload) if payload else httpx.Response(404, text="Could not understand request.\r\n")
        return httpx.Response(404)


async def until(predicate, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached in time")


@pytest.fixture
async def rig(tmp_path, contracts, monkeypatch):
    monkeypatch.setenv("DABGW_TIME_SYNCED", "1")
    cfg = settings(
        tmp_path, decoder__mux_poll_s=0.1, decoder__url="http://decoder.test", asa__text_settle_s=0.3,
        decoder__signal_history_step_s=0,  # no picture of the signal unless a test asks for one
        asa__dls_baseline_guard_s=0.3, recording__audio_pre_s=1.0, recording__audio_post_s=0.2,
        recording__fic_post_s=0.2, decoder__control_file=str(tmp_path / "control" / "decoder.json"),
    )  # fmt: skip
    db = open_gateway_db(tmp_path / "gateway.sqlite")
    pipeline = Pipeline(db, contracts, cfg, Clock(), IdGenerator(), "live", "live:welle", data_dir=tmp_path)
    fake = FakeWelle()
    adapter = WelleAdapter(pipeline, cfg, pipeline.artifacts, httpx_transport=httpx.MockTransport(fake.handle))
    task = asyncio.create_task(adapter.run())
    yield pipeline, fake, adapter, db, cfg
    fake.alive = False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    pipeline.close()
    db.close()


def envelopes(db) -> list[dict]:
    return [json.loads(r["payload"]) for r in db.query("SELECT payload FROM outbox ORDER BY seq")]


async def test_alert_end_to_end_through_the_welle_interface(rig, tmp_path, contracts):
    pipeline, fake, adapter, db, _ = rig
    await until(lambda: pipeline.status()["asa_state"] == "monitoring")
    await until(lambda: adapter.status()["services_decoding"] == ["D001"])
    status = pipeline.status()
    assert status["receiver_state"] == "receiving" and status["ensemble_id"] == "10BC"
    assert status["monitored_service"] == "D001"  # found by its label "ASA TEST"
    assert status["backend"]["snr_db"] == 17.25 and status["backend"]["frequency_offset_hz"] == -312.0
    assert status["backend"]["signal_dbfs"] is None  # no invented level
    assert status["backend_name"] == "welle-cli" and status["backend_version"] == "v2.7-test"
    assert adapter.status()["journaline_endpoint"] is False
    assert fake.fic_readers == 1  # welle-cli hands each FIB to one reader only
    assert envelopes(db) == []

    await asyncio.sleep(1.2)  # monitoring is noted by the next tick; then the guard time must pass
    trigger_began = time.monotonic()
    fake.phase = "trigger"
    await until(lambda: len(envelopes(db)) == 1)
    # D14: decoded, confirmed, stored and queued for delivery within the 5 s target.
    assert time.monotonic() - trigger_began < 5.0
    first = envelopes(db)[0]
    assert first["event_type"] == "warning.observed" and first["mode"] == "live"
    assert first["warning"]["test_status"] == "test" and first["warning"]["original_text"] is None
    assert first["source"]["service_id"] == "D001" and first["source"]["channel"] == "5C"
    assert first["source"]["decoder_name"] == "dabgw-fic" and "welle-cli-v2.7-test" in first["source"]["decoder_version"]
    assert first["reception"]["snr_db"] == 17.25 and first["reception"]["rf_locked"] is True
    assert first["reception"]["fib_crc_ok"] > 0 and first["reception"]["metric_window_s"] > 0
    assert pipeline.status()["asa_state"] == "active"

    fake.set_label(TEXT)
    fake.phase = "sustain"
    await until(lambda: any(e["warning"]["original_text"] == TEXT for e in envelopes(db)))
    fake.phase = "end"
    await until(lambda: envelopes(db)[-1]["event_type"] == "warning.transmission_ended")
    fake.set_label("Testprogramm")  # the programme label returns after the alert
    fake.phase = "idle"
    await asyncio.sleep(0.8)

    result = envelopes(db)
    assert [e["event_type"] for e in result] == [
        "warning.observed", "warning.updated", "warning.updated", "warning.transmission_ended",
    ]  # fmt: skip
    assert result[1]["warning"]["content_status"] == "partial" and result[2]["warning"]["content_status"] == "complete"
    assert result[-1]["warning"]["original_text"] == TEXT and result[-1]["warning"]["language"] == "de"
    assert all(e["warning"]["original_text"] in (None, TEXT) for e in result)  # never the programme label
    for envelope in result:
        from dabgw.contracts import ENVELOPE

        assert contracts.errors(ENVELOPE, envelope) == []

    await until(lambda: db.scalar("SELECT COUNT(*) FROM raw_artifact_refs WHERE finished_at IS NOT NULL") == 2)
    artifacts = {r["kind"]: dict(r) for r in db.query("SELECT * FROM raw_artifact_refs")}
    assert artifacts["audio"]["size_bytes"] > 1000 and len(artifacts["audio"]["sha256"]) == 64
    assert artifacts["fic"]["size_bytes"] % 32 == 0 and artifacts["fic"]["size_bytes"] > 0
    assert (tmp_path / "artifacts" / artifacts["audio"]["rel_path"]).is_file()


async def test_crc_error_counter_of_the_backend_feeds_the_error_ratio(rig):
    pipeline, fake, _, _, _ = rig
    await until(lambda: pipeline.status()["rf_locked"])
    await asyncio.sleep(0.3)
    fake.crc_errors = 500
    await until(lambda: pipeline.status()["fib_crc_failed"] >= 500)
    status = pipeline.status()
    assert status["fib_crc_error_ratio"] is not None and 0 < status["fib_crc_error_ratio"] < 1
    assert status["fib_window_s"] > 0


async def test_fic_gap_is_reported_as_unknown_reception_and_recovers(rig):
    pipeline, fake, _, db, _ = rig
    await until(lambda: pipeline.status()["asa_state"] == "monitoring")
    fake.phase = "silent"
    fake.synced = False
    await until(lambda: pipeline.status()["receiver_state"] == "no_signal", timeout=10)
    assert pipeline.status()["asa_state"] == "unknown"
    # The change is written to the event log by the next timer tick.
    await until(lambda: any("no_signal" in r["detail"] for r in db.query("SELECT detail FROM decoder_events")))
    fake.phase, fake.synced = "idle", True
    await until(lambda: pipeline.status()["asa_state"] == "monitoring")
    await until(lambda: db.scalar("SELECT COUNT(*) FROM decoder_events WHERE kind = 'reception_state'") >= 3)
    kinds = [r["kind"] for r in db.query("SELECT kind FROM decoder_events")]
    assert "fic_resumed" in kinds
    assert envelopes(db) == []  # a reception gap is never a warning event


async def test_stalled_decoder_is_restarted_a_limited_number_of_times(rig, monkeypatch):
    """The backend answers and claims to be synchronised, but delivers no FIB."""
    pipeline, fake, adapter, db, _ = rig
    monkeypatch.setattr(welle, "STALL_RESTART_AFTER_S", 0.3)
    await until(lambda: pipeline.status()["rf_locked"])
    fake.phase = "silent"
    await until(lambda: fake.restarts >= welle.MAX_RESTARTS_PER_HOUR, timeout=20)
    await until(lambda: adapter.watchdog_state == "gave_up_restarting", timeout=10)
    await asyncio.sleep(1.0)
    assert fake.restarts == welle.MAX_RESTARTS_PER_HOUR  # bounded, then escalated to the operator
    assert db.scalar("SELECT COUNT(*) FROM decoder_events WHERE kind = 'decoder_restart'") == fake.restarts
    fake.phase = "idle"
    await until(lambda: adapter.watchdog_state == "ok")


async def test_no_restart_loop_while_there_is_simply_no_signal(rig, monkeypatch):
    pipeline, fake, adapter, _, _ = rig
    monkeypatch.setattr(welle, "STALL_RESTART_AFTER_S", 0.3)
    await until(lambda: pipeline.status()["rf_locked"])
    fake.phase, fake.synced = "silent", False
    await until(lambda: adapter.watchdog_state == "no_signal", timeout=10)
    await asyncio.sleep(1.5)
    assert fake.restarts == 0


async def test_backend_unreachable_is_an_error_state(tmp_path, contracts, monkeypatch):
    monkeypatch.setenv("DABGW_TIME_SYNCED", "1")
    cfg = settings(tmp_path, decoder__mux_poll_s=0.1, decoder__url="http://decoder.test")
    db = open_gateway_db(tmp_path / "gateway.sqlite")
    pipeline = Pipeline(db, contracts, cfg, Clock(), IdGenerator(), "live", "live:welle", data_dir=tmp_path)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    adapter = WelleAdapter(pipeline, cfg, pipeline.artifacts, httpx_transport=httpx.MockTransport(refuse))
    task = asyncio.create_task(adapter.run())
    await until(lambda: pipeline.status()["backend_error"] is not None)
    assert pipeline.receiver_state() == "error" and pipeline.asa_state() == "unknown"
    await until(lambda: adapter.watchdog_state == "backend_unreachable")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    pipeline.close()
    db.close()


async def test_journaline_objects_of_a_capable_backend_are_collected(rig):
    pipeline, fake, adapter, db, _ = rig
    fake.journaline = {"present": True, "service_type": "journaline", "apptype": 0x44A,
                       "objects": [{"object_id": 1, "type": 3, "title": "Menü", "body": "", "received": 1}]}  # fmt: skip
    adapter._journaline_supported = None  # noqa: SLF001 - probe again
    await until(lambda: adapter.status()["journaline_endpoint"] is True)
    await until(lambda: adapter.status()["services_decoding"] == ["D001"])
    await asyncio.sleep(1.2)
    fake.phase = "trigger"
    await until(lambda: len(envelopes(db)) == 1)
    fake.journaline["objects"].append({"object_id": 9, "type": 2, "title": "Übungswarnung", "body": TEXT, "received": 2})
    fake.phase = "sustain"
    await until(lambda: any(e["warning"]["text_origin"] == "journaline" for e in envelopes(db)))
    warning = envelopes(db)[-1]["warning"]
    assert warning["headline"] == "Übungswarnung" and warning["content_status"] == "unknown"


async def test_reception_settings_go_to_the_supervisor_control_file(rig, tmp_path):
    pipeline, _, adapter, db, cfg = rig
    cfg.set_override("decoder.channel", "11D")
    cfg.set_override("decoder.gain", 20)
    assert adapter.apply_reception_settings("admin") is None
    control = json.loads((tmp_path / "control" / "decoder.json").read_text(encoding="utf-8"))
    assert control["channel"] == "11D" and control["gain"] == 20 and control["written_by"] == "admin"
    assert pipeline.channel == "11D" and pipeline.source.frequency_hz == 222_064_000
    assert "retune" in [r["kind"] for r in db.query("SELECT kind FROM decoder_events")]


def float_array(values) -> bytes:
    values = list(values)
    return struct.pack(f"<{len(values)}f", *values)


async def test_signal_picture_is_read_on_request_without_touching_reception(rig, monkeypatch):
    """Spectrum, impulse response and constellation for the interface (diagnostics only)."""
    pipeline, fake, adapter, db, cfg = rig
    await until(lambda: pipeline.status()["rf_locked"])
    rng = random.Random(4)
    fake.plots["/spectrum"] = float_array(
        math.sqrt((100.0 if 0 < abs(i - 1024) <= 768 else 1.0) * rng.expovariate(1.0)) for i in range(2048)
    )
    fake.plots["/impulseresponse"] = float_array(0.0 if i == 500 else -3.0 if i == 600 else -30.0 for i in range(2048))
    # The constellation is missing (welle-cli answers 404 until a frame was decoded).

    first = await adapter.signal_snapshot()
    assert first["available"] and first["sample_rate_hz"] == 2_048_000
    assert len(first["spectrum"]["db"]) == 512 and -22 < first["spectrum"]["floor_db"] < -18
    assert [p["delay_km"] for p in first["impulse"]["paths"]] == [0.0, 14.6]
    assert first["constellation"] is None
    # What welle-cli itself says about TII is passed on for comparison; our own reading of
    # the null symbol needs more pictures than one.
    assert first["decoder_tii"] == [{"comb": 3, "pattern": 12, "delay_km": 1.2, "error": 0.1}]
    assert first["tii"] is None

    # However many viewers ask at once: one round of four requests to the decoder.
    again = await asyncio.gather(*(adapter.signal_snapshot() for _ in range(6)))
    assert all(snapshot is first for snapshot in again)
    assert adapter.signal_rounds == 1 and fake.plot_requests == 4

    monkeypatch.setattr(welle, "SIGNAL_MIN_INTERVAL_S", 0.0)
    fake.plots["/constellation"] = float_array(rng.choice([45.0, 135.0, -135.0, -45.0]) for _ in range(1200))
    second = await adapter.signal_snapshot()
    assert second["constellation"]["rms_deg"] == 0.0 and len(second["constellation"]["deg"]) == 1200

    # Nothing usable at all, or garbage instead of an array: said so, and reception goes on.
    fake.plots = {"/spectrum": b"abc", "/nullspectrum": b"", "/impulseresponse": b"", "/constellation": float_array([float("nan")] * 1200)}
    third = await adapter.signal_snapshot()
    assert third["available"] is False and "reason" in third
    status = pipeline.status()
    assert status["rf_locked"] and status["backend_error"] is None and fake.fic_readers == 1


def null_symbol(rng: random.Random, codes: list[tuple[int, int]], level: float = 12.0) -> bytes:
    """Magnitudes of a null symbol: noise, and the carrier pairs of the given (main, sub)."""
    from dabgw import signalview as sv

    magnitudes = [math.sqrt(rng.expovariate(1.0)) for _ in range(sv.T_U)]
    for main, sub in codes:
        for block in sv.TII_PATTERNS[main]:
            for offset in sv.TII_SEGMENT_OFFSETS:
                for side in (0, 1):
                    magnitudes[sv.T_U // 2 + offset + 1 + 2 * sub + 48 * block + side] = math.sqrt(level * (1.0 + rng.expovariate(1.0)))
    return float_array(magnitudes)


async def test_transmitters_are_read_from_the_null_symbol_and_the_waterfall_has_a_past(rig, monkeypatch):
    pipeline, fake, adapter, db, cfg = rig
    await until(lambda: pipeline.status()["rf_locked"])
    monkeypatch.setattr(welle, "SIGNAL_MIN_INTERVAL_S", 0.0)
    cfg._set_file_value("decoder.signal_history_step_s", 0.05)  # noqa: SLF001 - a setting of the file, not of the interface
    rng = random.Random(8)
    fake.plots["/spectrum"] = float_array(
        math.sqrt((100.0 if 0 < abs(i - 1024) <= 768 else 1.0) * rng.expovariate(1.0)) for i in range(2048)
    )
    snapshot = None
    for picture in range(40):
        # The identification is sent in every second null symbol only.
        fake.plots["/nullspectrum"] = null_symbol(rng, [(12, 3), (40, 7)] if picture % 2 == 0 else [])
        snapshot = await adapter.signal_snapshot()
        await asyncio.sleep(0.03)
    assert sorted((code["main"], code["sub"]) for code in snapshot["tii"]["codes"]) == [(12, 3), (40, 7)]
    assert snapshot["tii"]["shared"] == [] and snapshot["tii"]["pictures"] == 40
    # One row of the waterfall per step, one byte per bin, the block clearly above the noise.
    rows = list(adapter.signal_history)
    assert 10 <= len(rows) <= 40 and all(len(row) == 512 for _, row in rows)
    assert rows[-1][1][256 + 60] > rows[-1][1][5] + 60 and rows[0][0] < rows[-1][0]
