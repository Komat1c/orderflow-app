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

import httpx
import websockets

from orderflow.adapters.base import Backoff, BookHandler, MarketDataAdapter, TradeHandler
from orderflow.core.config import BybitSettings, ReconnectSettings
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


INSTRUMENTS_PATH = "/v5/market/instruments-info"
TICKERS_PATH = "/v5/market/tickers"
KLINE_PATH = "/v5/market/kline"
KLINE_LIMIT = 1000
_KLINE_STEP_MS = {
    "1": 60_000,
    "3": 180_000,
    "5": 300_000,
    "15": 900_000,
    "30": 1_800_000,
    "60": 3_600_000,
    "120": 7_200_000,
    "240": 14_400_000,
    "360": 21_600_000,
    "720": 43_200_000,
    "D": 86_400_000,
}


def parse_instrument(info: dict[str, Any]) -> Instrument:
    lot = info["lotSizeFilter"]
    return Instrument(
        symbol=info["symbol"],
        venue=VENUE,
        asset_class=AssetClass.CRYPTO_PERP,
        tick_size=Decimal(info["priceFilter"]["tickSize"]).normalize(),
        lot_size=Decimal(lot["qtyStep"]).normalize(),
        min_notional=Decimal(str(lot.get("minNotionalValue") or "0")),
    )


def _result(resp: httpx.Response) -> Any:
    resp.raise_for_status()
    body = resp.json()
    if body.get("retCode", 0) != 0:
        raise ValueError(f"bybit error {body.get('retCode')}: {body.get('retMsg')}")
    return body["result"]


def is_crypto_contract(info: dict[str, Any]) -> bool:
    """Bybit marks TradFi perpetuals (stock, etf, commodity, forex, ...) with a symbolType;
    crypto contracts have an empty one."""
    return not str(info.get("symbolType") or "").strip()


def fee_above(info: dict[str, Any], max_taker_fee_rate: float | None) -> bool:
    if max_taker_fee_rate is None:
        return False
    try:
        fee = float(info.get("takerFeeRate") or 0)
    except (TypeError, ValueError):
        return False
    return fee > max_taker_fee_rate


