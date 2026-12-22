"""Background map tiles, fetched by the gateway and kept on disk.

The browser never loads a tile from another host: it asks the gateway, and the
gateway asks the configured tile server once and then serves its copy. That
keeps the interface usable offline for every area that has been looked at, and
it lets the gateway add the access token of the tile server, which a browser
cannot do for an image.

Without a reachable tile server the map simply has no background; the bundled
outlines stay visible.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Callable

import httpx

from . import __version__

log = logging.getLogger(__name__)

STYLES = ("light", "dark")
MAX_TILE_BYTES = 1_500_000
# A tile this small is one flat colour: the tile server has no map data there (outside its
# coverage, or open sea). The bundled outlines say more than an empty tile, so it is not served.
EMPTY_TILE_BYTES = 200
_SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF")  # png, jpeg, webp


def _media_type(data: bytes) -> str | None:
    if data.startswith(_SIGNATURES[0]):
        return "image/png"
    if data.startswith(_SIGNATURES[1]):
        return "image/jpeg"
    if data.startswith(_SIGNATURES[2]) and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class TileProxy:
    def __init__(
        self,
        cache_dir: Path,
        template: Callable[[str], str],
        token: Callable[[], str | None],
        token_header: Callable[[], str],
        cache_mb: Callable[[], float],
        cache_days: Callable[[], float],
        max_zoom: Callable[[], int],
        httpx_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.cache_dir = cache_dir
        self._template = template
        self._token = token
        self._token_header = token_header
        self._cache_mb = cache_mb
        self._cache_days = cache_days
        self._max_zoom = max_zoom
        self._httpx_transport = httpx_transport
        self._client: httpx.AsyncClient | None = None
        self._limit = asyncio.Semaphore(6)
        self._pause_until = 0.0
        self._written = 0
        self._pruning = False
        self.fetched = 0
        self.served_from_cache = 0
        self.last_error: str | None = None
        self.last_error_at: float | None = None
        self.last_ok_at: float | None = None

    # ---------------------------------------------------------------- public

    def enabled(self) -> bool:
        """The light address is the switch: without it there are no tiles at all."""
        return bool(self._template("light"))

    def status(self) -> dict:
        return {
            "enabled": self.enabled(),
            "fetched": self.fetched,
            "served_from_cache": self.served_from_cache,
            "last_error": self.last_error,
            "last_error_age_s": round(time.time() - self.last_error_at) if self.last_error_at else None,
            "last_ok_age_s": round(time.time() - self.last_ok_at) if self.last_ok_at else None,
        }

    async def get(self, style: str, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        """Tile bytes and media type, or ``None`` when there is no such tile to show."""
        if style not in STYLES or not 0 <= z <= min(22, self._max_zoom()) or not (0 <= x < 2**z and 0 <= y < 2**z):
            return None
        if not self.enabled():
            return None
        template = self._template(style) or self._template("light")
        path = self.cache_dir / style / str(z) / str(x) / f"{y}.tile"
        cached = await asyncio.to_thread(self._read, path)
        if cached is not None and cached[1] < self._cache_days() * 86400:
            self.served_from_cache += 1
            return self._usable(cached[0])
        fresh = await self._fetch(template, z, x, y)
        if fresh is not None:
            await asyncio.to_thread(self._write, path, fresh)  # empty ones too: no need to ask again
            return self._usable(fresh)
        if cached is not None:  # the tile server is away: an old tile is better than none
            self.served_from_cache += 1
            return self._usable(cached[0])
        return None

    @staticmethod
    def _usable(data: bytes) -> tuple[bytes, str] | None:
        if len(data) <= EMPTY_TILE_BYTES:
            return None
        return data, _media_type(data) or "image/png"

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ---------------------------------------------------------------- upstream

    async def _fetch(self, template: str, z: int, x: int, y: int) -> bytes | None:
        if time.monotonic() < self._pause_until:
            return None
        url = template.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        headers = {"User-Agent": f"meshhessen-dab-gateway/{__version__}", "Accept": "image/*"}
        token = self._token()
        if token and self._token_header():
            headers[self._token_header()] = token
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=False, transport=self._httpx_transport,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            )  # fmt: skip
        try:
            async with self._limit, self._client.stream("GET", url, headers=headers) as response:
                status = response.status_code
                data = b""
                if status == 200:
                    # Never buffer more than a tile can be, whatever the other side sends.
                    async for part in response.aiter_bytes():
                        data += part
                        if len(data) > MAX_TILE_BYTES:
                            break
        except httpx.HTTPError as exc:
            self._failed(f"Kachel-Server nicht erreichbar: {type(exc).__name__}", pause_s=30.0)
            return None
        if status == 404:
            return None  # outside the coverage of the tile server; not a fault
        if status != 200:
            self._failed(f"Kachel-Server antwortet mit HTTP {status}",
                         pause_s=120.0 if status in (401, 403, 429) else 15.0)  # fmt: skip
            return None
        if len(data) > MAX_TILE_BYTES or _media_type(data) is None:
            self._failed("Kachel-Server liefert kein Bild", pause_s=15.0)
            return None
        self.fetched += 1
        self.last_ok_at = time.time()
        return data

    def _failed(self, message: str, pause_s: float) -> None:
        if message != self.last_error:
            log.warning("map tiles: %s", message)
        self.last_error, self.last_error_at = message, time.time()
        self._pause_until = time.monotonic() + pause_s

    # ---------------------------------------------------------------- disk

    @staticmethod
    def _read(path: Path) -> tuple[bytes, float] | None:
        try:
            age = time.time() - path.stat().st_mtime
            return path.read_bytes(), age
        except OSError:
            return None

    def _write(self, path: Path, data: bytes) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_bytes(data)
            os.replace(temporary, path)
        except OSError as exc:
            log.warning("map tiles: cannot write the cache: %s", exc)
            return
        self._written += 1
        if self._written % 200 == 1 and not self._pruning:
            self._pruning = True
            try:
                self.prune()
            finally:
                self._pruning = False

    def prune(self) -> int:
        """Delete the oldest tiles once the cache exceeds its size limit. Returns bytes kept."""
        limit = max(1.0, float(self._cache_mb())) * 1024 * 1024
        files: list[tuple[float, int, Path]] = []
        for root, _dirs, names in os.walk(self.cache_dir):
            for name in names:
                path = Path(root) / name
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if name.endswith(".tmp") and time.time() - stat.st_mtime > 300:
                    path.unlink(missing_ok=True)
                    continue
                files.append((stat.st_mtime, stat.st_size, path))
        total = sum(size for _mtime, size, _path in files)
        if total <= limit:
            return total
        files.sort()
        for _mtime, size, path in files:
            if total <= limit * 0.8:
                break
            try:
                path.unlink()
                total -= size
            except OSError:
                continue
        return total
