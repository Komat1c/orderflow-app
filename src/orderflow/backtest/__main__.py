"""Run a backtest.

    python -m orderflow.backtest --symbols BTCUSDT,ETHUSDT --start 2026-10-01 --end 2026-11-30 --download
    python -m orderflow.backtest --demo                      # synthetic data, offline (pipeline check)

On GitHub: Actions -> "Backtest" -> Run workflow. The report is committed to reports/.
"""

from __future__ import annotations

import argparse
import itertools
import logging
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from orderflow.backtest import data
from orderflow.backtest.portfolio import simulate_portfolio
from orderflow.backtest.report import write_report
from orderflow.backtest.simulate import Candidate, simulate_symbol, warmup_start
from orderflow.backtest.walkforward import walk_forward
from orderflow.core.config import Settings, load_settings
from orderflow.core.logging_setup import configure_logging
from orderflow.core.models import AssetClass, Instrument, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.runtime.__main__ import load_offline_instruments

log = logging.getLogger("orderflow.backtest")


def resolve_instruments(
    settings: Settings, symbols: list[str], config: Path
) -> dict[str, Instrument]:
    """Exchange metadata from Binance when reachable, else config/instruments.yaml."""
    offline = load_offline_instruments(
        config.resolve().parent / "instruments.yaml", Venue.BINANCE_USDM
    )
    try:
        import asyncio

        from orderflow.adapters.binance import BinanceUSDMAdapter

        d = settings.data
        adapter = BinanceUSDMAdapter(
            d.binance_usdm, d.reconnect, d.http_timeout_s, d.max_buffered_depth_events, symbols
        )
        found = asyncio.run(adapter.load_instruments(symbols))
        return {i.symbol: i for i in found}
    except Exception as exc:  # noqa: BLE001 - offline fallback (Binance blocks some regions)
        log.warning("exchangeInfo unavailable (%s); using config/instruments.yaml", exc)
        out = {}
        for s in symbols:
            if s in offline:
                out[s] = offline[s]
            else:
                log.warning("%s: not in instruments.yaml; tick size will be inferred from data", s)
                out[s] = placeholder(s)
        return out


INFER_TICK = Decimal("1e-18")  # sentinel: marks an instrument whose tick size comes from the data
TICK_SAMPLE = 50_000  # prints inspected to infer a tick size


def placeholder(symbol: str) -> Instrument:
    return Instrument(symbol, Venue.BINANCE_USDM, AssetClass.CRYPTO_PERP, INFER_TICK,
                      Decimal("0.001"), Decimal(5))  # fmt: skip


def infer_tick(trades: Iterator[Trade], inst: Instrument) -> tuple[Instrument, Iterator[Trade]]:
    """Finest decimal step seen in the first prints (exchange ticks are powers of ten for
    almost all USD-M contracts). Returns the instrument and the untouched trade stream."""
    head = list(itertools.islice(trades, TICK_SAMPLE))
    if not head:
        raise SystemExit(f"{inst.symbol}: no data")
    exp = min(int(t.price.normalize().as_tuple().exponent) for t in head)
    tick = Decimal(1).scaleb(min(exp, 0))
    log.info("%s: inferred tick size %s", inst.symbol, tick)
    return replace(inst, tick_size=tick), itertools.chain(head, trades)


def _run_symbol(args: tuple[str, str | None, Instrument, str, str, bool, bool]) -> list[Candidate]:
    config, overrides, inst, first_s, last_s, download, demo = args
    settings = load_settings(config, overrides)
    configure_logging(settings.app.log_level, settings.app.log_json)
    cal = SessionCalendar.from_settings(settings.session)
    first, last = date.fromisoformat(first_s), date.fromisoformat(last_s)
    evaluate_from = cal.session(first).start
    if demo:
        trades = demo_trades(inst, cal, first, last)
    else:
        bt = settings.backtest
        warm = warmup_start(settings, datetime.combine(first, datetime.min.time(), UTC)).date()
        # Raw archives are deleted after caching only when this run downloaded them.
        trades = data.stream_trades(
            Path(bt.data_dir),
            bt.data_url,
            inst,
            warm,
            last,
            bt.compression_ms,
            download,
            keep_raw=not download,
        )
    if inst.tick_size == INFER_TICK:
        inst, trades = infer_tick(iter(trades), inst)
    mirror = 0.0
    if settings.backtest.mirror_short:  # research: shorts at highs via mirrored data
        it = iter(trades)
        first_trade = next(it, None)
        if first_trade is None:
            raise SystemExit(f"{inst.symbol}: no data")
        m = data.mirror_constant(
            first_trade.price, settings.backtest.mirror_multiplier, inst.tick_size
        )
        log.info("%s: SHORT test on mirrored data (M = %s)", inst.symbol, m)
        trades = data.mirror_trades(itertools.chain([first_trade], it), m)
        mirror = float(m)
    return simulate_symbol(settings, inst, trades, evaluate_from, mirror=mirror)


