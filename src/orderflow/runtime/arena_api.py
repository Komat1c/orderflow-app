"""Framework-agnostic handlers for Candle Cache, Multi-Strategy Arena, and No-Cheat Backtest."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from orderflow.backtest.no_cheat import run_multi_strategy_no_cheat
from orderflow.storage.candle_cache import CandleCache
from orderflow.tools.download_candles import download_symbols


def get_arena_payload(rt: Any) -> dict[str, Any]:
    if getattr(rt, "arena", None) is None:
        return {"enabled": False, "strategies": [], "recommended_best": None}
    data = rt.arena.leaderboard()
    data["enabled"] = True
    return data


def toggle_arena_strategy(rt: Any, strategy: str, enabled: bool) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if arena is None:
        return {"ok": False, "error": "arena not enabled"}
    ok = arena.set_enabled(strategy, bool(enabled))
    return {"ok": ok, "strategy": strategy, "enabled": bool(enabled)}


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


def load_arena_html() -> str:
    html_path = Path(__file__).parent / "static" / "arena.html"
    if html_path.is_file():
        return html_path.read_text(encoding="utf-8")
    return "<html><body><h1>Arena UI missing</h1></body></html>"
