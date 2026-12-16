"""Market data feeds for the runtime: Binance (live) and synthetic (offline demo)."""

from __future__ import annotations

import asyncio
import logging
import random
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import httpx

from orderflow.adapters.binance import BinanceUSDMAdapter
from orderflow.core.config import Settings
from orderflow.core.models import BookUpdate, Instrument, Trade, Venue
from orderflow.core.orderbook import L2Book
from orderflow.core.sessions import SessionCalendar
from orderflow.runtime.warmup import fetch_klines, klines_to_trades
from orderflow.sim.synthetic import SyntheticConfig, generate, waypoints

log = logging.getLogger(__name__)
TradeFn = Callable[[Trade, bool], Awaitable[None]]  # (trade, is_live_order_flow)
BookFn = Callable[[BookUpdate], Awaitable[None]]


class Feed(ABC):
    has_l2: bool = False
    books: dict[str, L2Book]

    @abstractmethod
    async def load_instruments(self) -> dict[str, Instrument]: ...

    @abstractmethod
    async def run(self, on_trade: TradeFn, on_book: BookFn, warmed_up: Callable[[], None]) -> None:
        """Replay warm-up history (is_live=False), call ``warmed_up``, then stream forever."""

    def clock(self) -> datetime:
        return datetime.now(UTC)

    @property
    def dynamic(self) -> bool:
        """True if symbols can be added and removed while running (whole-market scan)."""
        return False

    async def add_symbols(self, symbols: list[str]) -> None:
        raise NotImplementedError(f"{type(self).__name__} has a fixed symbol list")

    async def remove_symbols(self, symbols: list[str]) -> None:
        raise NotImplementedError(f"{type(self).__name__} has a fixed symbol list")


class BybitFeed(Feed):
    """Bybit linear perpetuals. Symbols can join and leave while connected: each new one
    is warmed up from 1m candles while its live trades are buffered, then switched live."""

    has_l2 = True

    def __init__(self, settings: Settings, offline: dict[str, Instrument]) -> None:
        from orderflow.adapters.bybit import BybitLinearAdapter

        self.s = settings
        self.pinned = settings.symbols_for(Venue.BYBIT_LINEAR)
        self.adapter = BybitLinearAdapter(settings.data.bybit_linear, settings.data.reconnect, [])
        self.books = self.adapter.books
        self._offline = offline
        self.all_instruments: dict[str, Instrument] = {}
        self.screenable_instruments: dict[str, Instrument] = {}
        self._on_trade: TradeFn | None = None
        self._buffers: dict[str, list[Trade]] = {}
        self.extra_symbols: set[str] = set()

    @property
    def dynamic(self) -> bool:
        return True

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.s.data.bybit_linear.rest_base_url, timeout=self.s.data.http_timeout_s
        )

    async def load_instruments(self) -> dict[str, Instrument]:
        from orderflow.adapters.bybit import fetch_instruments_split

        try:
            async with self.client() as c:
                sc = self.s.screener
                ok, every = await fetch_instruments_split(
                    c, sc.quote_coin, crypto_only=sc.crypto_only,
                    max_taker_fee_rate=sc.max_taker_fee_rate,
                )  # fmt: skip
            self.all_instruments = {i.symbol: i for i in every}  # open trades on any of them
            self.screenable_instruments = {i.symbol: i for i in ok}  # new trades: crypto only
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Bybit instruments failed (%s); using offline metadata", exc)
            self.all_instruments = dict(self._offline)
            self.screenable_instruments = dict(self._offline)
        return {s: self.all_instruments[s] for s in self.pinned if s in self.all_instruments}

    async def _trade_in(self, t: Trade) -> None:
        sym = t.instrument_key.split(":", 1)[1]
        buf = self._buffers.get(sym)
        if buf is not None:
            buf.append(t)
        elif self._on_trade is not None and sym in self.adapter.symbols:
            await self._on_trade(t, True)

    async def add_symbols(self, symbols: list[str]) -> None:
        from orderflow.adapters.bybit import fetch_klines, kline_row_to_binance_layout

        assert self._on_trade is not None
        for sym in symbols:
            inst = self.all_instruments[sym]
            self._buffers[sym] = []
            try:
                await self.adapter.add_symbols([sym])
                end = datetime.now(UTC).replace(second=0, microsecond=0)
                start = end - timedelta(days=self.s.runtime.warmup_days)
                async with self.client() as c:
                    rows = await _fetch_bybit_cached(self, c, sym, start, end, fetch_klines)
                for t in klines_to_trades([kline_row_to_binance_layout(r) for r in rows], inst):
                    await self._on_trade(t, False)
                # Keep buffering while draining so newly arriving trades stay strictly ordered.
                while True:
                    buf = self._buffers[sym]
                    if not buf:
                        del self._buffers[sym]
                        break
                    self._buffers[sym] = []
                    for t in buf:
                        if t.ts >= end:
                            await self._on_trade(t, True)
            except Exception:
                self._buffers.pop(sym, None)
                await self.adapter.remove_symbols([sym])
                raise
            log.info("%s: live (%d warm-up candles)", sym, len(rows))

    async def remove_symbols(self, symbols: list[str]) -> None:
        await self.adapter.remove_symbols(symbols)

    async def run(self, on_trade: TradeFn, on_book: BookFn, warmed_up: Callable[[], None]) -> None:
        self._on_trade = on_trade
        stream = asyncio.create_task(self.adapter.run(self._trade_in, on_book))
        try:
            initial = list(dict.fromkeys([*self.pinned, *sorted(self.extra_symbols)]))
            await self.add_symbols([s for s in initial if s in self.all_instruments])
            warmed_up()
            await stream
        finally:
            stream.cancel()


