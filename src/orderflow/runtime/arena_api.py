"""Handlers for Multi-Strategy Arena, Candle Cache, and No-Cheat Backtesting."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from orderflow.backtest.no_cheat import run_multi_strategy_no_cheat
from orderflow.storage.candle_cache import CandleCache
from orderflow.tools.download_candles import download_symbols


def get_arena_payload(rt: Any) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if arena is None:
        return {
            "enabled": False,
            "multi_strategy_live": bool(getattr(rt.s.runtime, "multi_strategy_live", True)),
            "fast_start_from_cache": bool(getattr(rt, "fast_start_override", getattr(rt.s.runtime, "fast_start_from_cache", False))),
            "active_count": 0,
            "total_count": 0,
            "strategies": [],
            "recommended_best": None,
        }
    data = arena.leaderboard()
    data["enabled"] = True
    return data


def toggle_arena_strategy(rt: Any, strategy: str, enabled: bool) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if arena is None:
        return {"ok": False, "error": "arena not enabled"}
    ok = arena.set_enabled(strategy, bool(enabled))
    return {"ok": ok, "strategy": strategy, "enabled": bool(enabled), "active": arena.active_names()}


def set_all_arena_strategies(rt: Any, enabled: bool, keep_primary: bool = False) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if arena is None:
        return {"ok": False, "error": "arena not enabled"}
    active = arena.set_all_enabled(bool(enabled), keep_primary=bool(keep_primary))
    return {"ok": True, "active": active}


def set_arena_mode(
    rt: Any,
    multi_strategy_live: bool | None = None,
    fast_start_from_cache: bool | None = None,
) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if multi_strategy_live is not None:
        rt.multi_strategy_live_override = bool(multi_strategy_live)
        if arena is not None:
            arena.multi_strategy_live = bool(multi_strategy_live)
    if fast_start_from_cache is not None:
        rt.fast_start_override = bool(fast_start_from_cache)
        if arena is not None:
            arena.fast_start_from_cache = bool(fast_start_from_cache)
    return {
        "ok": True,
        "multi_strategy_live": getattr(
            rt, "multi_strategy_live_override", getattr(rt.s.runtime, "multi_strategy_live", True)
        ),
        "fast_start_from_cache": getattr(
            rt, "fast_start_override", getattr(rt.s.runtime, "fast_start_from_cache", False)
        ),
    }


async def reset_arena_strategy(rt: Any, strategy: str) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if arena is None:
        return {"ok": False, "error": "arena not enabled"}
    ok = await arena.reset_strategy(strategy)
    return {"ok": ok, "strategy": strategy}


def get_cache_status(rt: Any) -> dict[str, Any]:
    p = getattr(rt, "candle_cache_path", None)
    if p is None or not Path(p).exists():
        return {"path": str(p) if p else None, "series": []}
    with CandleCache(p) as cache:
        return {"path": str(p), "series": cache.summary()}


async def trigger_cache_download(
    rt: Any, symbols: list[str] | None = None, days: int = 30
) -> dict[str, Any]:
    p = getattr(rt, "candle_cache_path", None)
    if p is None:
        rel = getattr(rt.s.runtime, "candle_cache_path", "data/candles.sqlite")
        p = Path(rt.data_path(rel) or "data/candles.sqlite")
    syms = symbols or rt.pinned or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    res = await download_symbols(
        cache_path=Path(p),
        venue=rt.venue,
        symbols=[s.strip().upper() for s in syms if s.strip()],
        days=max(2, min(60, int(days))),
        bybit_rest=rt.s.data.bybit_linear.rest_base_url,
        binance_rest=rt.s.data.binance_usdm.rest_base_url,
        timeout_s=rt.s.data.http_timeout_s,
    )
    return {"ok": True, "downloaded": res}


async def run_backtest_payload(
    rt: Any,
    symbols: list[str] | None = None,
    days: int = 21,
    strategies: list[str] | None = None,
    demo: bool = False,
) -> dict[str, Any]:
    syms = symbols or rt.pinned or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    p = getattr(rt, "candle_cache_path", None)
    cache_path = Path(p) if p else None
    return await asyncio.to_thread(
        run_multi_strategy_no_cheat,
        rt.s,
        rt.config_dir,
        cache_path,
        [s.strip().upper() for s in syms if s.strip()],
        max(5, min(60, int(days))),
        strategies,
        bool(demo),
    )
