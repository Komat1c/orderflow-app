"""Incremental SQLite 1m candle cache for instant startup and offline backtesting.

Stores 1-minute OHLCV candles in a WAL-mode SQLite database keyed by
``(venue, symbol, open_time_ms)``. On restart, the runtime loads cached candles
from disk and downloads only missing head/tail gaps from the exchange.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("orderflow.candle_cache")

ONE_MIN_MS = 60_000
UTC = timezone.utc

_SCHEMA = """
CREATE TABLE IF NOT EXISTS klines (
    venue         TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    open_time_ms  INTEGER NOT NULL,
    open          TEXT NOT NULL,
    high          TEXT NOT NULL,
    low           TEXT NOT NULL,
    close         TEXT NOT NULL,
    volume        TEXT NOT NULL,
    close_time_ms INTEGER NOT NULL,
    taker_buy_vol TEXT NOT NULL,
    PRIMARY KEY (venue, symbol, open_time_ms)
);
CREATE INDEX IF NOT EXISTS idx_klines_lookup
    ON klines (venue, symbol, open_time_ms);
"""


def _ms(dt: datetime) -> int:
    return int(dt.astimezone(UTC).timestamp() * 1000)


def _from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


def bybit_row_to_record(r: Sequence[Any]) -> tuple[int, str, str, str, str, str, int, str]:
    """Normalize a Bybit v5 kline row [start, o, h, l, c, v, turnover] into DB fields."""
    open_ms = int(r[0])
    vol = str(r[5])
    try:
        half = f"{float(vol) / 2.0:.8f}".rstrip("0").rstrip(".") or "0"
    except ValueError:
        half = "0"
    return (
        open_ms,
        str(r[1]),
        str(r[2]),
        str(r[3]),
        str(r[4]),
        vol,
        open_ms + ONE_MIN_MS - 1,
        half,
    )


def binance_row_to_record(r: Sequence[Any]) -> tuple[int, str, str, str, str, str, int, str]:
    """Normalize a Binance kline row into DB fields."""
    open_ms = int(r[0])
    close_ms = int(r[6]) if len(r) > 6 else open_ms + ONE_MIN_MS - 1
    taker_buy = str(r[9]) if len(r) > 9 else "0"
    return (
        open_ms,
        str(r[1]),
        str(r[2]),
        str(r[3]),
        str(r[4]),
        str(r[5]),
        close_ms,
        taker_buy,
    )


def record_to_binance_row(rec: Sequence[Any]) -> list[Any]:
    """Convert DB tuple (open_ms, o, h, l, c, v, close_ms, taker_buy) to Binance kline layout."""
    open_ms, o, h, l, c, v, close_ms, taker_buy = rec
    return [open_ms, o, h, l, c, v, close_ms, "0", 0, taker_buy, "0", "0"]


def record_to_bybit_row(rec: Sequence[Any]) -> list[Any]:
    """Convert DB tuple to Bybit v5 kline layout [startTime, open, high, low, close, vol, turnover]."""
    open_ms, o, h, l, c, v, _, _ = rec
    return [str(open_ms), o, h, l, c, v, "0"]


class CandleCache:
    """Thread-safe WAL SQLite store for 1-minute historical candles."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> CandleCache:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def bounds(self, venue: str, symbol: str) -> tuple[int | None, int | None, int]:
        row = self._db.execute(
            "SELECT MIN(open_time_ms), MAX(open_time_ms), COUNT(*) "
            "FROM klines WHERE venue = ? AND symbol = ?",
            (venue, symbol),
        ).fetchone()
        if row is None or row[2] == 0:
            return None, None, 0
        return int(row[0]), int(row[1]), int(row[2])

    def put_records(
        self,
        venue: str,
        symbol: str,
        records: Sequence[tuple[int, str, str, str, str, str, int, str]],
    ) -> int:
        if not records:
            return 0
        self._db.executemany(
            "INSERT INTO klines "
            "(venue, symbol, open_time_ms, open, high, low, close, volume, close_time_ms, taker_buy_vol) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(venue, symbol, open_time_ms) DO UPDATE SET "
            "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, "
            "volume=excluded.volume, close_time_ms=excluded.close_time_ms, taker_buy_vol=excluded.taker_buy_vol",
            [(venue, symbol, *r) for r in records],
        )
        self._db.commit()
        return len(records)

    def get_records(
        self, venue: str, symbol: str, start_ms: int, end_ms: int
    ) -> list[tuple[int, str, str, str, str, str, int, str]]:
        rows = self._db.execute(
            "SELECT open_time_ms, open, high, low, close, volume, close_time_ms, taker_buy_vol "
            "FROM klines WHERE venue = ? AND symbol = ? AND open_time_ms >= ? AND open_time_ms < ? "
            "ORDER BY open_time_ms ASC",
            (venue, symbol, start_ms, end_ms),
        ).fetchall()
        return [
            (int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5]), int(r[6]), str(r[7]))
            for r in rows
        ]

    def get_binance_rows(
        self, venue: str, symbol: str, start: datetime, end: datetime
    ) -> list[list[Any]]:
        return [record_to_binance_row(r) for r in self.get_records(venue, symbol, _ms(start), _ms(end))]

    def get_bybit_rows(
        self, venue: str, symbol: str, start: datetime, end: datetime
    ) -> list[list[Any]]:
        return [record_to_bybit_row(r) for r in self.get_records(venue, symbol, _ms(start), _ms(end))]

    def summary(self) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT venue, symbol, MIN(open_time_ms), MAX(open_time_ms), COUNT(*) "
            "FROM klines GROUP BY venue, symbol ORDER BY venue, symbol"
        ).fetchall()
        out: list[dict[str, Any]] = []
        for venue, sym, mn, mx, cnt in rows:
            span_days = round((mx - mn) / 86_400_000.0, 2) if mn is not None and mx is not None else 0.0
            out.append(
                {
                    "venue": venue,
                    "symbol": sym,
                    "candles": int(cnt),
                    "earliest": _from_ms(int(mn)).isoformat() if mn is not None else None,
                    "latest": _from_ms(int(mx)).isoformat() if mx is not None else None,
                    "days": span_days,
                }
            )
        return out


