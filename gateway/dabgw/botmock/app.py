"""HTTP front of the bot mock: the Hessenbot side of API v1 as a small web service.

    DABGW_BOTMOCK_TOKENS   comma separated ``token=gateway_id`` pairs
    DABGW_BOTMOCK_DB       SQLite file (default: in memory)
    DABGW_CONTRACTS_DIR    contract directory (default: auto-detect)

For development and contract tests only. It stores what it receives and shows
it under ``/``; it has no radio, no dispatcher and no outgoing connections.
"""

from __future__ import annotations

import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..config import Settings
from ..contracts import Contracts
from .core import BotIngest, ConnectionLost


def _token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else None


def create_bot_app(bot: BotIngest) -> FastAPI:
    app = FastAPI(title="Hessenbot ingest mock (API v1)", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.bot = bot

    async def _guarded(func, request: Request):
        raw = await request.body()
        try:
            status, payload = func(_token(request), raw)
        except ConnectionLost:
            return JSONResponse({"error": "unavailable"}, status_code=503)
        headers = {}
        if isinstance(payload, dict) and payload.get("retry_after"):
            headers["Retry-After"] = str(payload["retry_after"])
        return JSONResponse(payload, status_code=status, headers=headers)

    @app.post("/api/v1/warnings/ingest")
    async def ingest(request: Request):
        return await _guarded(bot.ingest, request)

    @app.post("/api/v1/warnings/receivers/status")
    async def receiver_status(request: Request):
        return await _guarded(bot.receiver_status, request)

    @app.get("/api/v1/warnings/health")
    async def health(request: Request):
        try:
            status, payload = bot.health(_token(request))
        except ConnectionLost:
            return JSONResponse({"error": "unavailable"}, status_code=503)
        return JSONResponse(payload, status_code=status)

    @app.get("/")
    async def overview():
        return {
            "service": "Hessenbot ingest mock - development only, never sends anything",
            "events": bot.event_rows(100),
            "conflicts": bot.conflicts()[-50:],
        }

    return app


def build_from_env() -> FastAPI:
    pairs = {}
    for item in os.environ.get("DABGW_BOTMOCK_TOKENS", "").split(","):
        token, _, gateway_id = item.strip().partition("=")
        if token and gateway_id:
            pairs[token] = gateway_id
    if not pairs:
        raise SystemExit("DABGW_BOTMOCK_TOKENS is empty (expected token=gateway_id[,token=gateway_id])")
    contracts = Contracts(Settings.load().contracts_dir)
    return create_bot_app(BotIngest(contracts, pairs, os.environ.get("DABGW_BOTMOCK_DB", ":memory:")))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(build_from_env(), host="0.0.0.0", port=int(os.environ.get("DABGW_BOTMOCK_PORT", "8090")),
                log_level="warning")
