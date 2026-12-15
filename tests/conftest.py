from __future__ import annotations

from datetime import UTC, datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from orderflow.core.models import AssetClass, Instrument, Side, Trade, Venue
from orderflow.core.sessions import SessionCalendar

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "settings.yaml"
KEY = "binance_usdm:BTCUSDT"


@pytest.fixture
def cairo() -> SessionCalendar:
    return SessionCalendar(ZoneInfo("Africa/Cairo"), time(0, 0))


@pytest.fixture
def btc() -> Instrument:
    return Instrument(
        "BTCUSDT",
        Venue.BINANCE_USDM,
        AssetClass.CRYPTO_PERP,
        tick_size=Decimal("0.1"),
        lot_size=Decimal("0.001"),
        min_notional=Decimal(100),
    )


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def trade(ts: datetime, price: str, size: str, side: Side, tid: int = 0) -> Trade:
    return Trade(KEY, ts, Decimal(price), Decimal(size), side, str(tid))
