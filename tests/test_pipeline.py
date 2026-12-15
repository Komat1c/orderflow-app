from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from orderflow.core.bus import EventBus
from orderflow.core.config import OverflowPolicy
from orderflow.core.models import Side
from orderflow.core.orderbook import L2Book
from orderflow.core.sessions import SessionCalendar
from orderflow.pipeline.bars import (
    BarBuilder,
    epoch_buckets,
    session_anchored_buckets,
    session_buckets,
)
from orderflow.storage.writer import BatchWriter, bar_row, book_row, trade_row

from .conftest import KEY, trade, utc


def test_minute_bars_with_delta() -> None:
    b = BarBuilder("1m", epoch_buckets(timedelta(minutes=1)))
    assert b.on_trade(trade(utc(2026, 1, 1, 0, 0, 5), "100", "2", Side.BUY)) == []
    assert b.on_trade(trade(utc(2026, 1, 1, 0, 0, 30), "98", "5", Side.SELL)) == []
    assert b.on_trade(trade(utc(2026, 1, 1, 0, 0, 59), "99", "1", Side.BUY)) == []
    closed = b.on_trade(trade(utc(2026, 1, 1, 0, 3, 0), "101", "1", Side.BUY))
    assert len(closed) == 1
    bar = closed[0]
    assert (bar.open, bar.high, bar.low, bar.close) == tuple(
        map(Decimal, ("100", "100", "98", "99"))
    )
    assert bar.volume == Decimal(8) and bar.delta == Decimal(-2) and bar.trade_count == 3
    assert bar.start == utc(2026, 1, 1, 0, 0) and bar.end == utc(2026, 1, 1, 0, 1)
    assert b.partial(KEY).start == utc(2026, 1, 1, 0, 3)  # type: ignore[union-attr]


def test_late_trade_dropped_and_clock_flush() -> None:
    b = BarBuilder("1m", epoch_buckets(timedelta(minutes=1)))
    b.on_trade(trade(utc(2026, 1, 1, 0, 1, 10), "100", "1", Side.BUY))
    assert b.on_trade(trade(utc(2026, 1, 1, 0, 0, 59), "100", "1", Side.BUY)) == []
    assert b.late_trades == 1
    assert b.flush_until(utc(2026, 1, 1, 0, 1, 59)) == []
    assert len(b.flush_until(utc(2026, 1, 1, 0, 2))) == 1


def test_session_bars_follow_cairo_days(cairo: SessionCalendar) -> None:
    b = BarBuilder("session", session_buckets(cairo))
    b.on_trade(trade(utc(2026, 12, 14, 21, 59), "100", "1", Side.BUY))  # Dec 14 session
    closed = b.on_trade(trade(utc(2026, 12, 14, 22, 0), "101", "1", Side.BUY))  # Dec 15
    assert closed[0].start == utc(2026, 12, 13, 22) and closed[0].end == utc(2026, 12, 14, 22)
    assert b.partial(KEY).start == utc(2026, 12, 14, 22)  # type: ignore[union-attr]


async def test_bus_drop_oldest() -> None:
    bus = EventBus(queue_size=2, policy=OverflowPolicy.DROP_OLDEST)
    sub = bus.subscribe(int, "ints")
    for i in range(5):
        await bus.publish(i)
    assert sub.dropped == 3
    assert [sub.queue.get_nowait(), sub.queue.get_nowait()] == [3, 4]
    await bus.publish("ignored: no str subscribers")


async def test_bus_block_policy_applies_backpressure() -> None:
    bus = EventBus(queue_size=1, policy=OverflowPolicy.BLOCK)
    sub = bus.subscribe(int, "ints")
    await bus.publish(1)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(bus.publish(2), timeout=0.05)
    assert sub.queue.get_nowait() == 1


class FakeConn:
    def __init__(self) -> None:
        self.copied: list[tuple[str, int]] = []
        self.sql: list[str] = []

    async def execute(self, query: str, *args: Any) -> str:
        self.sql.append(query)
        return "OK"

    async def copy_records_to_table(self, table: str, *, records: Any, columns: Any) -> str:
        assert all(len(r) == len(columns) for r in records)
        self.copied.append((table, len(records)))
        return "COPY"


async def test_batch_writer_is_idempotent_and_batches() -> None:
    conn = FakeConn()
    w = BatchWriter(conn, batch_size=2)
    t = trade(utc(2026, 1, 1), "100", "1", Side.SELL)
    assert trade_row(t)[5] == "S"
    await w.add("trades", trade_row(t))
    assert conn.copied == []
    await w.add("trades", trade_row(t))  # hits batch size -> flush
    assert conn.copied == [("_stage_trades", 2)]
    assert any("ON CONFLICT" in q for q in conn.sql)

    b = BarBuilder("1m", epoch_buckets(timedelta(minutes=1)))
    b.on_trade(t)
    await w.add("bars", bar_row(b.flush_until(utc(2026, 1, 2))[0]))
    book = L2Book(KEY)
    assert book_row(book, utc(2026, 1, 1), 5) is None  # unsynced books are never stored
    await w.flush()
    assert ("_stage_bars", 1) in conn.copied and w.rows_written == 3


def test_session_anchored_4h_bars_never_cross_sessions(cairo: SessionCalendar) -> None:
    bucket = session_anchored_buckets(timedelta(hours=4), cairo)
    # Winter: Cairo day starts 22:00 UTC, so 4h bars run 22-02, 02-06 ... 18-22 UTC.
    assert bucket(utc(2026, 12, 14, 23)) == (utc(2026, 12, 14, 22), utc(2026, 12, 15, 2))
    assert bucket(utc(2026, 12, 15, 21)) == (utc(2026, 12, 15, 18), utc(2026, 12, 15, 22))
    # 23h DST session (2026-04-24): the last bar is truncated to 3h at the session end.
    last = bucket(utc(2026, 4, 24, 20, 30))
    assert last == (utc(2026, 4, 24, 18), utc(2026, 4, 24, 21))
