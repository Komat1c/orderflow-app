"""Handlers for Multi-Strategy Arena, Multi-Market Candle Cache, and Background Backtest Jobs."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from orderflow.backtest.no_cheat import run_multi_strategy_no_cheat
from orderflow.core.models import Venue
from orderflow.storage.candle_cache import (
    CandleCache,
    sync_binance_klines,
    sync_bybit_klines,
)
from orderflow.storage.instrument_cache import resolve_universe_and_instruments

log = logging.getLogger("orderflow.arena_api")

_JOBS: dict[str, dict[str, Any]] = {}
_JOB_TASKS: dict[str, asyncio.Task[Any]] = {}
_JOB_CANCEL: dict[str, threading.Event] = {}


def get_arena_payload(rt: Any) -> dict[str, Any]:
    arena = getattr(rt, "arena", None)
    if arena is None:
        return {
            "enabled": False,
            "multi_strategy_live": bool(getattr(rt.s.runtime, "multi_strategy_live", True)),
            "fast_start_from_cache": bool(
                getattr(
                    rt,
                    "fast_start_override",
                    getattr(rt.s.runtime, "fast_start_from_cache", False),
                )
            ),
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


def _resolve_cache_path(rt: Any) -> Path:
    p = getattr(rt, "candle_cache_path", None)
    if p is not None:
        return Path(p)
    rel = getattr(rt.s.runtime, "candle_cache_path", "data/candles.sqlite")
    if hasattr(rt, "data_path"):
        dp = rt.data_path(rel)
        if dp:
            return Path(dp)
    return Path(rel)


def _last_report_path(rt: Any) -> Path:
    return _resolve_cache_path(rt).parent / "backtest_last.json"


def get_cache_status(rt: Any) -> dict[str, Any]:
    p = _resolve_cache_path(rt)
    if not p.exists():
        return {"path": str(p), "total_candles": 0, "market_count": 0, "series": []}
    with CandleCache(p) as cache:
        series = cache.summary()
    total_candles = sum(int(x["candles"]) for x in series)
    return {
        "path": str(p),
        "total_candles": total_candles,
        "market_count": len(series),
        "series": series,
    }


def get_job_status(job_id: str) -> dict[str, Any] | None:
    return _JOBS.get(job_id)


def cancel_job(job_id: str) -> dict[str, Any]:
    ev = _JOB_CANCEL.get(job_id)
    if ev is not None:
        ev.set()
    task = _JOB_TASKS.get(job_id)
    if task is not None and not task.done():
        task.cancel()
    job = _JOBS.get(job_id)
    if job is not None and job["status"] == "running":
        job["status"] = "cancelled"
        job["message"] = "Cancelled by user"
    return {"ok": job is not None, "job_id": job_id}


def get_last_backtest_report(rt: Any) -> dict[str, Any]:
    rp = _last_report_path(rt)
    if rp.is_file():
        try:
            return {"ok": True, "report": json.loads(rp.read_text(encoding="utf-8"))}
        except Exception:  # noqa: BLE001
            pass
    return {"ok": False, "report": None}


async def start_cache_download_job(
    rt: Any,
    symbols: list[str] | None = None,
    days: int = 30,
    universe_mode: str = "custom",
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:10]
    cancel_ev = threading.Event()
    _JOB_CANCEL[job_id] = cancel_ev
    job: dict[str, Any] = {
        "job_id": job_id,
        "kind": "download",
        "status": "running",
        "done": 0,
        "total": 1,
        "current": "",
        "message": "Resolving market universe…",
        "result": None,
        "error": None,
    }
    _JOBS[job_id] = job

    async def _runner() -> None:
        try:
            cache_path = _resolve_cache_path(rt)
            days_clamped = max(2, min(60, int(days)))
            custom = symbols or rt.pinned or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
            target_syms, _ = await resolve_universe_and_instruments(
                cache_path=cache_path,
                venue=rt.venue,
                universe_mode=universe_mode,
                custom_symbols=custom,
                bybit_rest=rt.s.data.bybit_linear.rest_base_url,
                quote_coin=rt.s.screener.quote_coin,
                timeout_s=rt.s.data.http_timeout_s,
            )
            if not target_syms:
                raise RuntimeError("No symbols matched selected universe")

            job["total"] = len(target_syms)
            end = datetime.now(UTC)
            start = end - timedelta(days=days_clamped)
            sem = asyncio.Semaphore(5)
            downloaded: list[dict[str, Any]] = []

            if rt.venue is Venue.BYBIT_LINEAR:
                from orderflow.adapters.bybit import fetch_klines

                async with httpx.AsyncClient(
                    base_url=rt.s.data.bybit_linear.rest_base_url,
                    timeout=rt.s.data.http_timeout_s,
                ) as client:

                    async def _one_bybit(sym: str) -> None:
                        if cancel_ev.is_set():
                            return
                        async with sem:
                            if cancel_ev.is_set():
                                return
                            job["current"] = sym
                            job["message"] = f"Downloading {sym} ({job['done'] + 1}/{len(target_syms)})"
                            rows = await sync_bybit_klines(
                                cache_path, client, sym, start, end,
                                fetcher=fetch_klines, venue=rt.venue.value,
                            )
                            downloaded.append({"symbol": sym, "candles": len(rows)})
                            job["done"] += 1

                    await asyncio.gather(*(_one_bybit(s) for s in target_syms))
            else:
                from orderflow.runtime.warmup import fetch_klines

                async with httpx.AsyncClient(
                    base_url=rt.s.data.binance_usdm.rest_base_url,
                    timeout=rt.s.data.http_timeout_s,
                ) as client:

                    async def _one_binance(sym: str) -> None:
                        if cancel_ev.is_set():
                            return
                        async with sem:
                            if cancel_ev.is_set():
                                return
                            job["current"] = sym
                            job["message"] = f"Downloading {sym} ({job['done'] + 1}/{len(target_syms)})"
                            rows = await sync_binance_klines(
                                cache_path, client, sym, start, end,
                                fetcher=fetch_klines, venue=rt.venue.value,
                            )
                            downloaded.append({"symbol": sym, "candles": len(rows)})
                            job["done"] += 1

                    await asyncio.gather(*(_one_binance(s) for s in target_syms))

            if cancel_ev.is_set():
                job["status"] = "cancelled"
                job["message"] = "Download cancelled"
            else:
                job["status"] = "completed"
                job["message"] = f"Cached {len(downloaded)} markets ({days_clamped}d)"
                job["result"] = {"downloaded": downloaded, "markets": len(downloaded)}
        except asyncio.CancelledError:
            job["status"] = "cancelled"
            job["message"] = "Download cancelled"
        except Exception as exc:  # noqa: BLE001
            log.exception("cache download job failed")
            job["status"] = "failed"
            job["error"] = str(exc)
            job["message"] = f"Failed: {exc}"

    _JOB_TASKS[job_id] = asyncio.create_task(_runner())
    return {"ok": True, "job_id": job_id}


async def start_backtest_job(
    rt: Any,
    symbols: list[str] | None = None,
    days: int = 21,
    strategies: list[str] | None = None,
    demo: bool = False,
    universe_mode: str = "custom",
    auto_download: bool = False,
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:10]
    cancel_ev = threading.Event()
    _JOB_CANCEL[job_id] = cancel_ev
    job: dict[str, Any] = {
        "job_id": job_id,
        "kind": "backtest",
        "status": "running",
        "done": 0,
        "total": 1,
        "current": "",
        "message": "Resolving markets & tick sizes…",
        "result": None,
        "error": None,
    }
    _JOBS[job_id] = job

    async def _runner() -> None:
        try:
            cache_path = _resolve_cache_path(rt)
            days_clamped = max(5, min(60, int(days)))
            custom = symbols or rt.pinned or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
            if demo:
                from orderflow.storage.instrument_cache import default_instrument
                target_syms = [s.strip().upper() for s in custom if s.strip()]
                inst_map = {s: default_instrument(s, rt.venue) for s in target_syms}
            else:
                target_syms, inst_map = await resolve_universe_and_instruments(
                    cache_path=cache_path,
                    venue=rt.venue,
                    universe_mode=universe_mode,
                    custom_symbols=custom,
                    bybit_rest=rt.s.data.bybit_linear.rest_base_url,
                    quote_coin=rt.s.screener.quote_coin,
                    timeout_s=rt.s.data.http_timeout_s,
                )
            if not target_syms:
                raise RuntimeError("No markets found for selected universe")

            if auto_download and not demo and rt.venue is Venue.BYBIT_LINEAR:
                from orderflow.adapters.bybit import fetch_klines

                job["total"] = len(target_syms)
                end = datetime.now(UTC)
                start = end - timedelta(days=days_clamped)
                sem = asyncio.Semaphore(5)
                async with httpx.AsyncClient(
                    base_url=rt.s.data.bybit_linear.rest_base_url,
                    timeout=rt.s.data.http_timeout_s,
                ) as client:

                    async def _dl(sym: str) -> None:
                        if cancel_ev.is_set():
                            return
                        async with sem:
                            job["current"] = sym
                            job["message"] = f"Syncing candles {sym} ({job['done'] + 1}/{len(target_syms)})"
                            await sync_bybit_klines(
                                cache_path, client, sym, start, end,
                                fetcher=fetch_klines, venue=rt.venue.value,
                            )
                            job["done"] += 1

                    await asyncio.gather(*(_dl(s) for s in target_syms))

            job["done"] = 0
            job["total"] = len(target_syms)

            def _progress(done: int, total: int, sym: str, msg: str) -> None:
                job["done"] = done
                job["total"] = total
                job["current"] = sym
                job["message"] = msg

            report = await asyncio.to_thread(
                run_multi_strategy_no_cheat,
                getattr(rt, "base_s", rt.s),  # strategies layer on the clean base
                rt.config_dir,
                cache_path,
                target_syms,
                days_clamped,
                strategies,
                bool(demo),
                inst_map,
                _progress,
                cancel_ev.is_set,
            )
            rp = _last_report_path(rt)
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps(report), encoding="utf-8")

            job["status"] = "completed"
            job["message"] = (
                f"Done ({report.get('markets_with_data', 0)}/{len(target_syms)} markets, {days_clamped}d)"
            )
            job["result"] = report
        except asyncio.CancelledError:
            job["status"] = "cancelled"
            job["message"] = "Backtest cancelled"
        except Exception as exc:  # noqa: BLE001
            if "cancelled" in str(exc).lower():
                job["status"] = "cancelled"
                job["message"] = "Backtest cancelled"
            else:
                log.exception("backtest job failed")
                job["status"] = "failed"
                job["error"] = str(exc)
                job["message"] = f"Failed: {exc}"

    _JOB_TASKS[job_id] = asyncio.create_task(_runner())
    return {"ok": True, "job_id": job_id}


async def trigger_cache_download(
    rt: Any, symbols: list[str] | None = None, days: int = 30
) -> dict[str, Any]:
    return await start_cache_download_job(rt, symbols=symbols, days=days, universe_mode="custom")


async def run_backtest_payload(
    rt: Any,
    symbols: list[str] | None = None,
    days: int = 21,
    strategies: list[str] | None = None,
    demo: bool = False,
) -> dict[str, Any]:
    syms = symbols or rt.pinned or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    cache_path = _resolve_cache_path(rt)
    return await asyncio.to_thread(
        run_multi_strategy_no_cheat,
        getattr(rt, "base_s", rt.s),  # strategies layer on the clean base
        rt.config_dir,
        cache_path,
        [s.strip().upper() for s in syms if s.strip()],
        max(5, min(60, int(days))),
        strategies,
        bool(demo),
    )
