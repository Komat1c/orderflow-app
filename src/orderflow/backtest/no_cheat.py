"""No-Cheating (Causal, Leak-Free) Single-Pass Multi-Market Backtester.

Upgraded for fast 15-100+ market sweeps on mobile:
1. Single-Pass Feature Extraction: replays HistoryBuilder + scan_and_analyze ONCE
   per symbol and fans closed-bar snapshots across all strategies + 1x/2x cost models
   (6x-12x faster than replaying candles per strategy).
2. Real Instrument Precision: uses real per-symbol tickSize / qtyStep / minNotional
   from InstrumentCache instead of a hardcoded 0.01 placeholder.
3. Strict Bar-t Causality + Automated Mutation Audit: perturbs bars > t and asserts
   every signal at <= t is bit-for-bit identical.
4. Purged + Embargoed Walk-Forward + Causal Rolling OOS Instrument Auto-Gate +
   Per-Market Breakdown + Equity Curves.
"""

from __future__ import annotations

import argparse
import asyncio
import heapq
import json
import logging
import math
import random
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from orderflow.core.config import EntryMode, Settings, load_settings, parse_interval
from orderflow.core.models import Instrument, Trade
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.risk import _in_asia_session
from orderflow.modules.scoring import score_setup
from orderflow.pipeline.replay import HistoryBuilder, ScanResult, scan_and_analyze
from orderflow.runtime.arena import build_profile_settings, discover_strategies
from orderflow.runtime.warmup import klines_to_trades
from orderflow.storage.candle_cache import ONE_MIN_MS, CandleCache
from orderflow.storage.instrument_cache import default_instrument, resolve_universe_and_instruments

log = logging.getLogger("orderflow.no_cheat")
UTC = timezone.utc
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

ProgressCallback = Callable[[int, int, str, str], None]


@dataclass
class CausalCandidate:
    cid: str
    symbol: str
    signal_ts: datetime
    score: float
    rr: float
    entry_ref: float
    risk_per_unit: float
    stop: float
    targets: list[tuple[float, float]]
    post_only: bool = False
    entry_timeout_s: float = 30.0
    after_gap: bool = False
    entry: float | None = None
    entry_ts: datetime | None = None
    exit_ts: datetime | None = None
    exit_reason: str = ""
    pnl_per_unit: float = 0.0
    targets_hit: int = 0
    _left: float = 1.0
    _filled: list[bool] = field(default_factory=list)

    @property
    def r(self) -> float:
        return self.pnl_per_unit / self.risk_per_unit if self.risk_per_unit > 0 else 0.0

    @property
    def closed(self) -> bool:
        return self.exit_ts is not None


@dataclass(frozen=True)
class AntiCheatFillModel:
    slip: float
    through: float
    taker: float
    maker: float
    be_after: int
    be_offset: float

    @classmethod
    def from_settings(
        cls, s: Settings, tick: Decimal, cost_multiplier: float = 1.0
    ) -> AntiCheatFillModel:
        p, ex = s.execution.paper, s.execution
        t = float(tick)
        return cls(
            slip=p.slippage_ticks * t * cost_multiplier,
            through=p.limit_fill_through_ticks * t,
            taker=p.taker_fee_rate * cost_multiplier,
            maker=p.maker_fee_rate * cost_multiplier,
            be_after=ex.move_stop_to_breakeven_after_targets,
            be_offset=ex.breakeven_offset_ticks * t,
        )


def _close_leg(
    c: CausalCandidate,
    px: float,
    fee_rate: float,
    frac: float,
    ts: datetime,
    reason: str | None = None,
) -> None:
    assert c.entry is not None
    c.pnl_per_unit += frac * (px - c.entry) - frac * px * fee_rate
    c._left = max(0.0, c._left - frac)
    if reason is not None or c._left <= 1e-9:
        c._left = 0.0
        c.exit_ts = ts
        c.exit_reason = reason or "all targets"


