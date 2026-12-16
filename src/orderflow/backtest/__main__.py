"""Run a backtest.

    python -m orderflow.backtest --symbols BTCUSDT,ETHUSDT --start 2026-10-01 --end 2026-11-30 --download
    python -m orderflow.backtest --source bybit ...         # Bybit trades (the bot's exchange)
    python -m orderflow.backtest --demo                      # synthetic data, offline (pipeline check)

Long periods are replayed in chunks (``backtest.chunk_days``), each with its own warm-up and
a few extra days so its open trades can close; chunks run in parallel (``--jobs``). On
GitHub the chunks are spread over several machines:

    --print-chunks 2              # JSON list of chunk groups (2 chunks per machine)
    --chunks SYM:first:last,...   # replay these chunks only, save them to --parts-out
    --from-parts DIR              # build the report from saved chunks

On GitHub: Actions -> "Backtest" -> Run workflow. The report is committed to reports/.
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import pickle
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from orderflow.backtest import data
from orderflow.backtest.plain import simplify_dir
from orderflow.backtest.portfolio import (
    AccountSizing,
    fixed_order_sizer,
    simulate_account,
    simulate_portfolio,
)
from orderflow.backtest.report import StrategyRow, write_report, write_summary
from orderflow.backtest.simulate import Candidate, simulate_strategies, warmup_start
from orderflow.backtest.walkforward import walk_forward
from orderflow.core.config import Settings, SizingMode, load_settings
from orderflow.core.logging_setup import configure_logging
from orderflow.core.models import AssetClass, Instrument, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.runtime.__main__ import load_offline_instruments

log = logging.getLogger("orderflow.backtest")


def resolve_instruments(
    settings: Settings, symbols: list[str], config: Path, source: str = data.BINANCE
) -> dict[str, Instrument]:
    """Exchange metadata for the data's exchange. Bybit: config/instruments.yaml, else the
    tick size is inferred from the data. Binance: exchangeInfo when reachable, else
    config/instruments.yaml."""
    if source == data.BYBIT:
        bybit = load_offline_instruments(
            config.resolve().parent / "instruments.yaml", Venue.BYBIT_LINEAR
        )
        return {s: bybit.get(s) or placeholder(s, Venue.BYBIT_LINEAR) for s in symbols}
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


def placeholder(symbol: str, venue: Venue = Venue.BINANCE_USDM) -> Instrument:
    return Instrument(symbol, venue, AssetClass.CRYPTO_PERP, INFER_TICK,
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


def strategy_settings(
    config: str | Path, overrides: str | Path | None, names: list[str] | None
) -> dict[str, Settings]:
    """Settings per strategy. ``None``: one unnamed entry (the classic single run, with the
    lead strategy from the files). Otherwise each named profile is layered on the clean base,
    exactly as the app's strategy arena does; ``["all"]`` = every bundled strategy."""
    if not names:
        return {"": load_settings(config, overrides)}
    from orderflow.runtime.arena import build_profile_settings, discover_strategies

    root = Path(config).resolve().parent.parent
    base = load_settings(config, overrides, apply_strategy=False)
    if names == ["all"]:
        names = discover_strategies(root)
    return {n: build_profile_settings(base, root, n) for n in names}


Coverage = dict[str, int]  # recorded days: iceberg_days, gex_days, days
Stats = dict[str, dict[str, int]]  # per strategy: setups, unfilled (limit entries)


@dataclass(frozen=True)
class Job:
    """One symbol over ``first..last`` (Cairo session dates on which setups are taken)."""

    config: str
    overrides: str | None
    inst: Instrument
    first: str
    last: str
    download: bool
    demo: bool
    names: list[str] | None
    source: str = data.BINANCE
    exit_days: int = 0  # replay this many days past ``last`` so open trades can close
    record_dir: str | None = None  # strategy search: save setups, bars and tick results


@dataclass
class Part:
    """A replayed chunk, as saved between machines."""

    symbol: str
    first: str
    last: str
    inst: Instrument
    results: dict[str, list[Candidate]]
    coverage: Coverage
    stats: Stats = field(default_factory=dict)


