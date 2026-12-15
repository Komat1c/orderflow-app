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
                    rows = await fetch_klines(client, sym, start, end)
                    for t in klines_to_trades(rows, self.instruments[sym]):
                        await on_trade(t, False)
            for t in buffer:  # live trades after the last full kline minute
                if t.ts >= end:
                    await on_trade(t, True)
            buffer.clear()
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
        self.symbols = [s for s in settings.symbols_for(Venue.BINANCE_USDM) if s in offline]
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