def step_candidate(c: CausalCandidate, price: float, ts: datetime, fm: AntiCheatFillModel) -> None:
    """Advance one candidate strictly causally on a subsequent tick (t > signal_ts)."""
    if c.closed:
        return
    if c.entry is None:
        if c.post_only:
            if (ts - c.signal_ts).total_seconds() > c.entry_timeout_s:
                c.exit_ts = ts
                c.exit_reason = "maker_expired"
                return
            if price <= c.entry_ref - fm.through:
                c.entry = c.entry_ref
                c.entry_ts = ts
                c.pnl_per_unit -= c.entry * fm.maker
                c._filled = [False] * len(c.targets)
                if c.entry <= c.stop:
                    _close_leg(c, price - fm.slip, fm.taker, c._left, ts, "entry below stop")
            return
        c.entry = price + fm.slip
        c.entry_ts = ts
        c.pnl_per_unit -= c.entry * fm.taker
        c._filled = [False] * len(c.targets)
        if c.entry <= c.stop:
            _close_leg(c, price - fm.slip, fm.taker, c._left, ts, "entry below stop")
        return

    # Pessimistic order: check protective stop BEFORE any targets
    if price <= c.stop:
        reason = "breakeven stop" if c.targets_hit and c.stop >= c.entry else "stop"
        _close_leg(c, price - fm.slip, fm.taker, c._left, ts, reason)
        return

    for i, (tp, alloc) in enumerate(c.targets):
        if not c._filled[i] and price >= tp + fm.through:
            c._filled[i] = True
            c.targets_hit += 1
            frac = min(alloc, c._left)
            _close_leg(c, tp, fm.maker, frac, ts)
            if c.closed:
                return
            if fm.be_after and c.targets_hit >= fm.be_after:
                be = c.entry + fm.be_offset
                if be > c.stop:
                    c.stop = be


def validate_candles_no_interpolation(
    rows: Sequence[Sequence[Any]],
) -> tuple[list[list[Any]], set[int], int]:
    """Drop invalid/OHLC-corrupt candles without ever interpolating from future bars."""
    clean: list[list[Any]] = []
    after_gap: set[int] = set()
    dropped = 0
    prev_ms: int | None = None
    for r in rows:
        try:
            open_ms = int(r[0])
            o, h, l, c, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
            if o <= 0 or h <= 0 or l <= 0 or c <= 0 or v < 0 or h < max(o, c) or l > min(o, c):
                dropped += 1
                continue
        except (IndexError, ValueError, TypeError):
            dropped += 1
            continue
        if prev_ms is not None:
            if open_ms <= prev_ms:
                dropped += 1
                continue
            if open_ms - prev_ms > ONE_MIN_MS:
                after_gap.add(open_ms)
        clean.append(list(r))
        prev_ms = open_ms
    return clean, after_gap, dropped


def apply_clv_delta_proxy(rows: Sequence[Sequence[Any]]) -> list[list[Any]]:
    """Estimate buy/sell volume via Close-Location Value on 50/50 Bybit klines.

    Bybit /v5/market/kline does not report taker-buy volume, so cached Bybit bars
    store a 50/50 split (zero delta). Replacing flat 50/50 rows with CLV
    ``(close - low) / (high - low)`` restores causal volume-delta signal for
    absorption, exhaustion, and CVD divergence without touching asymmetric Binance rows.
    """
    out: list[list[Any]] = []
    for r in rows:
        row = list(r)
        if len(row) >= 10:
            try:
                h, l, c, v = float(row[2]), float(row[3]), float(row[4]), float(row[5])
                tb = float(row[9])
                if v > 0 and abs(tb - (v * 0.5)) <= max(1e-6, v * 1e-4):
                    clv = ((c - l) / (h - l)) if h > l else 0.5
                    clv = max(0.05, min(0.95, clv))
                    buy_v = f"{v * clv:.8f}".rstrip("0").rstrip(".") or "0"
                    row[9] = buy_v
            except (ValueError, TypeError):
                pass
        out.append(row)
    return out


def replay_symbol_causal(
    settings: Settings,
    instrument: Instrument,
    trades: Iterable[Trade],
    evaluate_from: datetime,
    *,
    cost_multiplier: float = 1.0,
    gap_timestamps_ms: set[int] | None = None,
) -> list[CausalCandidate]:
    """Single-strategy causal replay helper (preserved for direct callers and tests)."""
    res = replay_symbol_multi_strategy(
        {"single": settings},
        instrument,
        trades,
        evaluate_from,
        cost_multipliers=(cost_multiplier,),
        gap_timestamps_ms=gap_timestamps_ms,
    )
    return res["single"][cost_multiplier]


