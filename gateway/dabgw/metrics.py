"""RF and system time series for the diagnostic interface.

Live view: one sample per second, the last 15 minutes are kept in memory.
Storage: detailed samples for ``retention.rf_detail_days``, one-minute roll-ups
for ``retention.rf_rollup_days``, both in the separate metrics database.

Every value has a timestamp; a value that could not be measured is ``None``
("nicht verfügbar"), never zero. An RTL-SDR is not calibrated, so there is no
absolute level in dBm anywhere - only SNR and, where a backend provides it, a
relative level in dBFS.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import statistics
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from .db import Database
from .pipeline import Pipeline

log = logging.getLogger(__name__)

LIVE_SECONDS = 900
RANGES = {"live": 120, "15m": 900, "1h": 3600, "24h": 86400, "7d": 7 * 86400}
MAX_POINTS = 720


class SystemProbe:
    """CPU, memory, temperature and disk without third party packages.

    Values that the platform does not offer stay ``None``.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._cpu_prev: tuple[int, int] | None = None

    def _cpu_pct(self) -> float | None:
        try:
            with open("/proc/stat", encoding="ascii") as fh:
                parts = [int(x) for x in fh.readline().split()[1:9]]
        except (OSError, ValueError):
            return None
        idle, total = parts[3] + parts[4], sum(parts)
        prev, self._cpu_prev = self._cpu_prev, (idle, total)
        if prev is None or total == prev[1]:
            return None
        return round(100.0 * (1.0 - (idle - prev[0]) / (total - prev[1])), 1)

    @staticmethod
    def _meminfo() -> tuple[float | None, float | None]:
        try:
            values = {}
            with open("/proc/meminfo", encoding="ascii") as fh:
                for line in fh:
                    key, _, rest = line.partition(":")
                    values[key] = int(rest.split()[0])
            total, available = values["MemTotal"] / 1024, values["MemAvailable"] / 1024
            return round(total - available, 1), round(total, 1)
        except (OSError, KeyError, ValueError, IndexError):
            return None, None

    @staticmethod
    def _self_status() -> tuple[float | None, int]:
        rss = None
        try:
            with open("/proc/self/status", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        rss = round(int(line.split()[1]) / 1024, 1)
        except (OSError, ValueError, IndexError):
            pass
        return rss, threading.active_count()

    @staticmethod
    def _temperature() -> float | None:
        for path in ("/sys/class/thermal/thermal_zone0/temp", "/host/sys/class/thermal/thermal_zone0/temp"):
            try:
                return round(int(Path(path).read_text().strip()) / 1000.0, 1)
            except (OSError, ValueError):
                continue
        return None

    def sample(self) -> dict[str, Any]:
        used, total = self._meminfo()
        rss, threads = self._self_status()
        try:
            load1 = round(os.getloadavg()[0], 2)
        except (OSError, AttributeError):
            load1 = None
        try:
            usage = shutil.disk_usage(self.data_dir)
            disk_free, disk_total = round(usage.free / 1048576, 1), round(usage.total / 1048576, 1)
        except OSError:
            disk_free = disk_total = None
        return {
            "cpu_pct": self._cpu_pct(), "load1": load1, "mem_used_mb": used, "mem_total_mb": total, "rss_mb": rss,
            "threads": threads, "temp_c": self._temperature(), "disk_free_mb": disk_free, "disk_total_mb": disk_total,
        }  # fmt: skip


class MetricsRecorder:
    def __init__(self, db: Database | None, pipeline: Pipeline, data_dir: Path, gateway_db: Database) -> None:
        self.db = db
        self.pipeline = pipeline
        self.gateway_db = gateway_db
        self.probe = SystemProbe(data_dir)
        self.live: deque[dict[str, Any]] = deque(maxlen=LIVE_SECONDS)
        self._pending: list[dict[str, Any]] = []
        self._prev_counts: tuple[int, int] | None = None
        self._prev_asa: float | None = None
        self.system: dict[str, Any] = {}
        self.system_at: float | None = None
        self._running = False
        self._rolled_until = 0

    # ------------------------------------------------------------------ sampling

    def sample_rf(self, now: float | None = None) -> dict[str, Any]:
        p = self.pipeline
        now = time.time() if now is None else now
        counts = (p.total_ok, p.total_failed)
        prev, self._prev_counts = self._prev_counts, counts
        fresh = p.backend_mono is not None and p.clock.monotonic() - p.backend_mono <= 5
        backend = p.backend if fresh else {}
        asa_seen = p.last_asa_mono is not None and p.last_asa_mono != self._prev_asa
        self._prev_asa = p.last_asa_mono
        sample = {
            "ts": int(now),
            "snr_db": backend.get("snr_db"),
            "signal_dbfs": backend.get("signal_dbfs"),
            "freq_offset_hz": backend.get("frequency_offset_hz"),
            "gain_db": backend.get("gain_db"),
            "fib_ok": None if prev is None else counts[0] - prev[0],
            "fib_crc_failed": None if prev is None else counts[1] - prev[1],
            "rf_locked": int(p.fic_flowing()),
            "ews_seen": int(asa_seen),
        }
        self.live.append(sample)
        self._pending.append(sample)
        return sample

    def sample_system(self) -> dict[str, Any]:
        sample = self.probe.sample()
        sample["db_mb"] = round(self.gateway_db.size_bytes() / 1048576, 2)
        artifacts = self.pipeline.artifacts
        sample["artifacts_mb"] = round(artifacts.used_bytes() / 1048576, 2) if artifacts else None
        self.system, self.system_at = sample, time.time()
        if self.db is not None:
            cols = list(sample)
            with self.db.write() as conn:
                conn.execute(
                    f"INSERT OR REPLACE INTO sys_samples (ts, {', '.join(cols)})"
                    f" VALUES (?, {', '.join('?' for _ in cols)})",
                    (int(self.system_at), *sample.values()),
                )
        return sample

    def flush(self) -> None:
        if self.db is None or not self._pending:
            self._pending.clear()
            return
        rows, self._pending = self._pending, []
        with self.db.write() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO rf_samples (ts, snr_db, signal_dbfs, freq_offset_hz, gain_db, fib_ok,"
                " fib_crc_failed, rf_locked, ews_seen) VALUES (:ts, :snr_db, :signal_dbfs, :freq_offset_hz,"
                " :gain_db, :fib_ok, :fib_crc_failed, :rf_locked, :ews_seen)",
                rows,
            )

    def rollup(self, now: float | None = None) -> int:
        """Condense finished minutes that are not rolled up yet. Returns minutes written."""
        if self.db is None:
            return 0
        now = time.time() if now is None else now
        end = int(now) // 60 * 60
        start = self._rolled_until or int(self.db.scalar("SELECT COALESCE(MAX(ts), 0) FROM rf_rollup") or 0) + 60
        if start <= 60:
            start = int(self.db.scalar("SELECT COALESCE(MIN(ts), 0) FROM rf_samples") or 0) // 60 * 60
        if not start or start >= end:
            return 0
        start = max(start, end - 3 * 86400)  # after a long downtime do not grind through weeks
        rows = self.db.query("SELECT * FROM rf_samples WHERE ts >= ? AND ts < ? ORDER BY ts", (start, end))
        minutes: dict[int, list] = {}
        for row in rows:
            minutes.setdefault(row["ts"] // 60 * 60, []).append(row)
        written = 0
        with self.db.write() as conn:
            for minute, samples in minutes.items():
                snr = [s["snr_db"] for s in samples if s["snr_db"] is not None]
                off = [s["freq_offset_hz"] for s in samples if s["freq_offset_hz"] is not None]
                conn.execute(
                    "INSERT OR REPLACE INTO rf_rollup (ts, samples, snr_min, snr_max, snr_avg, snr_median,"
                    " freq_offset_avg, fib_ok, fib_crc_failed, locked_samples) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        minute, len(samples),
                        min(snr) if snr else None, max(snr) if snr else None,
                        round(statistics.fmean(snr), 2) if snr else None,
                        round(statistics.median(snr), 2) if snr else None,
                        round(statistics.fmean(off), 1) if off else None,
                        sum(s["fib_ok"] or 0 for s in samples), sum(s["fib_crc_failed"] or 0 for s in samples),
                        sum(s["rf_locked"] or 0 for s in samples),
                    ),
                )  # fmt: skip
                written += 1
        self._rolled_until = end
        return written

    # ------------------------------------------------------------------ queries

    def series(self, range_name: str) -> dict[str, Any]:
        """Time series for the charts: at most ``MAX_POINTS`` points per range."""
        span = RANGES.get(range_name, RANGES["15m"])
        now = int(time.time())
        start = now - span
        if span <= LIVE_SECONDS or self.db is None:
            points = [dict(s) for s in self.live if s["ts"] >= start]
            source = "memory"
        elif span <= 3600:
            self.flush()
            points = [dict(r) for r in self.db.query("SELECT * FROM rf_samples WHERE ts >= ? ORDER BY ts", (start,))]
            source = "rf_samples"
        else:
            self.rollup()
            points = [
                {
                    "ts": r["ts"], "snr_db": r["snr_avg"], "snr_min": r["snr_min"], "snr_max": r["snr_max"],
                    "snr_median": r["snr_median"], "freq_offset_hz": r["freq_offset_avg"],
                    "fib_ok": r["fib_ok"], "fib_crc_failed": r["fib_crc_failed"],
                    "rf_locked": round(r["locked_samples"] / r["samples"], 3) if r["samples"] else None,
                    "samples": r["samples"],
                }
                for r in self.db.query("SELECT * FROM rf_rollup WHERE ts >= ? ORDER BY ts", (start,))
            ]  # fmt: skip
            source = "rf_rollup"
        points = _downsample(points, MAX_POINTS)
        snr = [p["snr_db"] for p in points if p.get("snr_db") is not None]
        ok = sum(p.get("fib_ok") or 0 for p in points)
        failed = sum(p.get("fib_crc_failed") or 0 for p in points)
        return {
            "range": range_name, "from": start, "to": now, "source": source, "points": points,
            "summary": {
                "snr_min": min(snr) if snr else None, "snr_max": max(snr) if snr else None,
                "snr_avg": round(statistics.fmean(snr), 2) if snr else None,
                "snr_median": round(statistics.median(snr), 2) if snr else None,
                "fib_ok": ok, "fib_crc_failed": failed,
                "fib_crc_error_ratio": round(failed / (ok + failed), 5) if ok + failed else None,
            },
        }  # fmt: skip

    def around(self, ts: int, before: int = 120, after: int = 180) -> list[dict[str, Any]]:
        """Reception around an event (alert detail view)."""
        if self.db is None:
            return [dict(s) for s in self.live if ts - before <= s["ts"] <= ts + after]
        self.flush()
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM rf_samples WHERE ts BETWEEN ? AND ? ORDER BY ts", (ts - before, ts + after)
            )
        ]

    # ------------------------------------------------------------------ loop

    async def run(self) -> None:
        self._running = True
        tick = 0
        while self._running:
            await asyncio.sleep(1.0)
            tick += 1
            try:
                self.sample_rf()
                if tick % 10 == 0:
                    self.flush()
                if tick % 15 == 1:
                    self.sample_system()
                if tick % 60 == 0:
                    self.rollup()
            except Exception:  # pragma: no cover - metrics must never disturb reception
                log.exception("metrics sampling failed")

    def stop(self) -> None:
        self._running = False
        try:
            self.flush()
        except Exception:  # pragma: no cover
            pass


def _downsample(points: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Bucket means (sums for counters) so that a chart never gets more points than pixels."""
    if len(points) <= limit:
        return points
    size = -(-len(points) // limit)
    out = []
    for i in range(0, len(points), size):
        bucket = points[i : i + size]
        merged: dict[str, Any] = {"ts": bucket[0]["ts"]}
        for key in bucket[0]:
            if key == "ts":
                continue
            values = [b[key] for b in bucket if b.get(key) is not None]
            if not values:
                merged[key] = None
            elif key in ("fib_ok", "fib_crc_failed", "samples"):
                merged[key] = sum(values)
            elif key == "snr_min":
                merged[key] = min(values)
            elif key == "snr_max":
                merged[key] = max(values)
            else:
                merged[key] = round(statistics.fmean(values), 3)
        out.append(merged)
    return out
