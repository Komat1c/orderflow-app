"""History warm-up from 1-minute klines.

Downloading weeks of raw trades on a phone is impractical (gigabytes, and slow to parse).
Binance klines carry OHLCV **and taker-buy volume**, so each minute can be turned into four
synthetic trades that preserve the minute's open, high, low, close, volume and exact delta:

    up minute   (close >= open):  open (sell), low (sell), high (buy), close (buy)
    down minute (close <  open):  open (buy), high (buy), low (sell), close (sell)

Aggressive buy volume is split over the two buy prints and sell volume over the two sell
prints. Bars, session bars, ATR, RVOL and value areas built from these are accurate to the
minute. Volume-at-price inside each minute is approximated by four points, which is fine at
profile row heights of about 1% of daily ATR. These trades are flagged so they never feed
the footprint (module 4): order flow is built from live trades only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from orderflow.core.models import ZERO, Instrument, Side, Trade, ms_to_utc

log = logging.getLogger(__name__)
KLINES_PATH = "/fapi/v1/klines"
KLINE_LIMIT = 1500
_QUARTER = timedelta(seconds=15)


def kline_to_trades(row: Sequence[Any], instrument: Instrument) -> list[Trade]:
    """One Binance kline row -> up to four synthetic trades (zero-size legs dropped)."""
    t0 = ms_to_utc(int(row[0]))
    o, h, lo, c = (Decimal(str(row[i])) for i in (1, 2, 3, 4))
    vol = Decimal(str(row[5]))
    buy = Decimal(str(row[9]))
    sell = max(vol - buy, ZERO)
    half_buy, half_sell = buy / 2, sell / 2
    if buy == ZERO or sell == ZERO:
        side = Side.BUY if buy > ZERO else Side.SELL
        quarter = vol / 4
        prices = (o, lo, h, c) if c >= o else (o, h, lo, c)
        legs = [(px, quarter, side) for px in prices]
    elif c >= o:
        legs = [
            (o, half_sell, Side.SELL),
            (lo, half_sell, Side.SELL),
            (h, half_buy, Side.BUY),
            (c, half_buy, Side.BUY),
        ]
    else:
        legs = [
            (o, half_buy, Side.BUY),
            (h, half_buy, Side.BUY),
            (lo, half_sell, Side.SELL),
            (c, half_sell, Side.SELL),
        ]
    out = []
    for k, (price, size, side) in enumerate(legs):
        if size > ZERO and price > ZERO:
            out.append(
                Trade(instrument.key, t0 + _QUARTER * k, price, size, side, f"k{row[0]}-{k}")
            )
    return out


async def fetch_klines(
    client: httpx.AsyncClient, symbol: str, start: datetime, end: datetime
) -> list[list[Any]]:
    """1m klines in [start, end), oldest first, paging 1500 at a time."""
    rows: list[list[Any]] = []
    cursor = int(start.timestamp() * 1000)
    stop = int(end.timestamp() * 1000)
    while cursor < stop:
        resp = await client.get(KLINES_PATH, params={
            "symbol": symbol, "interval": "1m", "startTime": cursor, "endTime": stop - 1,
            "limit": KLINE_LIMIT,
        })  # fmt: skip
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        rows.extend(batch)
        cursor = int(batch[-1][0]) + 60_000
    closed = [r for r in rows if int(r[6]) < stop]  # drop the still-forming minute
    log.info("%s: %d klines from %s", symbol, len(closed), start.isoformat())
    return closed


def klines_to_trades(rows: Sequence[Sequence[Any]], instrument: Instrument) -> Iterator[Trade]:
    for row in rows:
        yield from kline_to_trades(row, instrument)
