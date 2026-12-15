"""Paper-trade a trade stream end to end: modules 1-8 decide, module 9 executes on the
paper broker, fills come from the same trades.

    python -m orderflow.tools.paper_replay --demo
    python -m orderflow.tools.paper_replay --demo --min-score 0.4   # plumbing check
    python -m orderflow.tools.paper_replay --symbol BTCUSDT data/BTCUSDT-aggTrades-*.zip

The scan runs once per closed footprint bar (default 5m) after enough history exists.
This is the same code path the phone will run live in paper mode. It is not a backtest
report (module 10 adds statistics, walk-forward and costs analysis).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from orderflow.adapters.historical import load_binance_agg_trades
from orderflow.core.config import Settings, load_settings, parse_interval
from orderflow.core.logging_setup import configure_logging
from orderflow.core.models import Instrument, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.engine import ExecutionEngine
from orderflow.execution.models import ManagedTrade
from orderflow.execution.paper import PaperBroker
from orderflow.execution.risk import load_news_calendar
from orderflow.execution.store import StateStore
from orderflow.modules.scoring import log_decision, score_setup
from orderflow.pipeline.replay import HistoryBuilder, scan_and_analyze
from orderflow.tools.scan_history import demo_trades, load_offline_instrument

log = logging.getLogger("orderflow.paper_replay")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


async def replay(
    settings: Settings, inst: Instrument, trades: Iterable[Trade], store_path: str = ":memory:"
) -> tuple[ExecutionEngine, PaperBroker, dict[str, int]]:
    cal = SessionCalendar.from_settings(settings.session)
    hb = HistoryBuilder(inst, settings, cal)
    broker = PaperBroker(
        {inst.symbol: inst},
        settings.execution.paper,
        Decimal(str(settings.account.paper_starting_balance)),
    )
    clock = {"now": EPOCH}
    events: list[str] = []
    engine = ExecutionEngine(
        settings,
        broker,
        StateStore(store_path),
        {inst.symbol: inst},
        cal,
        load_news_calendar(settings.news),
        clock=lambda: clock["now"],
        on_event=lambda kind, data: events.append(kind),
    )
    step = parse_interval(settings.footprint.interval)
    warmup = max(settings.scanner.atr_period_sessions, max(settings.scanner.lookback_sessions) + 1)
    stats = {"trades_seen": 0, "scans": 0, "candidates": 0, "accepted": 0, "submitted": 0}
    next_scan: datetime | None = None
    started = False
    for t in trades:
        clock["now"] = t.ts
        if not started:
            await engine.start()
            started = True
        hb.on_trade(t)
        await broker.on_trade(t)
        await engine.on_tick()
        stats["trades_seen"] += 1
        if next_scan is None:
            next_scan = t.ts - (t.ts - EPOCH) % step + step
        if t.ts < next_scan:
            continue
        next_scan = t.ts - (t.ts - EPOCH) % step + step
        if len(hb.session_bars) < warmup:
            continue
        stats["scans"] += 1
        result = scan_and_analyze(hb.snapshot(closed_bars_only=True), settings, cal)
        if result is None:
            continue
        stats["candidates"] += 1
        signal = score_setup(result, settings)
        log_decision(signal, settings.scoring.decision_log_path)
        if signal.accepted:
            stats["accepted"] += 1
            trade, _ = await engine.submit(signal)
            stats["submitted"] += trade is not None
    stats.update({f"event_{k}": events.count(k) for k in sorted(set(events))})
    return engine, broker, stats


def report(
    engine: ExecutionEngine, broker: PaperBroker, stats: dict[str, int], start_balance: Decimal
) -> str:
    trades: list[ManagedTrade] = engine.store.trades_since(EPOCH)
    lines = ["paper replay summary", *(f"  {k}: {v}" for k, v in stats.items())]
    for t in trades:
        lines.append(
            f"  {t.created_ts:%Y-%m-%d %H:%M} {t.symbol} {t.state.value:<7} "
            f"qty {t.filled_qty} entry {t.avg_entry} exit: {t.exit_reason} "
            f"net {t.net_pnl:+.2f}"
        )
    lines.append(f"  balance {start_balance} -> {broker.balance:.2f}")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("files", nargs="*", type=Path)
    p.add_argument("--config", default="config/settings.yaml")
    p.add_argument("--instruments", default="config/instruments.yaml", type=Path)
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--demo", action="store_true")
    p.add_argument("--min-score", type=float, help="override scoring.min_score (testing only)")
    args = p.parse_args()
    settings = load_settings(args.config)
    if args.min_score is not None:
        settings = settings.model_copy(
            update={"scoring": settings.scoring.model_copy(update={"min_score": args.min_score})}
        )
    configure_logging(settings.app.log_level, settings.app.log_json)
    inst = load_offline_instrument(args.instruments, Venue.BINANCE_USDM, args.symbol.upper())
    if args.demo:
        trades: Iterable[Trade] = demo_trades(inst, SessionCalendar.from_settings(settings.session))
    elif args.files:
        trades = (t for f in sorted(args.files) for t in load_binance_agg_trades(f, inst.symbol))
    else:
        raise SystemExit("give aggTrades files or --demo")
    engine, broker, stats = asyncio.run(replay(settings, inst, trades))
    try:
        print(report(engine, broker, stats, Decimal(str(settings.account.paper_starting_balance))))
    finally:
        engine.store.close()


if __name__ == "__main__":
    main()
