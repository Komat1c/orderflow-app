"""Run modules 1 + 2 over historical Binance aggTrades files and print the decision log.

Examples:
    # Built-in synthetic demo (no data needed)
    python -m orderflow.tools.scan_history --demo

    # Real data: daily files from data.binance.vision (USD-M futures, aggTrades),
    # at least ~22 days so ATR(14), the 7D window and RVOL have history.
    python -m orderflow.tools.scan_history --symbol BTCUSDT data/BTCUSDT-aggTrades-2026-11-*.zip

    # Scan as of a specific moment (UTC) instead of the last trade
    python -m orderflow.tools.scan_history --symbol BTCUSDT --asof 2026-11-30T06:00:00Z files...
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from orderflow.adapters.historical import load_binance_agg_trades
from orderflow.core.config import Settings, load_settings
from orderflow.core.logging_setup import configure_logging
from orderflow.core.models import AssetClass, Instrument, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.gex import GexResult, compute_gex
from orderflow.modules.scoring import TradeSignal, log_decision, score_setup
from orderflow.pipeline.replay import HistoryBuilder, ScanResult, scan_and_analyze
from orderflow.sim.synthetic import SyntheticConfig, generate, waypoints
from orderflow.sim.synthetic_options import synthetic_chain
from orderflow.tools.gex_snapshot import load_gex_snapshot

log = logging.getLogger("orderflow.scan_history")


def load_offline_instrument(path: Path, venue: Venue, symbol: str) -> Instrument:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        meta = raw[venue.value][symbol]
    except KeyError as exc:
        raise SystemExit(f"{symbol} missing from {path} under {venue.value}") from exc
    return Instrument(
        symbol,
        venue,
        AssetClass.CRYPTO_PERP,
        Decimal(meta["tick_size"]),
        Decimal(meta["lot_size"]),
        Decimal(meta["min_notional"]),
    )


def demo_trades(inst: Instrument, cal: SessionCalendar) -> Iterable[Trade]:
    """25 balanced sessions, then a quick sweep of the range low that is rejected."""
    today = date(2026, 12, 15)
    first = today - timedelta(days=25)
    pts: list[tuple[datetime, float]] = []
    d = first
    while d < today:
        st = cal.session(d).start
        pts += [
            (st, 100000.0),
            (st + timedelta(hours=6), 101000.0),
            (st + timedelta(hours=14), 99000.0),
            (st + timedelta(hours=20), 100200.0),
        ]
        d += timedelta(days=1)
    t0 = cal.session(today).start
    pts += [
        (t0, 100000.0),
        (t0 + timedelta(hours=2), 99400.0),
        (t0 + timedelta(hours=2, minutes=25), 98800.0),
        (t0 + timedelta(hours=2, minutes=45), 99400.0),
        (t0 + timedelta(hours=6), 99800.0),
    ]
    return generate(
        inst,
        cal.session(first).start,
        t0 + timedelta(hours=6),
        waypoints(pts),
        SyntheticConfig(step=timedelta(seconds=15)),
    )


def _jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, Decimal | datetime | date):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    return obj


def render_signal(signal: TradeSignal) -> str:
    lines = ["", f"DECISION: {signal.summary()}"]
    if signal.risk is not None and signal.reward is not None:
        lines.append(
            f"  risk/unit {signal.risk:.2f} (incl. fees + slippage), reward/unit {signal.reward:.2f}"
        )
    lines += [f"  - {r}" for r in signal.reasons]
    lines += [f"  x rejected: {r}" for r in signal.rejections]
    return "\n".join(lines)


def render(result: ScanResult) -> str:
    c = result.candidate
    rv = "n/a" if c.rvol is None else f"{c.rvol:.2f}"
    lines = [
        f"{c.symbol}  {c.low_type} low  last={c.last_price}  ATR={c.atr:.1f}  RVOL={rv}  @ {c.ts}",
        "  scanner:",
        *(f"    - {r}" for r in c.reasons),
    ]
    ctx = result.context
    if ctx is None:
        lines.append(f"  auction context: {result.note}")
        return "\n".join(lines)
    lines.append(f"  profile row height: {ctx.grid.row_size} ({ctx.grid.row_ticks} ticks)")
    for label, st in (("prior session", ctx.prior), ("current session", ctx.current)):
        lv = st.levels
        lines += [
            (
                f"  {label} {st.session_date}{' (in progress)' if st.provisional else ''}: "
                f"{st.day_type.value}, {st.opening_type.value}"
            ),
            f"    VAL {lv.val}  POC {lv.poc}  VAH {lv.vah}  |  IB {st.ib_low}-{st.ib_high}",
            *(f"    - {r}" for r in st.reasons),
        ]
    for w in ctx.windows:
        comp = w.composite
        la = w.low_auction
        lines += [
            (
                f"  {w.sessions}D composite: {w.state.value}  VAL {comp.val}  POC {comp.poc}  "
                f"VAH {comp.vah}"
            ),
            f"    low {la.reference_low}: {la.behavior.value}, price {la.location.value}",
            *(f"    - {r}" for r in w.reasons),
        ]
    if result.naked_pocs:
        lines.append(
            "  naked POCs: "
            + ", ".join(
                f"{n.price} ({n.session_date}, {n.age_sessions} session{'s' if n.age_sessions > 1 else ''} ago)"
                for n in result.naked_pocs
            )
        )
    flow = result.order_flow
    if flow is not None:
        lines.append(f"  order flow ({flow.bars} footprint bars this session):")
        lines += [f"    - {r}" for r in flow.reasons]
    if result.absorption is not None:
        lines.append("  absorption:")
        lines += [f"    - {r}" for r in result.absorption.reasons]
    if result.exhaustion is not None:
        lines.append(f"  exhaustion (sellers at the low): {result.exhaustion.score:.2f}")
        lines += [f"    - {r}" for r in result.exhaustion.reasons]
    if result.gex is not None:
        lines.append(f"  gamma exposure ({result.gex.currency}, Deribit):")
        lines += [f"    - {r}" for r in result.gex.describe(c.last_price)]
    elif result.gex_note:
        lines.append(f"  gamma exposure: {result.gex_note}")
    for vl in result.volume_levels:
        lines.append(f"  {vl.sessions}D volume nodes: {len(vl.hvns)} HVN, {len(vl.lvns)} LVN")
        for side, items in (("above", vl.above), ("below", vl.below)):
            for lvl in items:
                lines.append(
                    f"    {side:5} {lvl.label:<16} {lvl.price}  ({lvl.distance_atr:+.2f} ATR)"
                )
    return "\n".join(lines)


def run(
    settings: Settings,
    inst: Instrument,
    trades: Iterable[Trade],
    asof: datetime | None,
    gex: GexResult | None = None,
) -> ScanResult | None:
    cal = SessionCalendar.from_settings(settings.session)
    hb = HistoryBuilder(inst, settings, cal)
    n = 0
    for t in trades:
        if asof is not None and t.ts > asof:
            break
        hb.on_trade(t)
        n += 1
    log.info("replayed %d trades for %s", n, inst.symbol)
    if n == 0:
        raise SystemExit("no trades replayed")
    return scan_and_analyze(hb.snapshot(asof), settings, cal, gex=gex)


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("files", nargs="*", type=Path, help="aggTrades .csv/.zip files")
    p.add_argument("--config", default="config/settings.yaml")
    p.add_argument("--instruments", default="config/instruments.yaml", type=Path)
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--asof", type=datetime.fromisoformat, help="ISO time with timezone")
    p.add_argument("--demo", action="store_true", help="use the built-in synthetic scenario")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p.add_argument(
        "--gex-json", type=Path, help="Deribit snapshot saved by orderflow.tools.gex_snapshot"
    )
    args = p.parse_args()

    settings = load_settings(args.config)
    configure_logging(settings.app.log_level, settings.app.log_json)
    inst = load_offline_instrument(args.instruments, Venue.BINANCE_USDM, args.symbol.upper())
    if args.demo:
        trades: Iterable[Trade] = demo_trades(inst, SessionCalendar.from_settings(settings.session))
    elif args.files:
        files = sorted(args.files)
        trades = (t for f in files for t in load_binance_agg_trades(f, inst.symbol))
    else:
        raise SystemExit("give aggTrades files or --demo")
    if args.asof is not None and args.asof.tzinfo is None:
        raise SystemExit("--asof needs a timezone, e.g. 2026-11-30T06:00:00Z")

    gex = None
    currency = settings.gex.symbols.get(inst.symbol)
    if args.gex_json is not None:
        gex = load_gex_snapshot(args.gex_json, settings)
    elif args.demo and currency:  # synthetic chain, priced near the demo's final price
        now = args.asof or datetime(2026, 12, 15, 4, tzinfo=UTC)
        chain = synthetic_chain(now - timedelta(minutes=5), 99_800, currency)
        gex = compute_gex(currency, chain, Decimal(99_800), now, settings.gex)
    result = run(settings, inst, trades, args.asof, gex)
    if result is None:
        print(
            f"{inst.symbol}: not at or through a {settings.scanner.lookback_sessions} session low"
        )
    else:
        signal = score_setup(result, settings)
        log_decision(signal, settings.scoring.decision_log_path)
        if args.json:
            print(json.dumps({"scan": _jsonable(result), "signal": signal.to_log()}, indent=2))
        else:
            print(render(result))
            print(render_signal(signal))


if __name__ == "__main__":
    main()
