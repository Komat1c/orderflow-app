"""SQLite cache and Bybit V5 resolver for real per-symbol instrument metadata.

Fetches real ``tickSize``, ``qtyStep`` (lot_size), ``minNotionalValue`` (min_notional),
and 24h USDT turnover from Bybit V5 public endpoints so multi-market backtests use
exact tick/lot precision instead of a hardcoded 0.01 placeholder.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from orderflow.core.models import AssetClass, Instrument, Venue

log = logging.getLogger("orderflow.instrument_cache")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS instruments (
    venue        TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    tick_size    TEXT NOT NULL,
    lot_size     TEXT NOT NULL,
    min_notional TEXT NOT NULL,
    turnover_24h REAL NOT NULL DEFAULT 0.0,
    updated_ms   INTEGER NOT NULL,
    PRIMARY KEY (venue, symbol)
);
"""


class InstrumentCache:
    """WAL SQLite cache for per-symbol tick/lot/notional metadata."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> InstrumentCache:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def upsert_many(
        self,
        venue: str,
        items: Sequence[tuple[Instrument, float]],
    ) -> int:
        if not items:
            return 0
        now_ms = int(time.time() * 1000)
        self._db.executemany(
            "INSERT INTO instruments (venue, symbol, tick_size, lot_size, min_notional, turnover_24h, updated_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(venue, symbol) DO UPDATE SET "
            "tick_size=excluded.tick_size, lot_size=excluded.lot_size, "
            "min_notional=excluded.min_notional, turnover_24h=excluded.turnover_24h, "
            "updated_ms=excluded.updated_ms",
            [
                (
                    venue,
                    inst.symbol,
                    str(inst.tick_size),
                    str(inst.lot_size),
                    str(inst.min_notional),
                    float(turn),
                    now_ms,
                )
                for inst, turn in items
            ],
        )
        self._db.commit()
        return len(items)

    def get_map(self, venue: Venue) -> dict[str, Instrument]:
        rows = self._db.execute(
            "SELECT symbol, tick_size, lot_size, min_notional FROM instruments WHERE venue = ?",
            (venue.value,),
        ).fetchall()
        out: dict[str, Instrument] = {}
        for sym, tick, lot, notional in rows:
            out[str(sym)] = Instrument(
                symbol=str(sym),
                venue=venue,
                asset_class=AssetClass.CRYPTO_PERP,
                tick_size=Decimal(str(tick)),
                lot_size=Decimal(str(lot)),
                min_notional=Decimal(str(notional)),
            )
        return out

    def top_by_turnover(self, venue: Venue, limit: int, quote_coin: str = "USDT") -> list[str]:
        rows = self._db.execute(
            "SELECT symbol FROM instruments WHERE venue = ? AND symbol LIKE ? "
            "ORDER BY turnover_24h DESC, symbol ASC LIMIT ?",
            (venue.value, f"%{quote_coin}", int(limit)),
        ).fetchall()
        return [str(r[0]) for r in rows]


def default_instrument(symbol: str, venue: Venue) -> Instrument:
    """Reasonable fallback only when offline and not yet cached."""
    return Instrument(
        symbol=symbol,
        venue=venue,
        asset_class=AssetClass.CRYPTO_PERP,
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
        min_notional=Decimal("5"),
    )


async def fetch_bybit_linear_universe(
    rest_base_url: str = "https://api.bybit.com",
    quote_coin: str = "USDT",
    timeout_s: float = 15.0,
) -> list[tuple[Instrument, float]]:
    """Fetch all active Bybit linear perpetual instruments + 24h turnover sorted descending."""
    async with httpx.AsyncClient(base_url=rest_base_url, timeout=timeout_s) as client:
        # 1) Instruments info (paged)
        raw_insts: list[dict[str, Any]] = []
        cursor = ""
        while True:
            params: dict[str, Any] = {"category": "linear", "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            r = await client.get("/v5/market/instruments-info", params=params)
            r.raise_for_status()
            body = r.json()
            res = body.get("result", {})
            raw_insts.extend(res.get("list", []))
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                break

        # 2) Tickers for 24h turnover
        tr = await client.get("/v5/market/tickers", params={"category": "linear"})
        tr.raise_for_status()
        turnover_by_sym: dict[str, float] = {}
        for row in tr.json().get("result", {}).get("list", []):
            sym = str(row.get("symbol") or "")
            try:
                turnover_by_sym[sym] = float(row.get("turnover24h") or 0.0)
            except (TypeError, ValueError):
                turnover_by_sym[sym] = 0.0

    items: list[tuple[Instrument, float]] = []
    for info in raw_insts:
        if info.get("status") != "Trading":
            continue
        if info.get("contractType") != "LinearPerpetual":
            continue
        if info.get("quoteCoin") != quote_coin:
            continue
        sym = str(info.get("symbol") or "")
        pf = info.get("priceFilter") or {}
        lf = info.get("lotSizeFilter") or {}
        try:
            tick = Decimal(str(pf.get("tickSize") or "0.01"))
            lot = Decimal(str(lf.get("qtyStep") or "0.001"))
            min_notional = Decimal(str(lf.get("minNotionalValue") or "5"))
            if tick <= 0 or lot <= 0:
                continue
        except Exception:  # noqa: BLE001
            continue
        inst = Instrument(
            symbol=sym,
            venue=Venue.BYBIT_LINEAR,
            asset_class=AssetClass.CRYPTO_PERP,
            tick_size=tick,
            lot_size=lot,
            min_notional=min_notional,
        )
        items.append((inst, turnover_by_sym.get(sym, 0.0)))

    items.sort(key=lambda pair: (pair[1], pair[0].symbol), reverse=True)
    return items


async def resolve_universe_and_instruments(
    *,
    cache_path: Path,
    venue: Venue,
    universe_mode: str = "custom",
    custom_symbols: Sequence[str] = (),
    top_n: int = 30,
    bybit_rest: str = "https://api.bybit.com",
    quote_coin: str = "USDT",
    timeout_s: float = 15.0,
) -> tuple[list[str], dict[str, Instrument]]:
    """Resolve target symbols and real per-symbol Instrument metadata (with SQLite cache fallback)."""
    mode = universe_mode.strip().lower()
    cached_map: dict[str, Instrument] = {}
    if cache_path.exists():
        with InstrumentCache(cache_path) as ic:
            cached_map = ic.get_map(venue)

    # Refresh from Bybit when online if we need top_N or missing symbols
    need_fetch = venue is Venue.BYBIT_LINEAR and (
        mode.startswith("top_")
        or not cached_map
        or any(s not in cached_map for s in custom_symbols)
    )
    if need_fetch:
        try:
            items = await fetch_bybit_linear_universe(bybit_rest, quote_coin=quote_coin, timeout_s=timeout_s)
            with InstrumentCache(cache_path) as ic:
                ic.upsert_many(venue.value, items)
                cached_map = ic.get_map(venue)
        except Exception as exc:  # noqa: BLE001 - fall back to cached metadata offline
            log.warning("instrument universe fetch failed (%s); using cached metadata", exc)

    if mode == "cached":
        from orderflow.storage.candle_cache import CandleCache

        if cache_path.exists():
            with CandleCache(cache_path) as cc:
                syms = [row["symbol"] for row in cc.summary() if row["venue"] == venue.value]
        else:
            syms = []
    elif mode.startswith("top_"):
        try:
            n = max(1, min(200, int(mode.split("_", 1)[1])))
        except ValueError:
            n = max(1, min(200, int(top_n)))
        with InstrumentCache(cache_path) as ic:
            syms = ic.top_by_turnover(venue, n, quote_coin=quote_coin)
        if not syms and custom_symbols:
            syms = [s.strip().upper() for s in custom_symbols if s.strip()]
    else:
        syms = [s.strip().upper() for s in custom_symbols if s.strip()]

    syms = list(dict.fromkeys(syms))
    inst_map: dict[str, Instrument] = {}
    for sym in syms:
        inst_map[sym] = cached_map.get(sym) or default_instrument(sym, venue)
    return syms, inst_map
