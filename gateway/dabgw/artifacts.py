"""Raw artefacts kept next to the database: FIC excerpts and alert audio.

Large files have their own quota and are handled as a ring: when the quota is
exceeded the oldest finished files go first. Warnings themselves live in the
database and are never touched by this. There is no continuous IQ recording.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
from collections import deque
from pathlib import Path
from typing import BinaryIO

from .clock import Clock
from .db import Database
from .util import rfc3339_ms

log = logging.getLogger(__name__)

_SAFE = re.compile(r"[^A-Za-z0-9._-]")
FIB_RATE = 125.0  # FIBs per second in DAB transmission mode I (12 per 96 ms frame)


class ArtifactStore:
    def __init__(
        self, db: Database, data_dir: Path, clock: Clock, quota_mb: float, decoder_name: str, decoder_version: str,
        origin: str,
    ) -> None:  # fmt: skip
        self.db = db
        self.root = Path(data_dir) / "artifacts"
        self.clock = clock
        self.quota_bytes = int(quota_mb * 1024 * 1024)
        self.decoder_name = decoder_name
        self.decoder_version = decoder_version
        self.origin = origin
        self._open: set[int] = set()

    def begin(self, alert_id: str | None, kind: str, extension: str, note: str | None = None) -> tuple[int, Path]:
        name = f"{_SAFE.sub('_', alert_id or 'unassigned')}-{self.clock.now().strftime('%Y%m%dT%H%M%S')}.{extension}"
        rel = Path(kind) / name
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db.write() as conn:
            artifact_id = int(
                conn.execute(
                    "INSERT INTO raw_artifact_refs (alert_id, kind, rel_path, created_at, decoder_name,"
                    " decoder_version, origin, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (alert_id, kind, rel.as_posix(), rfc3339_ms(self.clock.now()), self.decoder_name,
                     self.decoder_version, self.origin, note),
                ).lastrowid
            )  # fmt: skip
        self._open.add(artifact_id)
        return artifact_id, path

    def finish(self, artifact_id: int, path: Path, note: str | None = None) -> None:
        self._open.discard(artifact_id)
        size, digest = 0, None
        if path.exists():
            sha = hashlib.sha256()
            with open(path, "rb") as fh:
                for block in iter(lambda: fh.read(65536), b""):
                    sha.update(block)
                    size += len(block)
            digest = sha.hexdigest()
        with self.db.write() as conn:
            conn.execute(
                "UPDATE raw_artifact_refs SET size_bytes = ?, sha256 = ?, finished_at = ?,"
                " note = COALESCE(?, note) WHERE id = ?",
                (size, digest, rfc3339_ms(self.clock.now()), note, artifact_id),
            )
        self.enforce_quota()

    def path_of(self, rel_path: str) -> Path | None:
        """Resolve a stored relative path; refuses anything outside the artefact root."""
        path = (self.root / rel_path).resolve()
        try:
            path.relative_to(self.root.resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    def used_bytes(self) -> int:
        return int(
            self.db.scalar("SELECT COALESCE(SUM(size_bytes), 0) FROM raw_artifact_refs WHERE deleted_at IS NULL") or 0
        )

    def enforce_quota(self) -> int:
        """Delete the oldest finished artefacts until the quota is met. Returns files removed."""
        removed = 0
        used = self.used_bytes()
        if used <= self.quota_bytes:
            return 0
        rows = self.db.query(
            "SELECT id, rel_path, size_bytes FROM raw_artifact_refs"
            " WHERE deleted_at IS NULL AND finished_at IS NOT NULL ORDER BY created_at"
        )
        for row in rows:
            if used <= self.quota_bytes:
                break
            if row["id"] in self._open:
                continue
            self.delete(row["id"], row["rel_path"], "quota")
            used -= row["size_bytes"]
            removed += 1
        if removed:
            log.warning("artefact quota reached: removed %d old file(s)", removed)
        return removed

    def delete_for_alerts(self, alert_ids: list[str], reason: str) -> int:
        """Delete the finished recordings of the given warning instances. Returns files removed."""
        removed = 0
        for start in range(0, len(alert_ids), 200):
            chunk = alert_ids[start:start + 200]
            rows = self.db.query(
                "SELECT id, rel_path FROM raw_artifact_refs WHERE deleted_at IS NULL AND finished_at IS NOT NULL"
                f" AND alert_id IN ({','.join('?' * len(chunk))})",
                tuple(chunk),
            )
            for row in rows:
                if row["id"] in self._open:
                    continue
                self.delete(row["id"], row["rel_path"], reason)
                removed += 1
        return removed

    def delete(self, artifact_id: int, rel_path: str, reason: str) -> None:
        with contextlib.suppress(OSError):
            (self.root / rel_path).unlink()
        with self.db.write() as conn:
            conn.execute(
                "UPDATE raw_artifact_refs SET deleted_at = ?, note = ? WHERE id = ?",
                (rfc3339_ms(self.clock.now()), f"deleted:{reason}", artifact_id),
            )


class FicRecorder:
    """Keeps the last seconds of valid FIBs and writes an excerpt per alert.

    The file is a plain concatenation of 32 byte FIBs - the format of the
    welle-cli ``/fic`` stream - and can be fed back through the replay source.
    """

    def __init__(self, store: ArtifactStore, clock: Clock, pre_s: float, post_s: float, max_s: float,
                 enabled: bool = True) -> None:  # fmt: skip
        self.store = store
        self.clock = clock
        self.enabled = enabled
        self.pre_s, self.post_s, self.max_s = pre_s, post_s, max_s
        self._ring: deque[tuple[float, bytes]] = deque(maxlen=int(max(pre_s, 1) * FIB_RATE * 1.2))
        self._active: dict[str, dict] = {}

    def feed(self, fib: bytes) -> None:
        now = self.clock.monotonic()
        self._ring.append((now, fib))
        for rec in self._active.values():
            rec["fh"].write(fib)
            rec["fibs"] += 1

    def start(self, alert_id: str) -> None:
        if not self.enabled or alert_id in self._active:
            return
        try:
            artifact_id, path = self.store.begin(alert_id, "fic", "fic")
            fh: BinaryIO = open(path, "wb")
        except OSError as exc:
            log.error("cannot start FIC recording: %s", exc)
            return
        edge = self.clock.monotonic() - self.pre_s
        pre = [fib for at, fib in self._ring if at >= edge]
        fh.write(b"".join(pre))
        self._active[alert_id] = {
            "id": artifact_id, "path": path, "fh": fh, "fibs": len(pre),
            "started": self.clock.monotonic(), "stop_at": None,
        }  # fmt: skip

    def stop(self, alert_id: str) -> None:
        """Schedule the end of a recording (post buffer still runs)."""
        rec = self._active.get(alert_id)
        if rec is not None and rec["stop_at"] is None:
            rec["stop_at"] = self.clock.monotonic() + self.post_s

    def tick(self) -> None:
        now = self.clock.monotonic()
        for alert_id, rec in list(self._active.items()):
            too_long = now - rec["started"] > self.max_s
            if (rec["stop_at"] is not None and now >= rec["stop_at"]) or too_long:
                self._close(alert_id, "max_duration" if too_long else None)

    def close_all(self) -> None:
        for alert_id in list(self._active):
            self._close(alert_id, None)

    def _close(self, alert_id: str, note: str | None) -> None:
        rec = self._active.pop(alert_id)
        with contextlib.suppress(OSError):
            rec["fh"].close()
        self.store.finish(rec["id"], rec["path"], note or f"fibs={rec['fibs']};valid_crc_only")
