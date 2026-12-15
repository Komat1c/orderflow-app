"""Bybit v5 linear perpetual adapter.

Topics: ``publicTrade.<SYM>`` and ``orderbook.<depth>.<SYM>``.
  publicTrade data item: T=time ms, s=symbol, S=taker side ("Buy"/"Sell"), v=size,
                         p=price, i=trade id.
  orderbook: type="snapshot"|"delta", data.b/data.a=[[price, size]], data.u=update id.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import websockets

from orderflow.adapters.base import Backoff, BookHandler, MarketDataAdapter, TradeHandler
from orderflow.core.config import BybitSettings, ReconnectSettings
from orderflow.core.models import BookLevel, BookUpdate, Instrument, Side, Trade, Venue, ms_to_utc
from orderflow.core.orderbook import BybitBookSync, L2Book, SyncState

log = logging.getLogger(__name__)
VENUE = Venue.BYBIT_LINEAR
_TAKER_SIDE = {"Buy": Side.BUY, "Sell": Side.SELL}


def instrument_key(symbol: str) -> str:
    return f"{VENUE.value}:{symbol.upper()}"


def parse_public_trades(msg: dict[str, Any], recv_ts: datetime | None = None) -> list[Trade]:
    return [
        Trade(
            instrument_key=instrument_key(item["s"]),
            ts=ms_to_utc(int(item["T"])),
            price=Decimal(item["p"]),
            size=Decimal(item["v"]),
            aggressor=_TAKER_SIDE[item["S"]],
            trade_id=str(item["i"]),
            recv_ts=recv_ts,
        )
        for item in msg["data"]
    ]


def parse_orderbook(msg: dict[str, Any]) -> BookUpdate:
    data = msg["data"]
    return BookUpdate(
        instrument_key=instrument_key(data["s"]),
        ts=ms_to_utc(int(msg["ts"])),
        bids=tuple(BookLevel(Decimal(p), Decimal(s)) for p, s in data["b"]),
        asks=tuple(BookLevel(Decimal(p), Decimal(s)) for p, s in data["a"]),
        is_snapshot=msg["type"] == "snapshot",
        final_update_id=int(data["u"]),
    )


class BybitLinearAdapter(MarketDataAdapter):
    def __init__(self, settings: BybitSettings, reconnect: ReconnectSettings, symbols: list[str]):
        self._s = settings
        self._backoff = Backoff(reconnect)
        self._symbols = [s.upper() for s in symbols]
        self.books = {s: L2Book(instrument_key(s)) for s in self._symbols}
        self._syncs = {s: BybitBookSync(b) for s, b in self.books.items()}

    async def load_instruments(self, symbols: list[str]) -> list[Instrument]:
        # Phase 1 runs Binance first; Bybit instrument metadata is wired in when Bybit
        # symbols are added to the universe.
        raise NotImplementedError("Bybit instrument loading is scheduled for a later phase")

    def _topics(self) -> list[str]:
        out = []
        for sym in self._symbols:
            out += [f"publicTrade.{sym}", f"orderbook.{self._s.orderbook_depth}.{sym}"]
        return out

    async def run(self, on_trade: TradeHandler, on_book: BookHandler) -> None:
        while True:
            try:
                await self._session(on_trade, on_book)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                for sync in self._syncs.values():
                    sync.book.clear()
                    sync.state = SyncState.WAITING_FOR_SNAPSHOT
                await self._backoff.wait(f"{type(exc).__name__}: {exc}")

    async def _ping(self, ws: Any) -> None:
        while True:
            await asyncio.sleep(self._s.ping_interval_s)
            await ws.send(json.dumps({"op": "ping"}))

    async def _session(self, on_trade: TradeHandler, on_book: BookHandler) -> None:
        async with websockets.connect(self._s.ws_url, max_queue=None) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": self._topics()}))
            self._backoff.reset()
            pinger = asyncio.create_task(self._ping(ws))
            try:
                async for raw in ws:
                    recv_ts = datetime.now(UTC)
                    msg = json.loads(raw)
                    topic = msg.get("topic", "")
                    if topic.startswith("publicTrade."):
                        for trade in parse_public_trades(msg, recv_ts):
                            await on_trade(trade)
                    elif topic.startswith("orderbook."):
                        update = parse_orderbook(msg)
                        sym = msg["data"]["s"]
                        if self._syncs[sym].on_message(update) is SyncState.LIVE:
                            await on_book(update)
                    elif msg.get("op") == "subscribe" and not msg.get("success", True):
                        raise RuntimeError(f"bybit subscribe failed: {msg}")
            finally:
                pinger.cancel()
