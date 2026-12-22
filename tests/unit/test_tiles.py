"""Map tiles: fetched by the gateway, cached on disk, never requested by the browser elsewhere."""

from __future__ import annotations

import asyncio
import os
import struct
import time
import zlib

import httpx

from dabgw.tiles import TileProxy


def png(size: int = 2048) -> bytes:
    """A small but valid-looking PNG with ``size`` bytes of image data."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 256, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", os.urandom(size)) + chunk(b"IEND", b""))  # fmt: skip


EMPTY = png(40)  # one flat colour: about a hundred bytes


class Upstream:
    def __init__(self, body: bytes = b"", status: int = 200):
        self.body, self.status, self.requests = body or png(), status, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, content=self.body, headers={"Content-Type": "image/png"})


def proxy(tmp_path, upstream, token=None, cache_days=30.0, cache_mb=200.0, template="https://tiles.invalid/osm/{z}/{x}/{y}.png"):
    return TileProxy(
        tmp_path / "tiles", template=lambda style: template if style == "light" else "", token=lambda: token,
        token_header=lambda: "X-MH-Client", cache_mb=lambda: cache_mb, cache_days=lambda: cache_days,
        max_zoom=lambda: 18, httpx_transport=httpx.MockTransport(upstream),
    )  # fmt: skip


def run(coroutine):
    return asyncio.run(coroutine)


def test_tile_is_fetched_once_and_then_served_from_disk(tmp_path):
    upstream = Upstream()

    async def scenario():
        tiles = proxy(tmp_path, upstream)
        first = await tiles.get("light", 8, 134, 86)
        second = await tiles.get("light", 8, 134, 86)
        dark = await tiles.get("dark", 8, 134, 86)  # no dark address configured: the light one is used
        await tiles.close()
        return first, second, dark, tiles

    first, second, dark, tiles = run(scenario())
    assert first == (upstream.body, "image/png") and second == first and dark == first
    assert [str(r.url) for r in upstream.requests] == ["https://tiles.invalid/osm/8/134/86.png"] * 2  # light, dark
    assert tiles.fetched == 2 and tiles.served_from_cache == 1
    assert "meshhessen-dab-gateway" in upstream.requests[0].headers["user-agent"]
    assert "x-mh-client" not in upstream.requests[0].headers


def test_token_is_sent_only_when_configured(tmp_path):
    upstream = Upstream()

    async def scenario():
        tiles = proxy(tmp_path, upstream, token="secret-token")
        await tiles.get("light", 5, 16, 10)
        await tiles.close()

    run(scenario())
    assert upstream.requests[0].headers["x-mh-client"] == "secret-token"


def test_invalid_coordinates_never_reach_the_tile_server(tmp_path):
    upstream = Upstream()

    async def scenario():
        tiles = proxy(tmp_path, upstream)
        results = [await tiles.get(*args) for args in (
            ("light", 3, 8, 0), ("light", 3, 0, -1), ("light", 19, 0, 0), ("light", -1, 0, 0), ("satellite", 3, 1, 1))]
        await tiles.close()
        return results

    assert run(scenario()) == [None] * 5 and upstream.requests == []


def test_flat_tiles_are_not_served_but_remembered(tmp_path):
    """Outside its coverage the tile server answers with a one-colour tile; the outlines say more."""
    upstream = Upstream(EMPTY)

    async def scenario():
        tiles = proxy(tmp_path, upstream)
        results = [await tiles.get("light", 13, 4148, 2817) for _ in range(3)]
        await tiles.close()
        return results

    assert run(scenario()) == [None, None, None] and len(upstream.requests) == 1


def test_failing_tile_server_is_not_hammered_and_old_tiles_stay_usable(tmp_path):
    good = Upstream()

    async def fill():
        tiles = proxy(tmp_path, good)
        await tiles.get("light", 8, 134, 86)
        await tiles.close()

    run(fill())
    old = time.time() - 40 * 86400
    for path in (tmp_path / "tiles").rglob("*.tile"):
        os.utime(path, (old, old))
    broken = Upstream(b"oops", status=503)

    async def scenario():
        tiles = proxy(tmp_path, broken)
        stale = await tiles.get("light", 8, 134, 86)  # too old, the refresh fails: the old copy is shown
        missing = [await tiles.get("light", 8, 135, y) for y in range(80, 90)]
        await tiles.close()
        return stale, missing, tiles

    stale, missing, tiles = run(scenario())
    assert stale == (good.body, "image/png") and missing == [None] * 10
    assert len(broken.requests) == 1  # after one failure the server is left alone for a while
    assert "503" in tiles.status()["last_error"]


def test_something_that_is_no_image_is_rejected(tmp_path):
    upstream = Upstream(b"<html>" + b"x" * 5000 + b"</html>")

    async def scenario():
        tiles = proxy(tmp_path, upstream)
        result = await tiles.get("light", 8, 134, 86)
        await tiles.close()
        return result

    assert run(scenario()) is None and not list((tmp_path / "tiles").rglob("*.tile"))


def test_oversized_answer_is_cut_off_and_rejected(tmp_path):
    upstream = Upstream(png(3_000_000))

    async def scenario():
        tiles = proxy(tmp_path, upstream)
        result = await tiles.get("light", 8, 134, 86)
        await tiles.close()
        return result

    assert run(scenario()) is None and not list((tmp_path / "tiles").rglob("*.tile"))


def test_no_tile_address_means_no_request(tmp_path):
    upstream = Upstream()

    async def scenario():
        tiles = proxy(tmp_path, upstream, template="")
        result = await tiles.get("light", 8, 134, 86)
        return result, tiles.enabled()

    assert run(scenario()) == (None, False) and upstream.requests == []


def test_cache_is_pruned_to_its_size_limit(tmp_path):
    tiles = proxy(tmp_path, Upstream(), cache_mb=1.0)
    for index in range(30):  # 30 x 100 kB = 3 MB
        path = tmp_path / "tiles" / "light" / "9" / str(index) / "1.tile"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x" * 100_000)
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
    kept = tiles.prune()
    left = sorted(int(p.parent.name) for p in (tmp_path / "tiles").rglob("*.tile"))
    assert kept <= 1024 * 1024 and left and left[-1] == 29 and 0 not in left  # the oldest went first
