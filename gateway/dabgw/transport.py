"""How events leave the gateway: HTTPS to the bot, or the simulated bot of the test namespace."""

from __future__ import annotations

import json
import ssl
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .botmock.core import BotIngest, ConnectionLost

INGEST_PATH = "/api/v1/warnings/ingest"
STATUS_PATH = "/api/v1/warnings/receivers/status"
HEALTH_PATH = "/api/v1/warnings/health"


@dataclass
class Reply:
    status: int | None  # None: no HTTP response (connection error, timeout)
    body: str = ""
    retry_after_s: float | None = None
    error: str | None = None
    duration_ms: int = 0

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


class Transport(Protocol):
    description: str

    async def post(self, path: str, body: bytes) -> Reply: ...

    async def get(self, path: str) -> Reply: ...

    async def close(self) -> None: ...


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, min(float(value), 3600.0))
    except ValueError:
        return None


class HttpTransport:
    """HTTPS (or explicitly allowed HTTP) to the bot. The token only ever travels in the
    Authorization header and is never logged."""

    def __init__(self, base_url: str, token: str | None, ca_file: str | None, connect_timeout_s: float,
                 timeout_s: float, httpx_transport: httpx.AsyncBaseTransport | None = None) -> None:  # fmt: skip
        self.description = base_url
        verify: Any = True
        if ca_file:
            verify = ssl.create_default_context(cafile=ca_file)
        headers = {"Content-Type": "application/json", "User-Agent": "meshhessen-dab-gateway"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        options: dict[str, Any] = {"transport": httpx_transport} if httpx_transport is not None else {"verify": verify}
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            follow_redirects=False,  # never carry the token to another host
            trust_env=False,  # no proxy from the environment
            **options,
        )

    async def _request(self, method: str, path: str, body: bytes | None) -> Reply:
        started = time.monotonic()
        try:
            response = await self._client.request(method, path, content=body)
        except httpx.HTTPError as exc:
            return Reply(None, error=f"{type(exc).__name__}: {exc}"[:300],
                         duration_ms=int((time.monotonic() - started) * 1000))  # fmt: skip
        return Reply(
            response.status_code,
            response.text[:4000],
            _retry_after(response.headers.get("Retry-After")),
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def post(self, path: str, body: bytes) -> Reply:
        return await self._request("POST", path, body)

    async def get(self, path: str) -> Reply:
        return await self._request("GET", path, None)

    async def close(self) -> None:
        await self._client.aclose()


class SimulatedBotTransport:
    """In-process bot mock. Nothing leaves the gateway."""

    description = "simulierter Bot (intern)"

    def __init__(self, bot: BotIngest, token: str) -> None:
        self.bot = bot
        self.token = token

    def _call(self, func, *args) -> Reply:
        started = time.monotonic()
        try:
            status, body = func(*args)
        except ConnectionLost as exc:
            return Reply(None, error=str(exc))
        retry_after = body.get("retry_after") if isinstance(body, dict) else None
        return Reply(status, json.dumps(body), retry_after, duration_ms=int((time.monotonic() - started) * 1000))

    async def post(self, path: str, body: bytes) -> Reply:
        if path == INGEST_PATH:
            return self._call(self.bot.ingest, self.token, body)
        if path == STATUS_PATH:
            return self._call(self.bot.receiver_status, self.token, body)
        return Reply(404, "{}")

    async def get(self, path: str) -> Reply:
        if path == HEALTH_PATH:
            return self._call(self.bot.health, self.token)
        return Reply(404, "{}")

    async def close(self) -> None:
        return None