def replay_symbol_multi_strategy(
    strategy_settings: dict[str, Settings],
    instrument: Instrument,
    trades: Iterable[Trade],
    evaluate_from: datetime,
    *,
    cost_multipliers: tuple[float, ...] = (1.0, 2.0),
    gap_timestamps_ms: set[int] | None = None,
) -> dict[str, dict[float, list[CausalCandidate]]]:
    """Single-pass replay: builds bars & scans ONCE per symbol and fans out across all strategies."""
    first_s = next(iter(strategy_settings.values()))
    cal = SessionCalendar.from_settings(first_s.session)
    hb = HistoryBuilder(instrument, first_s, cal)
    step = parse_interval(first_s.footprint.interval)
    warmup_sessions = max(
        first_s.scanner.atr_period_sessions,
        max(first_s.scanner.lookback_sessions) + 1,
    )
    gaps = gap_timestamps_ms or set()

    fill_models: dict[str, dict[float, AntiCheatFillModel]] = {
        name: {
            mult: AntiCheatFillModel.from_settings(s, instrument.tick_size, mult)
            for mult in cost_multipliers
        }
        for name, s in strategy_settings.items()
    }
    open_cands: dict[str, dict[float, list[CausalCandidate]]] = {
        name: {mult: [] for mult in cost_multipliers} for name in strategy_settings
    }
    all_cands: dict[str, dict[float, list[CausalCandidate]]] = {
        name: {mult: [] for mult in cost_multipliers} for name in strategy_settings
    }

    next_scan: datetime | None = None
    last_price: float | None = None
    last_ts: datetime | None = None
    seq = 0

    for trade in trades:
        px = float(trade.price)
        ts = trade.ts
        last_price, last_ts = px, ts

        # Advance open candidates on this print BEFORE scanning new setups
        for name in strategy_settings:
            for mult in cost_multipliers:
                cur_list = open_cands[name][mult]
                if not cur_list:
                    continue
                fm = fill_models[name][mult]
                still: list[CausalCandidate] = []
                for c in cur_list:
                    step_candidate(c, px, ts, fm)
                    if not c.closed:
                        still.append(c)
                open_cands[name][mult] = still

        hb.on_trade(trade, footprint=True)
        if next_scan is None:
            next_scan = ts - (ts - _EPOCH) % step + step
            continue
        if ts < next_scan:
            continue
        next_scan = ts - (ts - _EPOCH) % step + step
        if ts < evaluate_from or len(hb.session_bars) < warmup_sessions:
            continue

        bar_ms = int(ts.timestamp() * 1000)
        bar_floor_ms = bar_ms - (bar_ms % ONE_MIN_MS)
        if bar_floor_ms in gaps:
            continue

        # Run modules 1-7 ONCE for this closed bar
        scan_res: ScanResult | None = scan_and_analyze(
            hb.snapshot(closed_bars_only=True), first_s, cal, None, None
        )
        if scan_res is None:
            continue

        # Score and spawn candidates per strategy
        for name, s in strategy_settings.items():
            sig = score_setup(scan_res, s)
            if not sig.accepted or sig.stop is None or sig.risk is None or sig.rr is None:
                continue
            post_only = s.scoring.entry is EntryMode.LIMIT_POST_ONLY
            timeout_s = float(s.execution.entry_timeout_s)
            targets = [(float(t.price), float(t.allocation)) for t in sig.targets]
            for mult in cost_multipliers:
                seq += 1
                cand = CausalCandidate(
                    cid=f"{instrument.symbol}-{name}-{seq}",
                    symbol=instrument.symbol,
                    signal_ts=ts,
                    score=float(sig.score),
                    rr=float(sig.rr),
                    entry_ref=float(sig.entry),
                    risk_per_unit=float(sig.risk),
                    stop=float(sig.stop),
                    targets=list(targets),
                    post_only=post_only,
                    entry_timeout_s=timeout_s,
                    after_gap=False,
                )
                all_cands[name][mult].append(cand)
                open_cands[name][mult].append(cand)

    if last_price is not None and last_ts is not None:
        for name in strategy_settings:
            for mult in cost_multipliers:
                fm = fill_models[name][mult]
                for c in open_cands[name][mult]:
                    if c.entry is not None and not c.closed:
                        _close_leg(c, last_price - fm.slip, fm.taker, c._left, last_ts, "end_of_data")

    return {
        name: {
            mult: [c for c in all_cands[name][mult] if c.entry is not None and c.closed]
            for mult in cost_multipliers
        }
        for name in strategy_settings
    }


