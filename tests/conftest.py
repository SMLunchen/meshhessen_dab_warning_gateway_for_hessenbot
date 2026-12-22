"""Shared test helpers.

All tests run without SDR, network or external services. Signalling is built
with the fixture encoder (``dabgw.fic.encoder``) and is synthetic by definition.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gateway"))
sys.path.insert(0, str(ROOT / "processor-example"))
sys.path.insert(0, str(ROOT / "tools"))

from dabgw.clock import DeterministicIds, VirtualClock  # noqa: E402
from dabgw.contracts import Contracts  # noqa: E402
from dabgw.db import open_gateway_db  # noqa: E402

CONTRACTS_DIR = ROOT / "contracts"
START = datetime(2026, 12, 22, 13, 44, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="session")
def contracts() -> Contracts:
    return Contracts(CONTRACTS_DIR)


@pytest.fixture
def clock() -> VirtualClock:
    return VirtualClock(START, "synced")


@pytest.fixture
def ids() -> DeterministicIds:
    return DeterministicIds("test")


@pytest.fixture
def db(tmp_path):
    database = open_gateway_db(tmp_path / "gateway.sqlite")
    yield database
    database.close()