def demo_trades(inst: Instrument, cal: SessionCalendar, first: date, last: date) -> Iterator[Trade]:
    import random

    from orderflow.sim.synthetic import SyntheticConfig, generate, waypoints

    rng = random.Random(3)
    start_day = first - timedelta(days=20)
    pts = []
    base, width = 100_000.0, 1_000.0
    d = start_day
    while d <= last:
        st = cal.session(d).start
        pts += [(st, base), (st + timedelta(hours=5), base + width * rng.uniform(0.5, 1.0))]
        k = rng.random()
        if k < 0.3:  # sweep the range low and recover
            pts += [
                (st + timedelta(hours=10), base - width),
                (st + timedelta(hours=10, minutes=20), base - width * 1.15),
                (st + timedelta(hours=10, minutes=45), base - width * 0.6),
            ]
        elif k < 0.45:  # sweep and keep falling
            pts += [
                (st + timedelta(hours=10), base - width),
                (st + timedelta(hours=14), base - width * 1.8),
            ]
        else:
            pts += [(st + timedelta(hours=12), base - width * rng.uniform(0.6, 0.95))]
        pts += [(st + timedelta(hours=20), base + width * rng.uniform(-0.2, 0.2))]
        d += timedelta(days=1)
    return generate(
        inst,
        cal.session(start_day).start,
        cal.session(last).end,
        waypoints(pts),
        SyntheticConfig(step=timedelta(seconds=20), noise=10.0, seed=5),
    )


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--config", type=Path, default=Path("config/settings.yaml"))
    p.add_argument("--overrides", type=Path)
    p.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    p.add_argument("--start", help="first evaluated day (YYYY-MM-DD); default: --days ago")
    p.add_argument("--end", help="last evaluated day; default: yesterday")
    p.add_argument("--days", type=int, default=60)
    p.add_argument(
        "--download", action="store_true", help="fetch missing files from data.binance.vision"
    )
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--out", type=Path)
    p.add_argument("--demo", action="store_true", help="synthetic data (offline pipeline check)")
    args = p.parse_args()

    settings = load_settings(args.config, args.overrides)
    configure_logging(settings.app.log_level, settings.app.log_json)
    cal = SessionCalendar.from_settings(settings.session)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if args.demo:
        symbols = ["BTCUSDT"]
    last = (
        date.fromisoformat(args.end) if args.end else datetime.now(UTC).date() - timedelta(days=1)
    )
    first = date.fromisoformat(args.start) if args.start else last - timedelta(days=args.days - 1)
    insts = (
        load_offline_instruments(args.config.resolve().parent / "instruments.yaml")
        if args.demo
        else resolve_instruments(settings, symbols, args.config)
    )
    jobs = [
        (
            str(args.config),
            str(args.overrides) if args.overrides else None,
            insts[s],
            first.isoformat(),
            last.isoformat(),
            args.download,
            args.demo,
        )
        for s in symbols
    ]
    if args.jobs > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(_run_symbol, jobs))
    else:
        results = [_run_symbol(j) for j in jobs]
    per_symbol = {s: len(r) for s, r in zip(symbols, results, strict=True)}
    cands = sorted((c for r in results for c in r), key=lambda c: c.signal_ts)
    start_equity = float(settings.account.paper_starting_balance)
    configured = simulate_portfolio(
        cands, settings, cal, settings.scoring.min_score, settings.scoring.min_rr, start_equity
    )
    wf = walk_forward(
        cands, settings, cal, cal.session(first).start, cal.session(last).end, start_equity
    )
    out = args.out or Path("reports") / f"{datetime.now(UTC):%Y%m%d-%H%M}-{'-'.join(symbols)}"
    v = write_report(
        out,
        settings,
        cal,
        symbols,
        first,
        last,
        cands,
        configured,
        wf,
        args.demo,
        per_symbol,
        profile=args.overrides.stem if args.overrides else None,
    )
    print(f"{v.label}: {v.explanation}\nreport: {out / 'README.md'}")


if __name__ == "__main__":
    main()
