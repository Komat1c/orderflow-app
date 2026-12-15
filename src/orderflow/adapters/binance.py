"""Binance USD-M perpetual futures adapter.

Streams ``aggTrade`` (aggressor-classified trades) and ``depth@<speed>ms`` (diff book).
Field meanings (Binance docs):
  aggTrade: p=price, q=qty, T=trade time ms, a=agg trade id, m=buyer is maker.
            m=True means the seller was the taker, so the aggressor side is SELL.
  depthUpdate: U=first id, u=final id, pu=previous final id, b/a=[[price, qty], ...].
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import websockets

from orderflow.adapters.base import Backoff, BookHandler, MarketDataAdapter, TradeHandler
from orderflow.core.config import BinanceSettings, ReconnectSettings
from orderflow.core.models import (
    AssetClass,
    BookLevel,
    BookUpdate,
    Instrument,
    Side,
    Trade,
    Venue,
    ms_to_utc,
)
from orderflow.core.orderbook import BinanceBookSync, L2Book, SyncState

log = logging.getLogger(__name__)
VENUE = Venue.BINANCE_USDM


def instrument_key(symbol: str) -> str:
    return f"{VENUE.value}:{symbol.upper()}"


def _levels(raw: list[list[str]]) -> tuple[BookLevel, ...]:
    return tuple(BookLevel(Decimal(p), Decimal(q)) for p, q in raw)


def parse_agg_trade(msg: dict[str, Any], recv_ts: datetime | None = None) -> Trade:
    return Trade(
        instrument_key=instrument_key(msg["s"]),
        ts=ms_to_utc(int(msg["T"])),
        price=Decimal(msg["p"]),
        size=Decimal(msg["q"]),
        aggressor=Side.SELL if msg["m"] else Side.BUY,
        trade_id=str(msg["a"]),
        recv_ts=recv_ts,
    )


def parse_depth_update(msg: dict[str, Any]) -> BookUpdate:
    return BookUpdate(
        instrument_key=instrument_key(msg["s"]),
        ts=ms_to_utc(int(msg["T"])),
        bids=_levels(msg["b"]),
        asks=_levels(msg["a"]),
        is_snapshot=False,
        final_update_id=int(msg["u"]),
        first_update_id=int(msg["U"]),
        prev_final_update_id=int(msg["pu"]),
    )


def parse_depth_snapshot(symbol: str, body: dict[str, Any]) -> BookUpdate:
    return BookUpdate(
        instrument_key=instrument_key(symbol),
        ts=ms_to_utc(int(body["T"])),
        bids=_levels(body["bids"]),
        asks=_levels(body["asks"]),
        is_snapshot=True,
        final_update_id=int(body["lastUpdateId"]),
    )


def parse_exchange_info_symbol(info: dict[str, Any]) -> Instrument:
    filters = {f["filterType"]: f for f in info["filters"]}
    return Instrument(
        symbol=info["symbol"],
        venue=VENUE,
        asset_class=AssetClass.CRYPTO_PERP,
        tick_size=Decimal(filters["PRICE_FILTER"]["tickSize"]).normalize(),
        lot_size=Decimal(filters["LOT_SIZE"]["stepSize"]).normalize(),
        min_notional=Decimal(filters.get("MIN_NOTIONAL", {}).get("notional", "0")),
    )


class BinanceUSDMAdapter(MarketDataAdapter):
    def __init__(
        self,
        settings: BinanceSettings,
        reconnect: ReconnectSettings,
        http_timeout_s: float,
        max_buffered_depth_events: int,
        symbols: list[str],
    ) -> None:
        self._s = settings
        self._backoff = Backoff(reconnect)
        self._timeout = http_timeout_s
        self._symbols = [s.upper() for s in symbols]
        self.books: dict[str, L2Book] = {}
        self._syncs: dict[str, BinanceBookSync] = {}
        for sym in self._symbols:
            book = L2Book(instrument_key(sym))
            self.books[sym] = book
            self._syncs[sym] = BinanceBookSync(book, max_buffered_depth_events)

    def _stream_url(self) -> str:
        streams = []
        for sym in self._symbols:
            low = sym.lower()
            streams += [f"{low}@aggTrade", f"{low}@depth@{self._s.depth_update_speed_ms}ms"]
        return f"{self._s.ws_base_url}?streams={'/'.join(streams)}"

    async def load_instruments(self, symbols: list[str]) -> list[Instrument]:
        wanted = {s.upper() for s in symbols}
        async with httpx.AsyncClient(base_url=self._s.rest_base_url, timeout=self._timeout) as c:
            resp = await c.get(self._s.exchange_info_path)
            resp.raise_for_status()
        out = [
            parse_exchange_info_symbol(i) for i in resp.json()["symbols"] if i["symbol"] in wanted
        ]
        missing = wanted - {i.symbol for i in out}
        if missing:
            raise ValueError(f"symbols not found on {VENUE.value}: {sorted(missing)}")
        return out

    async def _fetch_snapshot(self, client: httpx.AsyncClient, symbol: str) -> BookUpdate:
        resp = await client.get(
            self._s.depth_path, params={"symbol": symbol, "limit": self._s.depth_snapshot_limit}
        )
        resp.raise_for_status()
        return parse_depth_snapshot(symbol, resp.json())

    async def _resync(self, client: httpx.AsyncClient, symbol: str, on_book: BookHandler) -> None:
        sync = self._syncs[symbol]
        snap = await self._fetch_snapshot(client, symbol)
        state = sync.on_snapshot(snap)
        log.info(
            "%s: book snapshot applied (lastUpdateId=%d) -> %s",
            symbol,
            snap.final_update_id,
            state.value,
        )
        if state is SyncState.LIVE:
            await on_book(snap)

    async def run(self, on_trade: TradeHandler, on_book: BookHandler) -> None:
        async with httpx.AsyncClient(
            base_url=self._s.rest_base_url, timeout=self._timeout
        ) as client:
            while True:
                try:
                    await self._session(client, on_trade, on_book)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - any failure triggers reconnect
                    for sync in self._syncs.values():
                        sync.reset()
                    await self._backoff.wait(f"{type(exc).__name__}: {exc}")

    async def _session(
        self, client: httpx.AsyncClient, on_trade: TradeHandler, on_book: BookHandler
    ) -> None:
        url = self._stream_url()
        log.info("connecting %s", url)
        async with websockets.connect(url, max_queue=None) as ws:
            self._backoff.reset()
            # Start buffering diffs before the snapshot, as Binance requires.
            pending = {
                sym: asyncio.create_task(self._resync(client, sym, on_book))
                for sym in self._symbols
            }
            try:
                async for raw in ws:
                    recv_ts = datetime.now(UTC)
                    envelope = json.loads(raw)
                    data = envelope.get("data", envelope)
                    event = data.get("e")
                    if event == "aggTrade":
                        await on_trade(parse_agg_trade(data, recv_ts))
                    elif event == "depthUpdate":
                        await self._handle_diff(client, data, pending, on_book)
                    for sym, task in list(pending.items()):
                        if task.done():
                            task.result()  # re-raise snapshot errors
                            del pending[sym]
            finally:
                for task in pending.values():
                    task.cancel()

    async def _handle_diff(
        self,
        client: httpx.AsyncClient,
        data: dict[str, Any],
        pending: dict[str, asyncio.Task[None]],
        on_book: BookHandler,
    ) -> None:
        update = parse_depth_update(data)
        symbol = data["s"]
        sync = self._syncs[symbol]
        state = sync.on_diff(update)
        if state is SyncState.LIVE:
            await on_book(update)
        elif state is SyncState.NEEDS_RESYNC and symbol not in pending:
            sync.reset()
            sync.on_diff(update)  # buffer this diff for the next snapshot
            pending[symbol] = asyncio.create_task(self._resync(client, symbol, on_book))