def gex_currency_for(settings: Settings, symbol: str) -> str | None:
    """The options currency the app records GEX under for ``symbol`` (as Runtime does)."""
    cur = settings.gex.symbols.get(symbol)
    if cur:
        return cur
    if symbol == "SOLUSDT" and getattr(settings.gex, "include_sol_on_bybit", True):
        return "SOL"
    return None


def _run_symbol(job: Job) -> Part:
    strategies = strategy_settings(job.config, job.overrides, job.names)
    settings = next(iter(strategies.values()))  # data, sessions and analysis are shared
    configure_logging(settings.app.log_level, settings.app.log_json)
    cal = SessionCalendar.from_settings(settings.session)
    first, last = date.fromisoformat(job.first), date.fromisoformat(job.last)
    inst = job.inst
    evaluate_from = cal.session(first).start
    until = cal.session(last).end if job.exit_days else None
    missing: list[date] = []
    if job.demo:
        trades = demo_trades(inst, cal, first, last)
    else:
        bt = settings.backtest
        bybit = job.source == data.BYBIT
        warm = warmup_start(settings, datetime.combine(first, datetime.min.time(), UTC)).date()
        # Raw archives are deleted after caching only when this run downloaded them.
        trades = data.stream_trades(
            Path(bt.bybit_data_dir if bybit else bt.data_dir),
            bt.bybit_data_url if bybit else bt.data_url,
            inst,
            warm,
            last + timedelta(days=job.exit_days),
            bt.compression_ms,
            job.download,
            keep_raw=not job.download,
            source=job.source,
            missing=missing,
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
    rec_root = Path(settings.backtest.recordings_dir)
    recordings = None
    cov: Coverage = {"iceberg_days": 0, "gex_days": 0, "days": (last - first).days + 1}
    if not mirror and not job.demo and rec_root.is_dir():  # recordings are of the real market
        recordings = data.load_recordings(
            rec_root, inst.symbol, gex_currency_for(settings, inst.symbol), first, last
        )
        cov["iceberg_days"], cov["gex_days"] = (
            len(recordings.iceberg_days),
            len(recordings.gex_days),
        )
        log.info("%s: recordings for %d iceberg / %d GEX days", inst.symbol,
                 cov["iceberg_days"], cov["gex_days"])  # fmt: skip
    stats: Stats = {}
    counted = _Counted(trades)
    stream: Iterable[Trade] = counted
    setups = bars = None
    if job.record_dir:
        from orderflow.search.data.record import BarRecorder, SetupRecorder

        setups = SetupRecorder(settings)
        bars = BarRecorder(counted, evaluate_from, inst.tick_size,
                           settings.backtest.record_bar_seconds)  # fmt: skip
        stream = bars
    out = simulate_strategies(
        strategies, inst, stream, evaluate_from, mirror=mirror, recordings=recordings,
        evaluate_until=until, stats=stats, on_scan=setups,
    )  # fmt: skip
    if job.record_dir and setups is not None and bars is not None:
        from orderflow.search.data.record import TICKSIM_COLUMNS, ticksim_rows, write_csv

        d = Path(job.record_dir)
        tag = f"{inst.symbol}-{job.first}"
        setups.write(d / f"setups-{tag}.csv.gz")
        bars.save(d / f"bars-{tag}.npz")
        first_name = next(iter(out))
        write_csv(d / f"ticksim-{tag}.csv.gz", TICKSIM_COLUMNS, ticksim_rows(out[first_name]))
        log.info("%s: recorded %d setups, %d bars", tag, len(setups.rows), len(bars.t))
    cov["prints"] = counted.n
    cov["missing_days"] = sum(first <= d <= last for d in missing)
    return Part(inst.symbol, job.first, job.last, inst, out, cov, stats)


class _Counted:
    """Counts the prints a replay consumed (shown in the report: proof the data loaded)."""

    def __init__(self, it: Iterable[Trade]) -> None:
        self._it = iter(it)
        self.n = 0

    def __iter__(self) -> Iterator[Trade]:
        for t in self._it:
            self.n += 1
            yield t


def chunk_jobs(base: Job, first: date, last: date, chunk_days: int, exit_days: int) -> list[Job]:
    """Split one symbol's period into chunks; every chunk but the last keeps replaying
    ``exit_days`` past its end so its open trades can close (no new setups then)."""
    out = []
    a = first
    while a <= last:
        b = min(last, a + timedelta(days=chunk_days - 1))
        out.append(replace(base, first=a.isoformat(), last=b.isoformat(),
                           exit_days=exit_days if b < last else 0))  # fmt: skip
        a = b + timedelta(days=1)
    return out


def merge_parts(symbols: Sequence[str], parts: Sequence[Part]) -> list[Part]:
    """One Part per symbol (in ``symbols`` order) from its chunks."""
    merged = []
    for sym in symbols:
        mine = sorted((p for p in parts if p.symbol == sym), key=lambda p: p.first)
        if not mine:
            raise SystemExit(f"{sym}: no replayed chunks")
        names = list(mine[0].results)
        results = {n: sorted((c for p in mine for c in p.results[n]), key=lambda c: c.signal_ts)
                   for n in names}  # fmt: skip
        cov: Coverage = {}
        stats: Stats = {}
        for p in mine:
            for k, v in p.coverage.items():
                cov[k] = cov.get(k, 0) + v
            for n, st in p.stats.items():
                acc = stats.setdefault(n, {})
                for k, v in st.items():
                    acc[k] = acc.get(k, 0) + v
        merged.append(Part(sym, mine[0].first, mine[-1].last, mine[0].inst, results, cov, stats))
    return merged


def run_jobs(jobs: Sequence[Job], workers: int) -> list[Part]:
    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(_run_symbol, jobs))
    return [_run_symbol(j) for j in jobs]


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