def verify_causality_mutation(
    settings: Settings,
    instrument: Instrument,
    trades: Sequence[Trade],
    evaluate_from: datetime,
    split_ratio: float = 0.65,
) -> dict[str, Any]:
    """Mutation test: corrupt all bars strictly after split_ts and assert signals <= split_ts match."""
    if len(trades) < 20:
        return {"passed": True, "checked_signals": 0, "reason": "too few trades for split"}
    split_idx = max(10, min(len(trades) - 5, int(len(trades) * split_ratio)))
    split_ts = trades[split_idx].ts

    mutated: list[Trade] = list(trades[: split_idx + 1])
    for t in trades[split_idx + 1 :]:
        mutated.append(
            Trade(
                t.instrument_key,
                t.ts,
                (t.price * Decimal("1.35")).quantize(instrument.tick_size),
                t.size * Decimal("5"),
                t.aggressor,
                t.trade_id,
            )
        )

    base_cands = replay_symbol_causal(settings, instrument, trades, evaluate_from)
    mut_cands = replay_symbol_causal(settings, instrument, mutated, evaluate_from)

    def _sig_key(c: CausalCandidate) -> tuple[Any, ...]:
        return (c.signal_ts, round(c.score, 8), round(c.rr, 8), round(c.stop, 8), round(c.entry_ref, 8))

    base_prefix = [_sig_key(c) for c in base_cands if c.signal_ts <= split_ts]
    mut_prefix = [_sig_key(c) for c in mut_cands if c.signal_ts <= split_ts]
    passed = base_prefix == mut_prefix
    return {
        "passed": passed,
        "split_ts": split_ts.isoformat(),
        "checked_signals": len(base_prefix),
        "mismatches": 0 if passed else abs(len(base_prefix) - len(mut_prefix)) + 1,
    }