class BinanceFeed(Feed):
    has_l2 = True

    def __init__(self, settings: Settings, offline: dict[str, Instrument]) -> None:
        self.s = settings
        self.symbols = settings.symbols_for(Venue.BINANCE_USDM)
        d = settings.data
        self.adapter = BinanceUSDMAdapter(
            d.binance_usdm, d.reconnect, d.http_timeout_s, d.max_buffered_depth_events, self.symbols
        )
        self.books = self.adapter.books
        self._offline = offline
        self.instruments: dict[str, Instrument] = {}

    async def load_instruments(self) -> dict[str, Instrument]:
        try:
            loaded = await self.adapter.load_instruments(self.symbols)
            self.instruments = {i.symbol: i for i in loaded}
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("exchangeInfo failed (%s); using offline instrument metadata", exc)
            self.instruments = {s: self._offline[s] for s in self.symbols if s in self._offline}
        return self.instruments

    async def run(self, on_trade: TradeFn, on_book: BookFn, warmed_up: Callable[[], None]) -> None:
        buffer: list[Trade] = []
        live = asyncio.Event()

        async def trade_in(t: Trade) -> None:
            if live.is_set():
                await on_trade(t, True)
            else:
                buffer.append(t)  # arrives while history downloads

        stream = asyncio.create_task(self.adapter.run(trade_in, on_book))
        try:
            end = datetime.now(UTC).replace(second=0, microsecond=0)
            start = end - timedelta(days=self.s.runtime.warmup_days)
            async with httpx.AsyncClient(
                base_url=self.s.data.binance_usdm.rest_base_url, timeout=self.s.data.http_timeout_s
            ) as client:
                for sym in self.symbols:
                    rows = await _fetch_binance_cached(self, client, sym, start, end, fetch_klines)
                    for t in klines_to_trades(rows, self.instruments[sym]):
                        await on_trade(t, False)
            while buffer:  # drain atomically so trades arriving during awaits are never lost
                batch = list(buffer)
                buffer.clear()
                for t in batch:
                    if t.ts >= end:
                        await on_trade(t, True)
            live.set()
            warmed_up()
            await stream
        finally:
            stream.cancel()


