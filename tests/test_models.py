from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from orderflow.core.models import Bar, Instrument, Side, Trade

from .conftest import KEY, trade, utc


def test_tick_round_trip(btc: Instrument) -> None:
    assert btc.to_ticks(Decimal("100000.3")) == 1000003
    assert btc.from_ticks(1000003) == Decimal("100000.3")
    with pytest.raises(ValueError):
        btc.to_ticks(Decimal("100000.35"))
    assert btc.to_ticks(Decimal("100000.35"), strict=False) == 1000004  # half-even
    assert btc.key == "binance_usdm:BTCUSDT"


def test_trade_validation() -> None:
    t = trade(utc(2026, 1, 1), "100", "2", Side.SELL)
    assert t.signed_size == Decimal(-2)
    assert t.notional == Decimal(200)
    with pytest.raises(ValueError):
        Trade(
            KEY,
            datetime(2026, 1, 1),  # noqa: DTZ001 - naive on purpose
            Decimal(1),
            Decimal(1),
            Side.BUY,
            "x",
        )
    with pytest.raises(ValueError):
        trade(utc(2026, 1, 1), "100", "0", Side.BUY)


def test_bar_validation() -> None:
    d = Decimal
    ok = Bar(
        KEY,
        "1m",
        utc(2026, 1, 1),
        utc(2026, 1, 1, 0, 1),
        d(10),
        d(12),
        d(9),
        d(11),
        d(5),
        d(3),
        d(2),
        4,
    )
    assert ok.delta == d(1)
    with pytest.raises(ValueError):
        Bar(
            KEY,
            "1m",
            utc(2026, 1, 1),
            utc(2026, 1, 1, 0, 1),
            d(10),
            d(10.5),
            d(9),
            d(11),
            d(5),
            d(3),
            d(2),
            4,
        )


def test_side_opposite() -> None:
    assert Side.BUY.opposite is Side.SELL
