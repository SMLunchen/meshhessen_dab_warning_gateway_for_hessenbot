"""Replay of recorded or synthetic decoder data without an SDR.

Two inputs are understood:

``*.jsonl``  A timeline. The first line is a ``meta`` object, every further
             line an event with ``t`` (seconds from the start)::

                 {"type": "meta", "name": "...", "start_time": "2026-12-22T13:44:00Z", ...}
                 {"t": 0.0, "type": "fib", "hex": "<64 hex digits>"}
                 {"t": 12.3, "type": "dls", "sid": "D001", "label": "...", "lang": 8}
                 {"t": 12.3, "type": "journaline", "objects": [...]}
                 {"t": 1.0, "type": "rf", "snr_db": 18.5, "frequency_offset_hz": 12}
                 {"t": 0.0, "type": "monitor", "sids": ["D001"]}
                 {"t": 5.0, "type": "crc_errors", "total": 3}

``*.fic``    A plain sequence of 32 byte FIBs as written by the gateway's FIC
             recorder or taken from the welle-cli ``/fic`` stream. Timing is
             reconstructed from the FIB rate of transmission mode I. Such a
             file contains valid FIBs only, so reception gaps are not visible.

Replay always runs with ``mode = replay`` in the test namespace and with a
virtual clock taken from the fixture. The same fixture therefore produces the
same identifiers, timestamps and envelopes on every run.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..artifacts import FIB_RATE
from ..fic.crc import FIB_LEN
from ..pipeline import Pipeline
from ..util import parse_rfc3339

DEFAULT_START = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
MAX_FIXTURE_BYTES = 64 * 1024 * 1024


class FixtureError(ValueError):
    pass


@dataclass
class Fixture:
    name: str
    meta: dict[str, Any]
    events: list[dict[str, Any]] = field(default_factory=list)
    sha256: str = ""

    @property
    def start_time(self) -> datetime:
        value = self.meta.get("start_time")
        return parse_rfc3339(value) if value else DEFAULT_START

    @property
    def duration(self) -> float:
        last = self.events[-1]["t"] if self.events else 0.0
        return float(last) + float(self.meta.get("tail_s", 5.0))

    @property
    def seed(self) -> str:
        return f"{self.name}:{self.sha256}"


def load_fixture(path: str | Path) -> Fixture:
    path = Path(path)
    if path.stat().st_size > MAX_FIXTURE_BYTES:
        raise FixtureError("fixture file too large")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if path.suffix == ".fic":
        if len(data) % FIB_LEN:
            raise FixtureError("FIC file length is not a multiple of 32 bytes")
        events = [
            {"t": round(i / FIB_RATE, 4), "type": "fib", "hex": data[i * FIB_LEN : (i + 1) * FIB_LEN].hex()}
            for i in range(len(data) // FIB_LEN)
        ]
        meta = {"type": "meta", "name": path.stem, "description": "raw FIC recording", "synthetic": False}
        return Fixture(path.stem, meta, events, digest)
    if path.suffix != ".jsonl":
        raise FixtureError("unsupported fixture type (use .jsonl or .fic)")
    return parse_fixture(data.decode("utf-8"), path.stem, digest)


def parse_fixture(text: str, name: str, digest: str | None = None) -> Fixture:
    meta: dict[str, Any] = {"type": "meta", "name": name}
    events: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise FixtureError(f"line {number}: {exc}") from exc
        if not isinstance(obj, dict) or "type" not in obj:
            raise FixtureError(f"line {number}: object with a type expected")
        if obj["type"] == "meta":
            meta = obj
            continue
        if not isinstance(obj.get("t"), (int, float)) or obj["t"] < 0:
            raise FixtureError(f"line {number}: event without a valid time")
        events.append(obj)
    events.sort(key=lambda e: e["t"])
    return Fixture(str(meta.get("name") or name), meta, events, digest or hashlib.sha256(text.encode()).hexdigest())


def timeline(fixture: Fixture, tick_s: float = 0.5) -> Iterator[tuple[float, dict[str, Any] | None]]:
    """Events in order, interleaved with timer ticks (event ``None``)."""
    next_tick = 0.0
    for event in fixture.events:
        while next_tick <= event["t"]:
            yield next_tick, None
            next_tick = round(next_tick + tick_s, 6)
        yield float(event["t"]), event
    end = fixture.duration
    while next_tick <= end:
        yield next_tick, None
        next_tick = round(next_tick + tick_s, 6)


def apply_event(pipeline: Pipeline, event: dict[str, Any]) -> None:
    kind = event["type"]
    if kind == "fib":
        pipeline.feed_fib(bytes.fromhex(event["hex"]))
    elif kind == "dls":
        pipeline.feed_dls(int(str(event["sid"]), 16), str(event["label"]), event.get("lang"))
    elif kind == "journaline":
        pipeline.feed_journaline(list(event.get("objects") or []))
    elif kind == "rf":
        pipeline.feed_backend({k: v for k, v in event.items() if k not in ("t", "type")})
    elif kind == "monitor":
        pipeline.note_monitoring({int(str(s), 16) for s in event.get("sids", [])})
    elif kind == "crc_errors":
        pipeline.feed_crc_errors(int(event["total"]))
    elif kind in ("comment", "mark"):
        pass
    else:
        raise FixtureError(f"unknown event type {kind!r}")


def run_fixture(fixture: Fixture, pipeline: Pipeline, tick_s: float = 0.5, until: float | None = None,
                start_at: float = 0.0) -> None:  # fmt: skip
    """Run a fixture synchronously against a pipeline with a virtual clock."""
    clock = pipeline.clock
    for at, event in timeline(fixture, tick_s):
        if at < start_at:
            continue
        if until is not None and at > until:
            break
        clock.advance_to(at)  # type: ignore[attr-defined]
        if event is None:
            pipeline.tick()
        else:
            apply_event(pipeline, event)