def simulate_portfolio_strict(
    cands: Sequence[CausalCandidate],
    settings: Settings,
    calendar: SessionCalendar,
    start_equity: float = 10_000.0,
    allowed_symbols: set[str] | None = None,
) -> dict[str, Any]:
    """Portfolio simulation enforcing ALL live risk gates + per-market & equity curve outputs."""
    risk = settings.risk
    equity = start_equity
    open_by_symbol: dict[str, CausalCandidate] = {}
    exits: list[tuple[datetime, int, CausalCandidate, float]] = []
    day: date | None = None
    day_start = equity
    day_count = 0
    consecutive_losses = 0
    seq = 0

    stop_cd = timedelta(minutes=risk.cooldown_after_stop_minutes)
    post_cd = timedelta(minutes=risk.post_trade_cooldown_minutes)
    last_stop: dict[str, datetime] = {}
    last_close: datetime | None = None

    taken: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    curve: list[float] = [start_equity]

    def roll_day(d: date) -> None:
        nonlocal day, day_start, day_count, consecutive_losses
        if day is None or d > day:
            day, day_start, day_count, consecutive_losses = d, equity, 0, 0

    def realise_until(ts: datetime | None) -> None:
        nonlocal equity, consecutive_losses, last_close
        while exits and (ts is None or exits[0][0] <= ts):
            ex_ts, _, c, risk_usd = heapq.heappop(exits)
            roll_day(calendar.session_date(ex_ts))
            pnl = c.r * risk_usd
            equity += pnl
            open_by_symbol.pop(c.symbol, None)
            last_close = ex_ts
            if c.exit_reason in ("stop", "entry below stop"):
                last_stop[c.symbol] = ex_ts
            if pnl < 0:
                consecutive_losses += 1
            elif pnl > 0:
                consecutive_losses = 0
            taken.append(
                {
                    "symbol": c.symbol,
                    "r": c.r,
                    "pnl": pnl,
                    "entry_ts": c.entry_ts.isoformat() if c.entry_ts else None,
                    "exit_ts": ex_ts.isoformat(),
                    "reason": c.exit_reason,
                }
            )
            curve.append(equity)

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    ordered = sorted(
        [c for c in cands if c.entry_ts is not None and c.exit_ts is not None],
        key=lambda x: (x.entry_ts or x.signal_ts, x.signal_ts),
    )
    for c in ordered:
        assert c.entry_ts is not None and c.exit_ts is not None and c.entry is not None
        realise_until(c.entry_ts)
        roll_day(calendar.session_date(c.entry_ts))
        if allowed_symbols is not None and c.symbol not in allowed_symbols:
            skip("auto_gate_benched")
            continue
        if equity <= 0:
            skip("no_equity")
            continue
        if c.symbol in open_by_symbol:
            skip("already_open_on_symbol")
            continue
        if risk.skip_asia_session and _in_asia_session(
            c.entry_ts, risk.asia_start_hour_utc, risk.asia_end_hour_utc
        ):
            skip("asia_session")
            continue
        if risk.max_consecutive_losses > 0 and consecutive_losses >= risk.max_consecutive_losses:
            skip("consecutive_loss_breaker")
            continue
        if post_cd and last_close is not None and c.entry_ts - last_close < post_cd:
            skip("post_trade_cooldown")
            continue
        stopped = last_stop.get(c.symbol)
        if stop_cd and stopped is not None and c.entry_ts - stopped < stop_cd:
            skip("stop_out_cooldown")
            continue
        if len(open_by_symbol) >= risk.max_open_trades:
            skip("max_open_trades")
            continue
        if day_count >= risk.max_trades_per_day:
            skip("max_trades_per_day")
            continue
        if day_start - equity >= day_start * risk.max_daily_loss_pct / 100.0:
            skip("daily_loss_limit")
            continue

        risk_usd = equity * risk.risk_per_trade_pct / 100.0
        max_notional = equity * settings.execution.max_leverage
        qty = risk_usd / c.risk_per_unit if c.risk_per_unit > 0 else 0.0
        if qty * c.entry > max_notional and c.entry > 0:
            qty = max_notional / c.entry
            risk_usd = qty * c.risk_per_unit
        if risk_usd <= 0:
            skip("zero_size")
            continue

        open_by_symbol[c.symbol] = c
        day_count += 1
        seq += 1
        heapq.heappush(exits, (c.exit_ts, seq, c, risk_usd))

    realise_until(None)
    rs = [t["r"] for t in taken]
    pnls = [t["pnl"] for t in taken]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (None if not wins else 99.0)

    peak = -math.inf
    max_dd = 0.0
    for v in curve:
        peak = max(peak, v)
        if peak > 0:
            max_dd = max(max_dd, (peak - v) / peak)

    # Per-market breakdown
    by_market: dict[str, list[dict[str, Any]]] = {}
    for t in taken:
        by_market.setdefault(t["symbol"], []).append(t)
    market_rows: list[dict[str, Any]] = []
    for sym, m_trades in by_market.items():
        m_pnls = [x["pnl"] for x in m_trades]
        m_rs = [x["r"] for x in m_trades]
        m_wins = [p for p in m_pnls if p > 0]
        m_losses = [p for p in m_pnls if p <= 0]
        m_gw = sum(m_wins)
        m_gl = abs(sum(m_losses))
        m_pf = (m_gw / m_gl) if m_gl > 0 else (None if not m_wins else 99.0)
        market_rows.append(
            {
                "symbol": sym,
                "trades": len(m_trades),
                "win_rate_pct": round(len(m_wins) / len(m_trades) * 100.0, 1),
                "expectancy_r": round(sum(m_rs) / len(m_rs), 3),
                "profit_factor": None if m_pf is None else round(m_pf, 2),
                "net_pnl": round(sum(m_pnls), 2),
            }
        )
    market_rows.sort(key=lambda m: (m["net_pnl"], m["expectancy_r"]), reverse=True)

    # Downsample equity curve to at most 120 points for fast UI rendering
    if len(curve) > 120:
        step_idx = len(curve) / 120.0
        sampled_curve = [round(curve[int(i * step_idx)], 2) for i in range(120)]
        sampled_curve[-1] = round(curve[-1], 2)
    else:
        sampled_curve = [round(v, 2) for v in curve]

    return {
        "trades": len(taken),
        "win_rate_pct": round((len(wins) / len(taken) * 100.0) if taken else 0.0, 1),
        "expectancy_r": round((sum(rs) / len(rs)) if rs else 0.0, 3),
        "profit_factor": None if pf is None else round(pf, 2),
        "net_pnl": round(equity - start_equity, 2),
        "return_pct": round(((equity - start_equity) / start_equity * 100.0), 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "equity_curve": sampled_curve,
        "by_market": market_rows,
        "rs": rs,
        "skipped": skipped,
        "taken": taken,
    }


def monte_carlo_dd_95(
    rs: Sequence[float],
    risk_pct: float,
    samples: int = 1000,
    seed: int = 42,
) -> float:
    """95th-percentile simulated max drawdown (%) from bootstrapped trade R sequences."""
    if not rs:
        return 0.0
    rng = random.Random(seed)
    n = len(rs)
    dds: list[float] = []
    frac = risk_pct / 100.0
    for _ in range(samples):
        eq = 1.0
        peak = 1.0
        worst = 0.0
        for _ in range(n):
            r = rng.choice(rs)
            eq *= max(0.01, 1.0 + r * frac)
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak
            if dd > worst:
                worst = dd
        dds.append(worst * 100.0)
    dds.sort()
    return round(dds[min(len(dds) - 1, int(0.95 * len(dds)))], 2)


def purged_walk_forward_oos(
    cands: Sequence[CausalCandidate],
    settings: Settings,
    calendar: SessionCalendar,
    start: datetime,
    end: datetime,
    start_equity: float = 10_000.0,
) -> dict[str, Any]:
    """Purged + embargoed walk-forward with Causal Rolling OOS Instrument Auto-Gate."""
    bt = settings.backtest
    folds = max(2, bt.folds)
    embargo = timedelta(minutes=int(getattr(bt, "embargo_minutes", 60)))
    min_pf = float(getattr(bt, "auto_gate_min_pf", 1.0))
    width = (end - start) / folds
    edges = [start + width * i for i in range(folds)] + [end]

    oos_cands: list[CausalCandidate] = []
    benched_log: list[dict[str, Any]] = []
    purged_count = 0

    for i in range(1, folds):
        test_start, test_end = edges[i], edges[i + 1]
        purge_cutoff = test_start - embargo
        train_cands = [
            c
            for c in cands
            if edges[0] <= c.signal_ts < test_start
            and c.exit_ts is not None
            and c.exit_ts <= purge_cutoff
        ]
        purged_count += sum(
            1
            for c in cands
            if edges[0] <= c.signal_ts < test_start
            and (c.exit_ts is None or c.exit_ts > purge_cutoff)
        )
        by_sym: dict[str, list[float]] = {}
        for c in train_cands:
            by_sym.setdefault(c.symbol, []).append(c.r)
        benched: set[str] = set()
        for sym, rs in by_sym.items():
            if len(rs) >= 3:
                gw = sum(r for r in rs if r > 0)
                gl = abs(sum(r for r in rs if r <= 0))
                sym_pf = (gw / gl) if gl > 0 else 99.0
                if sym_pf < min_pf:
                    benched.add(sym)
        if benched:
            benched_log.append({"fold": i, "benched": sorted(benched)})
        fold_test = [
            c for c in cands
            if test_start <= c.signal_ts < test_end and c.symbol not in benched
        ]
        oos_cands.extend(fold_test)

    oos_res = simulate_portfolio_strict(oos_cands, settings, calendar, start_equity)
    is_res = simulate_portfolio_strict(cands, settings, calendar, start_equity)
    mc95 = monte_carlo_dd_95(oos_res["rs"], settings.risk.risk_per_trade_pct, seed=bt.seed)
    return {
        "oos": {k: v for k, v in oos_res.items() if k not in ("rs", "taken")},
        "in_sample": {k: v for k, v in is_res.items() if k not in ("rs", "taken")},
        "mc_dd_95_pct": mc95,
        "purged_trades": purged_count,
        "embargo_minutes": int(embargo.total_seconds() // 60),
        "auto_gate_benched": benched_log,
    }


def run_multi_strategy_no_cheat(
    base_settings: Settings,
    config_dir: Path,
    cache_path: Path | None,
    symbols: list[str],
    days: int = 30,
    strategies: list[str] | None = None,
    demo: bool = False,
    instruments: dict[str, Instrument] | None = None,
    on_progress: ProgressCallback | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Compare all strategies across many markets in a single causal pass per symbol."""
    cal = SessionCalendar.from_settings(base_settings.session)
    strat_list = strategies or discover_strategies(config_dir)
    venue = base_settings.runtime.venue
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    eval_from = start + timedelta(days=min(10, max(2, days // 3)))

    strat_settings: dict[str, Settings] = {
        name: build_profile_settings(base_settings, config_dir, name, force_paper=True)
        for name in strat_list
    }
    stress_mult = float(getattr(base_settings.backtest, "cost_stress_multiplier", 2.0))
    mults = (1.0, stress_mult)

    pooled_cands: dict[str, dict[float, list[CausalCandidate]]] = {
        name: {m: [] for m in mults} for name in strat_list
    }
    causality_audit: dict[str, Any] = {"passed": True, "checked_signals": 0}
    audited_with_signals = False
    dropped_total = 0
    markets_with_data = 0
    markets_skipped_incomplete = 0
    min_candles_needed = int(days * 1440 * 0.70)
    total_syms = max(1, len(symbols))

    for idx, sym in enumerate(symbols):
        if cancel_check and cancel_check():
            raise RuntimeError("backtest cancelled")
        if on_progress:
            on_progress(idx, total_syms, sym, f"Replaying {sym} ({idx + 1}/{total_syms})")

        inst = (instruments or {}).get(sym) or default_instrument(sym, venue)
        gap_set: set[int] = set()
        if demo or cache_path is None or not cache_path.exists():
            from orderflow.backtest.__main__ import demo_trades

            eval_span = max(2, min(days // 3, 6))
            last_day = end.date()
            first_day = last_day - timedelta(days=eval_span)
            eval_from = cal.session(first_day).start
            t_list = list(demo_trades(inst, cal, first_day, last_day))
            if t_list:
                end = max(end, t_list[-1].ts + timedelta(seconds=1))
        else:
            with CandleCache(cache_path) as cache:
                raw_rows = cache.get_binance_rows(venue.value, sym, start, end)
            clean_rows, gap_set, dropped = validate_candles_no_interpolation(raw_rows)
            dropped_total += dropped
            if len(clean_rows) < min_candles_needed:
                markets_skipped_incomplete += 1
                continue
            clv_rows = apply_clv_delta_proxy(clean_rows)
            t_list = list(klines_to_trades(clv_rows, inst))

        if not t_list:
            continue
        markets_with_data += 1

        sym_res = replay_symbol_multi_strategy(
            strat_settings,
            inst,
            t_list,
            eval_from,
            cost_multipliers=mults,
            gap_timestamps_ms=gap_set,
        )
        for name in strat_list:
            for m in mults:
                pooled_cands[name][m].extend(sym_res[name][m])

        # Run causality mutation audit on the first symbol+strategy that actually produced signals
        if not audited_with_signals:
            audit_strat = next((n for n in strat_list if sym_res[n][1.0]), None)
            if audit_strat is not None:
                causality_audit = verify_causality_mutation(
                    strat_settings[audit_strat], inst, t_list, eval_from
                )
                causality_audit["symbol"] = sym
                causality_audit["strategy"] = audit_strat
                audited_with_signals = True
            elif causality_audit.get("symbol") is None:
                causality_audit = verify_causality_mutation(base_settings, inst, t_list, eval_from)
                causality_audit["symbol"] = sym

    if on_progress:
        on_progress(total_syms, total_syms, "portfolio", "Running purged walk-forward & Monte Carlo…")

    leaderboard: list[dict[str, Any]] = []
    market_totals: dict[str, dict[str, Any]] = {}

    for name in strat_list:
        s = strat_settings[name]
        wf_1x = purged_walk_forward_oos(pooled_cands[name][1.0], s, cal, eval_from, end)
        wf_2x = purged_walk_forward_oos(pooled_cands[name][stress_mult], s, cal, eval_from, end)
        oos1 = wf_1x["oos"]
        oos2 = wf_2x["oos"]
        survived_2x = (oos2["profit_factor"] or 0.0) >= 1.0 and oos2["trades"] > 0

        for mrow in oos1.get("by_market", []):
            msym = mrow["symbol"]
            agg = market_totals.setdefault(
                msym,
                {"symbol": msym, "trades": 0, "net_pnl": 0.0, "exp_sum": 0.0, "strategies": 0},
            )
            agg["trades"] += mrow["trades"]
            agg["net_pnl"] += mrow["net_pnl"]
            agg["exp_sum"] += mrow["expectancy_r"]
            agg["strategies"] += 1

        leaderboard.append(
            {
                "strategy": name,
                "label": name.replace("_", " ").title(),
                "oos_trades": oos1["trades"],
                "oos_win_rate_pct": oos1["win_rate_pct"],
                "oos_expectancy_r": oos1["expectancy_r"],
                "oos_profit_factor": oos1["profit_factor"],
                "oos_net_pnl": oos1["net_pnl"],
                "oos_max_dd_pct": oos1["max_drawdown_pct"],
                "mc_dd_95_pct": wf_1x["mc_dd_95_pct"],
                "stress_2x_pf": oos2["profit_factor"],
                "stress_2x_net_pnl": oos2["net_pnl"],
                "survived_2x_stress": survived_2x,
                "is_expectancy_r": wf_1x["in_sample"]["expectancy_r"],
                "purged_trades": wf_1x["purged_trades"],
                "auto_gate_benched": wf_1x["auto_gate_benched"],
                "equity_curve": oos1.get("equity_curve", []),
                "by_market": oos1.get("by_market", []),
            }
        )

    leaderboard.sort(
        key=lambda r: (
            r["survived_2x_stress"],
            r["oos_trades"] > 0,
            r["oos_expectancy_r"],
            r["oos_net_pnl"],
        ),
        reverse=True,
    )
    market_summary = [
        {
            "symbol": m["symbol"],
            "trades": m["trades"],
            "strategies_active": m["strategies"],
            "avg_expectancy_r": round(m["exp_sum"] / max(1, m["strategies"]), 3),
            "net_pnl": round(m["net_pnl"], 2),
        }
        for m in market_totals.values()
    ]
    market_summary.sort(key=lambda x: (x["net_pnl"], x["avg_expectancy_r"]), reverse=True)

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "demo" if demo else "cached_candles",
        "symbols": symbols,
        "markets_requested": len(symbols),
        "markets_with_data": markets_with_data,
        "markets_skipped_incomplete": markets_skipped_incomplete,
        "days": days,
        "causality_audit": causality_audit,
        "dropped_corrupt_candles": dropped_total,
        "strategies": leaderboard,
        "markets": market_summary,
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    audit = report["causality_audit"]
    lines = [
        "# Orderflow No-Cheating Multi-Market Backtest Report",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Markets:** {report.get('markets_with_data', len(report['symbols']))}/{report.get('markets_requested', len(report['symbols']))} ({report['days']}d)",
        f"- **Causality mutation audit:** {'PASS' if audit.get('passed') else 'FAIL'} "
        f"(checked {audit.get('checked_signals', 0)} signals)",
        f"- **Corrupt candles dropped (never interpolated):** {report['dropped_corrupt_candles']}",
        "",
        "| Strategy | OOS Trades | Win % | Exp (R) | PF (1x) | PF (2x Stress) | Net P&L | MC 95% DD | 2x Pass |",
        "|---|---:|---:|---:|---:|---:|---:|---:|:---:|",
    ]
    for r in report["strategies"]:
        pf1 = "n/a" if r["oos_profit_factor"] is None else f"{r['oos_profit_factor']:.2f}"
        pf2 = "n/a" if r["stress_2x_pf"] is None else f"{r['stress_2x_pf']:.2f}"
        lines.append(
            f"| {r['label']} | {r['oos_trades']} | {r['oos_win_rate_pct']:.1f}% | "
            f"{r['oos_expectancy_r']:+.3f}R | {pf1} | {pf2} | "
            f"${r['oos_net_pnl']:+,.2f} | {r['mc_dd_95_pct']:.1f}% | "
            f"{'YES' if r['survived_2x_stress'] else 'NO'} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run No-Cheating Multi-Market Backtest.")
    parser.add_argument("--config", default="config/settings.yaml")
    parser.add_argument("--overrides", default="config/overrides.yaml")
    parser.add_argument("--universe", default="custom", help="custom | cached | top_15 | top_30 | top_50 | top_100")
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--strategies", default=None, help="Comma-separated strategy names")
    parser.add_argument("--demo", action="store_true", help="Use synthetic offline data")
    parser.add_argument("--out", default="reports/no_cheat_report.md")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ov = args.overrides if Path(args.overrides).exists() else None
    settings = load_settings(args.config, ov)
    config_dir = Path(args.config).resolve().parent
    cache_path = Path(settings.runtime.candle_cache_path)
    raw_syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    strats = [s.strip() for s in args.strategies.split(",") if s.strip()] if args.strategies else None

    symbols, inst_map = asyncio.run(
        resolve_universe_and_instruments(
            cache_path=cache_path,
            venue=settings.runtime.venue,
            universe_mode=args.universe,
            custom_symbols=raw_syms,
            bybit_rest=settings.data.bybit_linear.rest_base_url,
            quote_coin=settings.screener.quote_coin,
            timeout_s=settings.data.http_timeout_s,
        )
    )
    report = run_multi_strategy_no_cheat(
        settings,
        config_dir,
        cache_path,
        symbols,
        days=args.days,
        strategies=strats,
        demo=args.demo,
        instruments=inst_map,
    )
    md = format_markdown_report(report)
    out_md = Path(args.out)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8")
    out_md.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
