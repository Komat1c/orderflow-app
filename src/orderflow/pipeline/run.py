"""Live data pipeline: venue adapters -> bus -> bar builders + TimescaleDB writer.

Usage:
    TIMESCALE_DSN=postgresql://... python -m orderflow.pipeline.run --config config/settings.yaml
    python -m orderflow.pipeline.run --config config/settings.yaml --no-db   # console only
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import UTC, datetime

from orderflow.adapters.binance import BinanceUSDMAdapter
from orderflow.adapters.deribit import DeribitOptionsClient
from orderflow.core.bus import EventBus
from orderflow.core.config import BarAlignment, Settings, load_settings
from orderflow.core.logging_setup import configure_logging
from orderflow.core.models import Bar, BookUpdate, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import IcebergDetector
from orderflow.modules.gex import GexResult, compute_gex
from orderflow.pipeline.bars import (
    BarBuilder,
    epoch_buckets,
    session_anchored_buckets,
    session_buckets,
)
from orderflow.storage.writer import BatchWriter, bar_row, book_row, trade_row

log = logging.getLogger("orderflow.pipeline")


def build_bar_builders(settings: Settings, calendar: SessionCalendar) -> list[BarBuilder]:
    builders = []
    for label, delta in settings.bars.interval_deltas():
        if settings.bars.align is BarAlignment.SESSION:
            bucket = session_anchored_buckets(delta, calendar)
        else:
            bucket = epoch_buckets(delta)
        builders.append(BarBuilder(label, bucket))
    if settings.bars.session_bars:
        builders.append(BarBuilder("session", session_buckets(calendar)))
    return builders


class Pipeline:
    def __init__(self, settings: Settings, writer: BatchWriter | None) -> None:
        self.s = settings
        self.calendar = SessionCalendar.from_settings(settings.session)
        self.bus = EventBus(settings.bus.queue_size, settings.bus.overflow_policy)
        self.writer = writer
        self.builders = build_bar_builders(settings, self.calendar)
        self.adapter = BinanceUSDMAdapter(
            settings.data.binance_usdm,
            settings.data.reconnect,
            settings.data.http_timeout_s,
            settings.data.max_buffered_depth_events,
            settings.symbols_for(Venue.BINANCE_USDM),
        )
        self.icebergs = {
            sym: IcebergDetector(f"{Venue.BINANCE_USDM.value}:{sym}", settings.iceberg)
            for sym in settings.symbols_for(Venue.BINANCE_USDM)
        }
        self.gex: dict[str, GexResult] = {}  # currency -> latest snapshot
        self._deribit = DeribitOptionsClient(settings.gex, settings.data.http_timeout_s)
        self._trade_sub = self.bus.subscribe(Trade, "bars+storage")
        self._bar_sub = self.bus.subscribe(Bar, "bar-storage")

    async def _on_trade(self, trade: Trade) -> None:
        detector = self.icebergs.get(trade.instrument_key.split(":", 1)[1])
        if detector is not None:
            detector.on_trade(trade)
        await self.bus.publish(trade)

    async def _on_book(self, update: BookUpdate) -> None:
        """The adapter has already applied ``update`` to its book; check for icebergs."""
        symbol = update.instrument_key.split(":", 1)[1]
        detector = self.icebergs.get(symbol)
        if detector is None:
            return
        for ev in detector.on_book(self.adapter.books[symbol], update.ts):
            log.info(
                "iceberg %s %s @ %s: executed %s vs displayed peak %s, %d refreshes",
                symbol, "bid" if ev.resting_side.value == "buy" else "ask", ev.price,
                ev.executed, ev.displayed_peak, ev.refreshes,
            )  # fmt: skip

    async def _consume_trades(self) -> None:
        while True:
            trade = await self._trade_sub.queue.get()
            if self.writer:
                await self.writer.add("trades", trade_row(trade))
            for b in self.builders:
                for bar in b.on_trade(trade):
                    await self.bus.publish(bar)

    async def _consume_bars(self) -> None:
        while True:
            bar = await self._bar_sub.queue.get()
            log.info(
                "bar %s %s %s O=%s H=%s L=%s C=%s V=%s delta=%s",
                bar.instrument_key,
                bar.interval,
                bar.start.isoformat(),
                bar.open,
                bar.high,
                bar.low,
                bar.close,
                bar.volume,
                bar.delta,
            )
            if self.writer:
                await self.writer.add("bars", bar_row(bar))

    async def _clock(self) -> None:
        """Close bars in quiet markets and flush storage on a fixed cadence."""
        while True:
            await asyncio.sleep(self.s.storage.flush_interval_s)
            now = datetime.now(UTC)
            for b in self.builders:
                for bar in b.flush_until(now):
                    await self.bus.publish(bar)
            if self.writer:
                await self.writer.flush()

    async def _book_snapshots(self) -> None:
        while True:
            await asyncio.sleep(self.s.storage.book_snapshot_interval_s)
            if not self.writer:
                continue
            now = datetime.now(UTC)
            for book in self.adapter.books.values():
                row = book_row(book, now, self.s.storage.book_snapshot_levels)
                if row:
                    await self.writer.add("book_snapshots", row)

    async def _gex_poller(self) -> None:
        """Refresh Deribit GEX for each configured currency; failures keep the last value."""
        currencies = sorted(set(self.s.gex.symbols.values()))
        while True:
            for cur in currencies:
                try:
                    quotes, spot = await self._deribit.fetch(cur)
                    result = compute_gex(cur, quotes, spot, datetime.now(UTC), self.s.gex)
                except Exception as exc:  # noqa: BLE001 - GEX is optional context
                    log.warning("GEX refresh for %s failed: %s", cur, exc)
                    continue
                self.gex[cur] = result
                for line in result.describe(result.spot):
                    log.info("GEX %s: %s", cur, line)
            await asyncio.sleep(self.s.gex.refresh_minutes * 60)

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(self.adapter.run(self._on_trade, self._on_book))
            tg.create_task(self._consume_trades())
            tg.create_task(self._consume_bars())
            tg.create_task(self._clock())
            tg.create_task(self._book_snapshots())
            if self.s.gex.enabled:
                tg.create_task(self._gex_poller())


async def _main(config_path: str, use_db: bool) -> None:
    settings = load_settings(config_path)
    configure_logging(settings.app.log_level, settings.app.log_json)
    log.info(
        "mode=%s session=%s %s",
        settings.app.mode.value,
        settings.session.timezone,
        settings.session.start_time,
    )
    writer = None
    if use_db:
        import asyncpg  # imported lazily so --no-db works without a database

        from orderflow.storage.writer import apply_schema, upsert_instruments

        conn = await asyncpg.connect(settings.storage.dsn())
        await apply_schema(conn)
        probe = BinanceUSDMAdapter(
            settings.data.binance_usdm,
            settings.data.reconnect,
            settings.data.http_timeout_s,
            settings.data.max_buffered_depth_events,
            settings.symbols_for(Venue.BINANCE_USDM),
        )
        instruments = await probe.load_instruments(settings.symbols_for(Venue.BINANCE_USDM))
        await upsert_instruments(conn, instruments)
        writer = BatchWriter(conn, settings.storage.batch_size)
    await Pipeline(settings, writer).run()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/settings.yaml")
    parser.add_argument("--no-db", action="store_true", help="log bars only; do not persist")
    args = parser.parse_args()
    asyncio.run(_main(args.config, use_db=not args.no_db))


if __name__ == "__main__":
    main()