async def fetch_instruments_split(
    client: httpx.AsyncClient,
    quote_coin: str = "USDT",
    *,
    crypto_only: bool = True,
    max_taker_fee_rate: float | None = None,
) -> tuple[list[Instrument], list[Instrument]]:
    """(contracts the screener may trade, every trading contract), both linear perpetuals
    settled in ``quote_coin`` (paged, 1000 per page). ``crypto_only`` keeps TradFi perpetuals
    (stocks, ETFs, commodities, FX) out of the first list; ``max_taker_fee_rate`` keeps
    expensive contracts out of it. Every contract stays in the second list so positions that
    are already open on any of them can still be managed."""
    ok: list[Instrument] = []
    every: list[Instrument] = []
    skipped: list[str] = []
    cursor = ""
    while True:
        params: dict[str, Any] = {"category": "linear", "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        res = _result(await client.get(INSTRUMENTS_PATH, params=params))
        for info in res.get("list", []):
            if (
                info.get("status") == "Trading"
                and info.get("contractType") == "LinearPerpetual"
                and info.get("quoteCoin") == quote_coin
            ):
                inst = parse_instrument(info)
                every.append(inst)
                if (crypto_only and not is_crypto_contract(info)) or fee_above(
                    info, max_taker_fee_rate
                ):
                    skipped.append(inst.symbol)
                else:
                    ok.append(inst)
        cursor = res.get("nextPageCursor") or ""
        if not cursor:
            if skipped:
                log.info("screener skips %d non-crypto or high-fee contracts (e.g. %s)",
                         len(skipped), ", ".join(skipped[:8]))  # fmt: skip
            return ok, every


async def fetch_all_instruments(
    client: httpx.AsyncClient, quote_coin: str = "USDT"
) -> list[Instrument]:
    """Every *trading* linear perpetual settled in ``quote_coin`` (paged, 1000 per page)."""
    return (await fetch_instruments_split(client, quote_coin, crypto_only=False))[1]


async def fetch_tickers(client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    res = _result(await client.get(TICKERS_PATH, params={"category": "linear"}))
    return {t["symbol"]: t for t in res.get("list", [])}


async def fetch_klines(
    client: httpx.AsyncClient, symbol: str, interval: str, start: datetime, end: datetime
) -> list[list[Any]]:
    """Klines in [start, end), oldest first. Bybit returns newest first, so page backwards.
    Rows: [startTime ms, open, high, low, close, volume, turnover]."""
    rows: dict[int, list[Any]] = {}
    start_ms, cursor = int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1
    while cursor >= start_ms:
        res = _result(await client.get(KLINE_PATH, params={
            "category": "linear", "symbol": symbol, "interval": interval,
            "start": start_ms, "end": cursor, "limit": KLINE_LIMIT,
        }))  # fmt: skip
        batch = res.get("list", [])
        if not batch:
            break
        for r in batch:
            rows[int(r[0])] = r
        oldest = min(int(r[0]) for r in batch)
        if oldest <= start_ms or len(batch) < KLINE_LIMIT:
            break
        cursor = oldest - 1
    step = _KLINE_STEP_MS.get(interval, 60_000)
    end_ms = int(end.timestamp() * 1000)
    return [rows[k] for k in sorted(rows) if start_ms <= k and k + step <= end_ms]


def kline_row_to_binance_layout(r: list[Any]) -> list[Any]:
    """Bybit klines carry no taker-buy volume: split volume evenly (delta 0). Warm-up
    candles never feed the footprint, so order flow is unaffected."""
    vol = Decimal(str(r[5]))
    return [
        int(r[0]),
        r[1],
        r[2],
        r[3],
        r[4],
        str(vol),
        int(r[0]) + 59_999,
        r[6],
        0,
        str(vol / 2),
        "0",
        "0",
    ]


class BybitLinearAdapter(MarketDataAdapter):
    """Public trades + order book for a symbol set that can change while connected."""

    def __init__(self, settings: BybitSettings, reconnect: ReconnectSettings, symbols: list[str]):
        self._s = settings
        self._backoff = Backoff(reconnect)
        self._symbols: set[str] = set()
        self.books: dict[str, L2Book] = {}
        self._syncs: dict[str, BybitBookSync] = {}
        self._ws: Any = None
        for sym in symbols:
            self._track(sym.upper())

    def _track(self, sym: str) -> None:
        self._symbols.add(sym)
        if sym not in self.books:
            self.books[sym] = L2Book(instrument_key(sym))
            self._syncs[sym] = BybitBookSync(self.books[sym])

    @property
    def symbols(self) -> set[str]:
        return set(self._symbols)

    async def load_instruments(self, symbols: list[str]) -> list[Instrument]:
        async with httpx.AsyncClient(base_url=self._s.rest_base_url, timeout=10.0) as c:
            all_inst = {i.symbol: i for i in await fetch_all_instruments(c)}
        wanted = [s.upper() for s in symbols]
        missing = [s for s in wanted if s not in all_inst]
        if missing:
            raise ValueError(f"symbols not trading on {VENUE.value}: {missing}")
        return [all_inst[s] for s in wanted]

    def _topics(self, symbols: list[str]) -> list[str]:
        out = []
        for sym in sorted(symbols):
            out += [f"publicTrade.{sym}", f"orderbook.{self._s.orderbook_depth}.{sym}"]
        return out

    async def _send(self, op: str, topics: list[str]) -> None:
        ws = self._ws
        if ws is None:
            return
        n = self._s.max_topics_per_request
        for i in range(0, len(topics), n):
            try:
                await ws.send(json.dumps({"op": op, "args": topics[i : i + n]}))
            except Exception as exc:  # noqa: BLE001 - reconnect will resubscribe full _symbols
                log.warning("bybit %s failed (%s); reconnect will resync", op, exc)
                return

    async def add_symbols(self, symbols: list[str]) -> None:
        new = [s.upper() for s in symbols if s.upper() not in self._symbols]
        for s in new:
            self._track(s)
        if new and self._ws is not None:
            await self._send("subscribe", self._topics(new))

    async def remove_symbols(self, symbols: list[str]) -> None:
        gone = [s.upper() for s in symbols if s.upper() in self._symbols]
        for s in gone:
            self._symbols.discard(s)
            self.books.pop(s, None)
            self._syncs.pop(s, None)
        if gone and self._ws is not None:
            await self._send("unsubscribe", self._topics(gone))

    async def run(self, on_trade: TradeHandler, on_book: BookHandler) -> None:
        while True:
            try:
                await self._session(on_trade, on_book)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._ws = None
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
            self._ws = ws
            if self._symbols:
                await self._send("subscribe", self._topics(list(self._symbols)))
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
                        sym = msg["data"]["s"]
                        sync = self._syncs.get(sym)
                        if sync is None:
                            continue  # late message for an unsubscribed symbol
                        update = parse_orderbook(msg)
                        if sync.on_message(update) is SyncState.LIVE:
                            await on_book(update)
                    elif msg.get("op") == "subscribe" and not msg.get("success", True):
                        log.warning("bybit subscribe failed: %s", msg)
            finally:
                self._ws = None
                pinger.cancel()