def parse_account(spec: str | None, settings: Settings) -> tuple[float, AccountSizing | None]:
    """(starting equity, fixed order sizing or None for % risk) for the account simulation."""
    if spec:
        parts = [float(x) for x in spec.split(",")]
        if len(parts) not in (3, 4) or parts[0] <= 0 or not 0 < parts[1] <= parts[2]:
            raise SystemExit("--account must be 'equity,min_usd,max_usd[,lot_cap_usd]'")
        return parts[0], AccountSizing(parts[1], parts[2], parts[3] if len(parts) == 4 else 0.0)
    r = settings.risk
    equity = float(settings.account.paper_starting_balance)
    if r.sizing is SizingMode.FIXED_NOTIONAL:
        return equity, AccountSizing(
            r.fixed_notional_min_usd, r.fixed_notional_max_usd, r.fixed_notional_lot_cap_usd
        )
    return equity, None


def run_many(
    args: argparse.Namespace, settings: Settings, cal: SessionCalendar, symbols: list[str],
    first: date, last: date, parts: list[Part], names: list[str], source: str,
) -> None:  # fmt: skip
    """One replay, many strategies: a full report per strategy, a ranking summary and the
    whole account as the bot would trade it."""
    strategies = strategy_settings(args.config, args.overrides, names)
    insts = {p.symbol: p.inst for p in parts}
    coverage = {p.symbol: p.coverage for p in parts}
    out = args.out or Path("reports") / (
        f"{datetime.now(UTC):%Y%m%d-%H%M}-{'-'.join(symbols)}-"
        + ("all" if names == ["all"] else "multi")
    )
    rows: list[StrategyRow] = []
    per: dict[str, list[Candidate]] = {}
    for name, st in strategies.items():
        cands = sorted((c for p in parts for c in p.results[name]), key=lambda c: c.signal_ts)
        per[name] = cands
        start_equity = float(st.account.paper_starting_balance)
        configured = simulate_portfolio(
            cands, st, cal, st.scoring.min_score, st.scoring.min_rr, start_equity
        )
        wf = walk_forward(
            cands, st, cal, cal.session(first).start, cal.session(last).end, start_equity
        )
        per_symbol = {p.symbol: len(p.results[name]) for p in parts}
        v = write_report(
            out / name, st, cal, symbols, first, last, cands, configured, wf, args.demo,
            per_symbol, profile=name, coverage=coverage, source=source,
            unfilled=_unfilled(parts, name),
        )  # fmt: skip
        rows.append(StrategyRow(name, v, [t.candidate.r for t in wf.oos_taken]))
    base = load_settings(args.config, args.overrides, apply_strategy=False)
    equity, sizing = parse_account(args.account, base)
    account = None
    if not base.backtest.mirror_short:  # the bot itself only trades longs
        bybit = load_offline_instruments(
            args.config.resolve().parent / "instruments.yaml", Venue.BYBIT_LINEAR
        )
        lots = {
            s: (float((bybit.get(s) or insts[s]).lot_size),
                float((bybit.get(s) or insts[s]).min_notional))
            for s in symbols
        }  # fmt: skip
        sizer_for = (
            (lambda ms: fixed_order_sizer(sizing, lots, ms, base.execution.max_leverage))
            if sizing is not None
            else None
        )
        account = simulate_account(per, strategies, base, cal, equity, sizer_for)
    headline = write_summary(
        out, base, cal, symbols, first, last, rows, account, sizing, args.demo,
        account_lots_from="Bybit" if account is not None else "", source=source,
    )  # fmt: skip
    if args.reconcile:
        from orderflow.backtest.reconcile import write_reconcile

        write_reconcile(
            out, Path(args.reconcile), per, account, cal, insts,
            {n: (st.scoring.min_score, st.scoring.min_rr) for n, st in strategies.items()},
        )  # fmt: skip
    simplify_dir(out)
    print(f"{headline}\nreport: {out / 'README.md'}")