def compute_missing_ranges(
    start_ms: int,
    end_ms: int,
    cached_min: int | None,
    cached_max: int | None,
) -> list[tuple[int, int]]:
    """Return missing [head, tail] intervals that need to be fetched from the exchange."""
    if end_ms <= start_ms:
        return []
    if cached_min is None or cached_max is None:
        return [(start_ms, end_ms)]
    ranges: list[tuple[int, int]] = []
    if start_ms + ONE_MIN_MS < cached_min:
        ranges.append((start_ms, min(end_ms, cached_min)))
    tail_start = cached_max + ONE_MIN_MS
    if tail_start + ONE_MIN_MS < end_ms:
        ranges.append((max(start_ms, tail_start), end_ms))
    return ranges


async def sync_bybit_klines(
    cache_path: str | Path,
    client: Any,
    symbol: str,
    start: datetime,
    end: datetime,
    fetcher: Callable[..., Awaitable[list[list[Any]]]],
    venue: str = "bybit_linear",
) -> list[list[Any]]:
    """Incrementally sync Bybit 1m klines into SQLite and return Bybit-layout rows for [start, end)."""
    start_ms = _ms(start)
    end_ms = _ms(end)
    with CandleCache(cache_path) as cache:
        cmin, cmax, count = cache.bounds(venue, symbol)
        missing = compute_missing_ranges(start_ms, end_ms, cmin, cmax)
        fetched_total = 0
        for r_start, r_end in missing:
            raw = await fetcher(client, symbol, "1", _from_ms(r_start), _from_ms(r_end))
            recs = [bybit_row_to_record(r) for r in raw if len(r) >= 6]
            fetched_total += cache.put_records(venue, symbol, recs)
        rows = cache.get_bybit_rows(venue, symbol, start, end)
        log.info(
            "candle_cache %s (%s): %d cached -> fetched %d new -> serving %d 1m candles",
            symbol,
            venue,
            count,
            fetched_total,
            len(rows),
        )
        return rows


async def sync_binance_klines(
    cache_path: str | Path,
    client: Any,
    symbol: str,
    start: datetime,
    end: datetime,
    fetcher: Callable[..., Awaitable[list[list[Any]]]],
    venue: str = "binance_usdm",
) -> list[list[Any]]:
    """Incrementally sync Binance 1m klines into SQLite and return Binance-layout rows for [start, end)."""
    start_ms = _ms(start)
    end_ms = _ms(end)
    with CandleCache(cache_path) as cache:
        cmin, cmax, count = cache.bounds(venue, symbol)
        missing = compute_missing_ranges(start_ms, end_ms, cmin, cmax)
        fetched_total = 0
        for r_start, r_end in missing:
            raw = await fetcher(client, symbol, _from_ms(r_start), _from_ms(r_end))
            recs = [binance_row_to_record(r) for r in raw if len(r) >= 6]
            fetched_total += cache.put_records(venue, symbol, recs)
        rows = cache.get_binance_rows(venue, symbol, start, end)
        log.info(
            "candle_cache %s (%s): %d cached -> fetched %d new -> serving %d 1m candles",
            symbol,
            venue,
            count,
            fetched_total,
            len(rows),
        )
        return rows
