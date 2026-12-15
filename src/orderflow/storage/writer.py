"""Batched TimescaleDB writer.

Rows are buffered and written with ``COPY`` into a temp table, then inserted with
``ON CONFLICT DO NOTHING``. That makes reconnect replays idempotent: a trade received
twice is stored once.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from orderflow.core.models import Bar, Instrument, Side, Trade
from orderflow.core.orderbook import L2Book

log = logging.getLogger(__name__)
SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_TRADE_COLS = ("ts", "instrument_key", "trade_id", "price", "size", "aggressor", "recv_ts")
_BAR_COLS = (
    "start_ts",
    "end_ts",
    "instrument_key",
    "interval",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "buy_volume",
    "sell_volume",
    "trade_count",
)
_BOOK_COLS = (
    "ts",
    "instrument_key",
    "bid_prices",
    "bid_sizes",
    "ask_prices",
    "ask_sizes",
    "update_id",
)


class Connection(Protocol):
    async def execute(self, query: str, *args: Any) -> str: ...
    async def copy_records_to_table(
        self, table: str, *, records: Sequence[tuple[Any, ...]], columns: Sequence[str]
    ) -> str: ...


def trade_row(t: Trade) -> tuple[Any, ...]:
    return (
        t.ts,
        t.instrument_key,
        t.trade_id,
        t.price,
        t.size,
        "B" if t.aggressor is Side.BUY else "S",
        t.recv_ts,
    )


def bar_row(b: Bar) -> tuple[Any, ...]:
    return (
        b.start,
        b.end,
        b.instrument_key,
        b.interval,
        b.open,
        b.high,
        b.low,
        b.close,
        b.volume,
        b.buy_volume,
        b.sell_volume,
        b.trade_count,
    )


def book_row(book: L2Book, ts: Any, levels: int) -> tuple[Any, ...] | None:
    if book.last_update_id is None:
        return None
    bids, asks = book.top(levels)
    return (
        ts,
        book.instrument_key,
        [b.price for b in bids],
        [b.size for b in bids],
        [a.price for a in asks],
        [a.size for a in asks],
        book.last_update_id,
    )


async def apply_schema(conn: Connection) -> None:
    await conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


async def upsert_instruments(conn: Connection, instruments: Sequence[Instrument]) -> None:
    for i in instruments:
        await conn.execute(
            """INSERT INTO instruments (instrument_key, venue, symbol, asset_class, tick_size,
                   lot_size, min_notional, contract_multiplier, has_liquid_options)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
               ON CONFLICT (instrument_key) DO UPDATE SET tick_size=EXCLUDED.tick_size,
                   lot_size=EXCLUDED.lot_size, min_notional=EXCLUDED.min_notional,
                   updated_at=now()""",
            i.key,
            i.venue.value,
            i.symbol,
            i.asset_class.value,
            i.tick_size,
            i.lot_size,
            i.min_notional,
            i.contract_multiplier,
            i.has_liquid_options,
        )


class BatchWriter:
    def __init__(self, conn: Connection, batch_size: int) -> None:
        self._conn = conn
        self._batch_size = batch_size
        self._buffers: dict[str, list[tuple[Any, ...]]] = {
            "trades": [],
            "bars": [],
            "book_snapshots": [],
        }
        self._columns = {"trades": _TRADE_COLS, "bars": _BAR_COLS, "book_snapshots": _BOOK_COLS}
        self._conflict = {
            "trades": "(instrument_key, trade_id, ts)",
            "bars": "(instrument_key, interval, start_ts)",
            "book_snapshots": None,
        }
        self._lock = asyncio.Lock()
        self.rows_written = 0

    def pending(self) -> int:
        return sum(len(b) for b in self._buffers.values())

    async def add(self, table: str, row: tuple[Any, ...]) -> None:
        self._buffers[table].append(row)
        if len(self._buffers[table]) >= self._batch_size:
            await self.flush()

    async def flush(self) -> None:
        async with self._lock:
            for table, rows in self._buffers.items():
                if not rows:
                    continue
                batch, self._buffers[table] = rows, []
                try:
                    await self._write(table, batch)
                except Exception:
                    self._buffers[table] = batch + self._buffers[table]
                    raise
                self.rows_written += len(batch)

    async def _write(self, table: str, rows: list[tuple[Any, ...]]) -> None:
        cols = self._columns[table]
        conflict = self._conflict[table]
        if conflict is None:
            await self._conn.copy_records_to_table(table, records=rows, columns=cols)
            return
        tmp = f"_stage_{table}"
        await self._conn.execute(
            f"CREATE TEMP TABLE IF NOT EXISTS {tmp} (LIKE {table} INCLUDING DEFAULTS) "
            "ON COMMIT PRESERVE ROWS"
        )
        await self._conn.execute(f"TRUNCATE {tmp}")
        await self._conn.copy_records_to_table(tmp, records=rows, columns=cols)
        col_list = ", ".join(cols)
        await self._conn.execute(
            f"INSERT INTO {table} ({col_list}) SELECT {col_list} FROM {tmp} "
            f"ON CONFLICT {conflict} DO NOTHING"
        )