def _unfilled(parts: Sequence[Part], name: str) -> tuple[int, int]:
    """(limit entries never filled, setups) over every symbol, for one strategy."""
    st = [p.stats.get(name, {}) for p in parts]
    return sum(x.get("unfilled", 0) for x in st), sum(x.get("setups", 0) for x in st)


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
    p.add_argument("--download", action="store_true", help="fetch missing daily trade files")
    p.add_argument(
        "--source", choices=data.SOURCES,
        help="trade data: binance (default from settings) or bybit (the bot's exchange)",
    )  # fmt: skip
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--out", type=Path)
    p.add_argument("--demo", action="store_true", help="synthetic data (offline pipeline check)")
    p.add_argument(
        "--strategies",
        help="'all' or a comma list of strategy profiles: one replay, every strategy scored "
        "on it, a report each plus a summary and the account as the bot would trade it",
    )
    p.add_argument(
        "--account",
        help="for the account simulation: 'equity,min_usd,max_usd[,lot_cap_usd]' fixed order "
        "value per trade (as set in the app); default: from the settings files",
    )
    p.add_argument("--print-chunks", type=int, metavar="N",
                   help="print the chunks as a JSON list of groups of N, then exit")  # fmt: skip
    p.add_argument("--chunks", help="replay only these chunks (SYMBOL:first:last,...)")
    p.add_argument("--parts-out", type=Path, help="save replayed chunks here (with --chunks)")
    p.add_argument("--from-parts", type=Path, help="build the report from saved chunks")
    p.add_argument("--reconcile", help="the app's demo trades (JSON): compare trade by trade")
    p.add_argument(
        "--record-dir", type=Path,
        help="strategy search: record every setup, the price path and tick results here",
    )  # fmt: skip
    p.add_argument(
        "--instruments", type=Path,
        help="JSON {symbol: {tick_size, lot_size, min_notional}} (e.g. from the app)",
    )  # fmt: skip
    args = p.parse_args()
    names = [n.strip() for n in (args.strategies or "").split(",") if n.strip()] or None

    settings = load_settings(args.config, args.overrides)
    configure_logging(settings.app.log_level, settings.app.log_json)
    source = args.source or settings.backtest.data_source.value
    cal = SessionCalendar.from_settings(settings.session)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if args.demo:
        symbols = ["BTCUSDT"]
    last = (
        date.fromisoformat(args.end) if args.end else datetime.now(UTC).date() - timedelta(days=1)
    )
    first = date.fromisoformat(args.start) if args.start else last - timedelta(days=args.days - 1)

    if args.from_parts:
        parts = [pickle.loads(f.read_bytes()) for f in sorted(args.from_parts.rglob("*.pkl"))]
    else:
        insts = (
            load_offline_instruments(args.config.resolve().parent / "instruments.yaml")
            if args.demo
            else resolve_instruments(settings, symbols, args.config, source)
        )
        if args.instruments:
            insts.update(_instruments_json(args.instruments, source))
        bt = settings.backtest
        jobs = [
            j
            for s in symbols
            for j in chunk_jobs(
                Job(
                    str(args.config),
                    str(args.overrides) if args.overrides else None,
                    insts[s],
                    first.isoformat(),
                    last.isoformat(),
                    args.download,
                    args.demo,
                    names,
                    source,
                    record_dir=str(args.record_dir) if args.record_dir else None,
                ),
                # never chunked: synthetic data depends on its date range, and a mirrored
                # (short) test takes its mirror constant from the first price of the run
                first,
                last,
                (last - first).days + 1 if args.demo or bt.mirror_short else bt.chunk_days,
                bt.chunk_exit_days,
            )
        ]
        if args.print_chunks:
            n = max(1, args.print_chunks)
            specs = [f"{j.inst.symbol}:{j.first}:{j.last}" for j in jobs]
            print(json.dumps([",".join(specs[i : i + n]) for i in range(0, len(specs), n)]))
            return
        if args.chunks:
            want = {c.strip() for c in args.chunks.split(",") if c.strip()}
            jobs = [j for j in jobs if f"{j.inst.symbol}:{j.first}:{j.last}" in want]
            if len(jobs) != len(want):
                raise SystemExit(f"unknown chunks in {sorted(want)}")
        parts = run_jobs(jobs, args.jobs)
        if args.parts_out:
            args.parts_out.mkdir(parents=True, exist_ok=True)
            for part in parts:
                (args.parts_out / f"{part.symbol}-{part.first}.pkl").write_bytes(pickle.dumps(part))
            print(f"saved {len(parts)} chunk(s) to {args.parts_out}")
            return
    merged = merge_parts(symbols, parts)
    if names:
        run_many(args, settings, cal, symbols, first, last, merged, names, source)
        return
    if args.reconcile:
        raise SystemExit("--reconcile needs --strategies (the strategies the bot ran)")
    per_symbol = {m.symbol: len(m.results[""]) for m in merged}
    cands = sorted((c for m in merged for c in m.results[""]), key=lambda c: c.signal_ts)
    start_equity = float(settings.account.paper_starting_balance)
    configured = simulate_portfolio(
        cands, settings, cal, settings.scoring.min_score, settings.scoring.min_rr, start_equity
    )
    wf = walk_forward(
        cands, settings, cal, cal.session(first).start, cal.session(last).end, start_equity
    )
    out = args.out or Path("reports") / f"{datetime.now(UTC):%Y%m%d-%H%M}-{'-'.join(symbols)}"
    v = write_report(
        out, settings, cal, symbols, first, last, cands, configured, wf, args.demo, per_symbol,
        profile=args.overrides.stem if args.overrides else None,
        coverage={m.symbol: m.coverage for m in merged}, source=source,
        unfilled=_unfilled(merged, ""),
    )  # fmt: skip
    simplify_dir(out)
    print(f"{v.label}: {v.explanation}\nreport: {out / 'README.md'}")


def _instruments_json(path: Path, source: str) -> dict[str, Instrument]:
    venue = Venue.BYBIT_LINEAR if source == data.BYBIT else Venue.BINANCE_USDM
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        sym: Instrument(
            sym,
            venue,
            AssetClass.CRYPTO_PERP,
            Decimal(str(m["tick_size"])),
            Decimal(str(m.get("lot_size", "0.001"))),
            Decimal(str(m.get("min_notional", "5"))),
        )
        for sym, m in raw.items()
        if m.get("tick_size")
    }


if __name__ == "__main__":
    main()
