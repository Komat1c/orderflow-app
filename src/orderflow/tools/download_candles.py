"""CLI tool to pre-download 1m candle history into data/candles.sqlite.

Usage:
    python -m orderflow.tools.download_candles --days 30 --symbols BTCUSDT,ETHUSDT,SOLUSDT
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from orderflow.core.config import load_settings
from orderflow.core.models import Venue
from orderflow.storage.candle_cache import (
    CandleCache,
    sync_binance_klines,
    sync_bybit_klines,
)

log = logging.getLogger("orderflow.download_candles")
UTC = timezone.utc


async def download_symbols(
    *,
    cache_path: Path,
    venue: Venue,
    symbols: list[str],
    days: int,
    bybit_rest: str = "https://api.bybit.com",
    binance_rest: str = "https://fapi.binance.com",
    timeout_s: float = 20.0,
) -> list[dict[str, object]]:
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    results: list[dict[str, object]] = []
    if venue is Venue.BYBIT_LINEAR:
        from orderflow.adapters.bybit import fetch_klines

        async with httpx.AsyncClient(base_url=bybit_rest, timeout=timeout_s) as client:
            for sym in symbols:
                rows = await sync_bybit_klines(
                    cache_path, client, sym, start, end, fetcher=fetch_klines, venue=venue.value
                )
                results.append({"symbol": sym, "venue": venue.value, "candles": len(rows)})
    else:
        from orderflow.runtime.warmup import fetch_klines

        async with httpx.AsyncClient(base_url=binance_rest, timeout=timeout_s) as client:
            for sym in symbols:
                rows = await sync_binance_klines(
                    cache_path, client, sym, start, end, fetcher=fetch_klines, venue=venue.value
                )
                results.append({"symbol": sym, "venue": venue.value, "candles": len(rows)})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Pre-download 1m candle history to SQLite cache.")
    parser.add_argument("--config", default="config/settings.yaml")
    parser.add_argument("--overrides", default="config/overrides.yaml")
    parser.add_argument("--venue", choices=["bybit_linear", "binance_usdm"], default=None)
    parser.add_argument("--symbols", default=None, help="Comma-separated symbols (default: configured)")
    parser.add_argument("--days", type=int, default=30, help="Days of 1m history to cache")
    parser.add_argument("--cache", default=None, help="SQLite cache path (default: data/candles.sqlite)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ov = args.overrides if Path(args.overrides).exists() else None
    settings = load_settings(args.config, ov)
    venue = Venue(args.venue) if args.venue else settings.runtime.venue
    if args.symbols:
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        symbols = settings.symbols_for(venue) or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    cache_path = Path(args.cache or settings.runtime.candle_cache_path)

    res = asyncio.run(
        download_symbols(
            cache_path=cache_path,
            venue=venue,
            symbols=symbols,
            days=args.days,
            bybit_rest=settings.data.bybit_linear.rest_base_url,
            binance_rest=settings.data.binance_usdm.rest_base_url,
            timeout_s=settings.data.http_timeout_s,
        )
    )
    for item in res:
        print(f"CACHED {item['venue']} {item['symbol']}: {item['candles']} 1m candles")
    with CandleCache(cache_path) as cache:
        print(f"Cache file: {cache_path} ({len(cache.summary())} symbol series)")


if __name__ == "__main__":
    main()
