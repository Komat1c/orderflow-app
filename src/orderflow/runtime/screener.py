"""Whole-market screener (stage 1 of the two-stage scan).

Every ``screener.refresh_minutes`` it takes all trading USDT perpetuals on Bybit, keeps the
``max_symbols_screened`` most liquid ones above ``min_turnover_24h``, and, from hourly
candles (one request per symbol), measures how far each one is from its 3D / 7D low
(same definition as module 1: lowest low of the last N completed Cairo sessions, in units
of the daily ATR).

The closest ``deep_slots`` symbols within ``shortlist_max_distance_atr`` of a low, or
having swept it today, are promoted to stage 2: live trades and order book, footprint,
absorption, exhaustion and scoring. A phone cannot stream live order flow for hundreds of
contracts, but it can afford one cheap REST call per contract every 15 minutes.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from orderflow.adapters.bybit import fetch_klines, fetch_tickers
from orderflow.core.config import Settings
from orderflow.core.models import Bar, Instrument, ms_to_utc
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.indicators import InsufficientDataError, atr

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScreenRow:
    symbol: str
    price: Decimal
    turnover_24h: float
    atr: Decimal
    window: int  # sessions of the nearest low (3 or 7)
    low: Decimal
    distance_atr: float  # (price - low) / ATR; negative = below the low
    swept: bool  # today's low traded below that low


@dataclass
class ScreenResult:
    ts: datetime | None = None
    screened: int = 0
    rows: list[ScreenRow] = field(default_factory=list)  # nearest first
    shortlist: list[str] = field(default_factory=list)


def session_bars_from_hourly(
    symbol_key: str, rows: Sequence[Sequence[Any]], calendar: SessionCalendar, today: date
) -> tuple[list[Bar], Decimal | None]:
    """Hourly rows [startMs, o, h, l, c, vol, ...] -> (completed session bars, today's low)."""
    by_day: dict[date, list[Sequence[Any]]] = defaultdict(list)
    for r in rows:
        by_day[calendar.session_date(ms_to_utc(int(r[0])))].append(r)
    bars: list[Bar] = []
    today_low: Decimal | None = None
    for d in sorted(by_day):
        rs = by_day[d]
        hi = max(Decimal(str(r[2])) for r in rs)
        lo = min(Decimal(str(r[3])) for r in rs)
        if d == today:
            today_low = lo
            continue
        if d > today:
            continue
        s = calendar.session(d)
        vol = sum((Decimal(str(r[5])) for r in rs), Decimal(0))
        bars.append(
            Bar(
                symbol_key,
                "session",
                s.start,
                s.end,
                Decimal(str(rs[0][1])),
                hi,
                lo,
                Decimal(str(rs[-1][4])),
                vol,
                vol / 2,
                vol / 2,
                len(rs),
            )
        )
    return bars, today_low


def screen_row(
    inst: Instrument,
    rows: Sequence[Sequence[Any]],
    price: Decimal,
    turnover: float,
    calendar: SessionCalendar,
    settings: Settings,
    now: datetime,
) -> ScreenRow | None:
    sc = settings.scanner
    try:
        bars, today_low = session_bars_from_hourly(
            inst.key, rows, calendar, calendar.session_date(now)
        )
    except (ValueError, IndexError, ArithmeticError) as exc:  # malformed candles: skip symbol
        log.debug("screen %s: bad candles (%s)", inst.symbol, exc)
        return None
    if len(bars) < max(sc.atr_period_sessions, max(sc.lookback_sessions)):
        return None
    try:
        a = atr(bars, sc.atr_period_sessions, sc.atr_method)
    except InsufficientDataError:
        return None
    if a <= 0:
        return None
    best: ScreenRow | None = None
    for n in sc.lookback_sessions:
        low = min(b.low for b in bars[-n:])
        dist = float((price - low) / a)
        swept = (today_low is not None and today_low < low) or price < low
        row = ScreenRow(inst.symbol, price, turnover, a, n, low, dist, swept)
        if best is None or abs(dist) < abs(best.distance_atr):
            best = row
    return best


def shortlist(rows: Sequence[ScreenRow], settings: Settings) -> list[str]:
    cfg = settings.screener
    limit = cfg.shortlist_max_distance_atr
    eligible = [
        r
        for r in rows
        if abs(r.distance_atr) <= limit or (r.swept and r.distance_atr >= -2 * limit)
    ]
    eligible.sort(key=lambda r: abs(r.distance_atr))
    return [r.symbol for r in eligible[: cfg.deep_slots]]


async def screen(
    client: httpx.AsyncClient,
    instruments: dict[str, Instrument],
    settings: Settings,
    calendar: SessionCalendar,
    now: datetime,
) -> ScreenResult:
    cfg = settings.screener
    tickers = await fetch_tickers(client)
    liquid = []
    for sym, inst in instruments.items():
        t = tickers.get(sym)
        if t is None:
            continue
        turnover = float(t.get("turnover24h") or 0)
        if turnover >= cfg.min_turnover_24h and t.get("lastPrice"):
            liquid.append((turnover, sym, inst, Decimal(str(t["lastPrice"]))))
    liquid.sort(reverse=True, key=lambda x: x[0])
    liquid = liquid[: cfg.max_symbols_screened]
    days = settings.scanner.atr_period_sessions + 3
    start = calendar.session(calendar.session_date(now) - timedelta(days=days)).start
    sem = asyncio.Semaphore(cfg.request_concurrency)

    async def one(turnover: float, sym: str, inst: Instrument, price: Decimal) -> ScreenRow | None:
        async with sem:
            try:
                rows = await fetch_klines(client, sym, "60", start, now + timedelta(hours=1))
            except (httpx.HTTPError, ValueError) as exc:
                log.debug("screen %s failed: %s", sym, exc)
                return None
        return screen_row(inst, rows, price, turnover, calendar, settings, now)

    results = await asyncio.gather(*(one(*x) for x in liquid))
    rows = sorted((r for r in results if r is not None), key=lambda r: abs(r.distance_atr))
    return ScreenResult(now, len(liquid), rows, shortlist(rows, settings))
