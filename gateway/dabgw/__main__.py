"""Entry point: ``python -m dabgw``."""

from __future__ import annotations

import logging
import sys

import uvicorn

from . import __version__
from .config import ConfigError, Settings
from .runtime import Runtime
from .util import setup_logging
from .web.app import create_app


def main() -> int:
    try:
        settings = Settings.load()
    except (ConfigError, OSError, ValueError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    setup_logging(str(settings.get("gateway.log_level")))
    log = logging.getLogger("dabgw")
    log.info("MeshHessen DAB+ Warning Gateway %s starting, data in %s", __version__, settings.data_dir)
    try:
        runtime = Runtime(settings)
    except Exception:
        log.exception("start-up failed")
        return 1
    ui = settings.section("ui")
    uvicorn.run(
        create_app(runtime, loop_watchdog=True),
        host=str(ui["bind"]),
        port=int(ui["port"]),
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