class SyntheticFeed(Feed):
    """Offline demo: several weeks of generated history, then a sped-up 'live' stream.

    Each day is a range with random rotations; some days sweep the prior lows and
    recover (failed auction), others break down. Not market data.
    """

    BASES: ClassVar[dict[str, float]] = {"BTCUSDT": 100_000.0, "ETHUSDT": 3_500.0, "SOLUSDT": 200.0}

    def __init__(self, settings: Settings, offline: dict[str, Instrument]) -> None:
        self.s = settings
        self.symbols = [s for s in settings.symbols_for(settings.runtime.venue) if s in offline]
        self.instruments = {s: offline[s] for s in self.symbols}
        self.books = {}
        self.cal = SessionCalendar.from_settings(settings.session)
        today = datetime.now(UTC).date()
        self.start_day = today - timedelta(days=settings.runtime.synthetic_history_days)
        self._now = self.cal.session(self.start_day).start

    async def load_instruments(self) -> dict[str, Instrument]:
        return self.instruments

    def clock(self) -> datetime:
        return self._now

    def _path(self, symbol: str, days: int, seed: int) -> list[tuple[datetime, float]]:
        rng = random.Random(seed)
        base = self.BASES.get(symbol, 100.0)
        width = base * 0.01
        pts: list[tuple[datetime, float]] = []
        for n in range(days):
            st = self.cal.session(self.start_day + timedelta(days=n)).start
            kind = rng.random()
            low = base - width
            pts += [(st, base), (st + timedelta(hours=5), base + width * rng.uniform(0.6, 1.0))]
            if kind < 0.25:  # failed auction: quick sweep below the range, then recover
                pts += [
                    (st + timedelta(hours=10), low * 1.001),
                    (st + timedelta(hours=10, minutes=25), low - width * 0.15),
                    (st + timedelta(hours=10, minutes=50), low + width * 0.4),
                ]
            elif kind < 0.35:  # breakdown day, then recovery the next day
                pts += [(st + timedelta(hours=12), low - width * 0.8)]
            else:
                pts += [(st + timedelta(hours=12), low + width * rng.uniform(0, 0.3))]
            pts += [(st + timedelta(hours=20), base + width * rng.uniform(-0.2, 0.2))]
        return pts

    async def run(self, on_trade: TradeFn, on_book: BookFn, warmed_up: Callable[[], None]) -> None:
        days = self.s.runtime.synthetic_history_days + 30
        streams = []
        for i, sym in enumerate(self.symbols):
            inst = self.instruments[sym]
            noise = self.BASES.get(sym, 100.0) * 0.00006
            cfg = SyntheticConfig(
                step=timedelta(seconds=15),
                noise=noise,
                seed=7 + i,
                base_size=0.05 * 100_000 / self.BASES.get(sym, 100.0),
            )
            start = self.cal.session(self.start_day).start
            streams.append(
                generate(
                    inst,
                    start,
                    start + timedelta(days=days),
                    waypoints(self._path(sym, days, seed=11 + i)),
                    cfg,
                )
            )
        live_from = datetime.now(UTC).replace(second=0, microsecond=0)
        pending = [next(s, None) for s in streams]
        warmed = False
        step = 15.0 / self.s.runtime.synthetic_speed
        while any(p is not None for p in pending):
            ready = [(p.ts, k) for k, p in enumerate(pending) if p is not None]
            i = min(ready)[1]  # the stream whose next trade is earliest
            t = pending[i]
            assert t is not None
            pending[i] = next(streams[i], None)
            self._now = t.ts
            if not warmed and t.ts >= live_from:
                warmed = True
                warmed_up()
            await on_trade(t, True)  # synthetic flow is treated as real order flow
            if warmed:
                await asyncio.sleep(step / max(len(self.symbols), 1))
            elif i == 0 and t.ts.minute == 0 and t.ts.second == 0:
                await asyncio.sleep(0)  # let the API answer during the fast warm-up

async def _fetch_bybit_cached(feed, client, sym, start, end, fetcher):
    cache_p = getattr(feed, 'candle_cache_path', None)
    if cache_p is not None:
        from orderflow.storage.candle_cache import sync_bybit_klines
        return await sync_bybit_klines(cache_p, client, sym, start, end, fetcher=fetcher)
    return await fetcher(client, sym, '1', start, end)


async def _fetch_binance_cached(feed, client, sym, start, end, fetcher):
    cache_p = getattr(feed, 'candle_cache_path', None)
    if cache_p is not None:
        from orderflow.storage.candle_cache import sync_binance_klines
        return await sync_binance_klines(cache_p, client, sym, start, end, fetcher=fetcher)
    return await fetcher(client, sym, start, end)
