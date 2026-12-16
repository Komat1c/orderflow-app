"""Run the bot.

Desktop:
    python -m orderflow.runtime                       # paper trading on live Binance data
    python -m orderflow.runtime --feed synthetic      # offline demo, no network
    python -m orderflow.runtime --overrides my.yaml --data-dir ~/orderflow-data

It prints a dashboard URL (with its access token) to open in a browser.
Android: the app calls :func:`android_main` from its foreground service.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import threading
from decimal import Decimal
from pathlib import Path

import yaml

from orderflow.core.config import Feed, Settings, load_settings
from orderflow.core.logging_setup import configure_logging
from orderflow.core.models import AssetClass, Instrument, Venue
from orderflow.runtime import diagnostics
from orderflow.runtime.service import Runtime

log = logging.getLogger("orderflow.runtime")


def load_offline_instruments(
    path: Path, venue: Venue = Venue.BINANCE_USDM
) -> dict[str, Instrument]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = {}
    for sym, meta in (raw.get(venue.value) or {}).items():
        out[sym] = Instrument(
            sym,
            venue,
            AssetClass.CRYPTO_PERP,
            Decimal(meta["tick_size"]),
            Decimal(meta["lot_size"]),
            Decimal(meta["min_notional"]),
        )
    return out


def build_runtime(
    config: Path,
    overrides: Path | None,
    data_dir: Path,
    feed: str | None = None,
    port: int | None = None,
) -> Runtime:
    settings: Settings = load_settings(config, overrides)
    # Same files without the lead strategy's profile: what each strategy is layered on.
    base: Settings = load_settings(config, overrides, apply_strategy=False)
    updates: dict[str, object] = {}
    if feed:
        updates["feed"] = Feed(feed)
    if port:
        updates["api_port"] = port
    if updates:
        settings = settings.model_copy(
            update={"runtime": settings.runtime.model_copy(update=updates)}
        )
        base = base.model_copy(update={"runtime": base.runtime.model_copy(update=updates)})
    configure_logging(settings.app.log_level, settings.app.log_json)
    data_dir.mkdir(parents=True, exist_ok=True)
    project_root = config.resolve().parent.parent
    offline = load_offline_instruments(
        config.resolve().parent / "instruments.yaml", settings.runtime.venue
    )
    diagnostics.install(data_dir, settings.diagnostics)
    rt = Runtime(settings, data_dir, project_root, offline, base_settings=base)
    rt.overrides_path = overrides
    return rt


_android_lock = threading.Lock()
_android_loop: asyncio.AbstractEventLoop | None = None
_android_task: asyncio.Task[None] | None = None
_android_stop_requested = False


def android_stop() -> None:
    """Ask a running :func:`android_main` to shut down cleanly (safe from any thread)."""
    global _android_stop_requested
    with _android_lock:
        _android_stop_requested = True
        loop, task = _android_loop, _android_task
    if loop is not None and task is not None and not loop.is_closed():
        loop.call_soon_threadsafe(task.cancel)


def android_main(config: str, overrides: str, data_dir: str) -> None:
    """Entry point for the Android foreground service; returns cleanly on :func:`android_stop`."""
    global _android_stop_requested

    async def _run() -> None:
        global _android_loop, _android_task
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        assert task is not None
        with _android_lock:
            if _android_stop_requested:
                return
            _android_loop = loop
            _android_task = task
        try:
            rt = build_runtime(Path(config), Path(overrides), Path(data_dir))
            await rt.run()
        finally:
            with _android_lock:
                if _android_task is task:
                    _android_loop = None
                    _android_task = None

    with _android_lock:
        _android_stop_requested = False
    try:
        asyncio.run(_run())
    except asyncio.CancelledError:
        log.info("android_main stopped")


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--config", type=Path, default=Path("config/settings.yaml"))
    p.add_argument("--overrides", type=Path, default=None)
    p.add_argument("--data-dir", type=Path, default=Path("data"))
    p.add_argument("--feed", choices=[f.value for f in Feed])
    p.add_argument("--port", type=int)
    args = p.parse_args()
    rt = build_runtime(args.config, args.overrides, args.data_dir, args.feed, args.port)
    try:
        asyncio.run(rt.run())
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    main()
