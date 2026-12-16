"""Event-driven study pass: replay ticks through modules 1-8 and simulate every setup.

For each symbol the trade stream is replayed through the *same* code the live bot runs
(HistoryBuilder -> scan_and_analyze -> score_setup) with a scan at every closed footprint
bar. Every setup that passes the hard vetoes and the study floors
(``backtest.study_min_score`` / ``study_min_rr``) becomes a **candidate**, and its bracket
is simulated on the following ticks with the paper broker's fill rules:

* entry: the next print after the signal, plus ``paper.slippage_ticks``; taker fee;
* stop: triggers when a print is at or below the stop; fills at that print minus
  slippage; taker fee (checked before targets on every print: the pessimistic order);
* targets: fill only when price trades *through* the target by
  ``paper.limit_fill_through_ticks`` (queue position is unknown); maker fee;
* after ``move_stop_to_breakeven_after_targets`` targets the stop moves to entry plus
  ``breakeven_offset_ticks``.

Results are per unit and expressed in **R** (P&L divided by the signal's planned risk per
unit, which already includes stop distance, slippage and fees). Candidates are simulated
independently; portfolio rules (one position per symbol, max open, daily limits) are
applied afterwards by :mod:`orderflow.backtest.portfolio`, which lets the walk-forward test
evaluate many thresholds from one replay.

Not available historically: iceberg detection (no free L2 history) and GEX (no free
options history), so those components are missing from backtests unless you recorded them.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from orderflow.core.config import Settings, parse_interval
from orderflow.core.models import Instrument, Trade
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import AbsorptionStatus
from orderflow.modules.scoring import TradeSignal, score_setup
from orderflow.pipeline.replay import HistoryBuilder, ScanResult, scan_and_analyze

log = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass
class Candidate:
    cid: str
    symbol: str
    signal_ts: datetime
    score: float
    rr: float
    risk_per_unit: float
    stop: float
    targets: list[tuple[float, float]]  # (price, allocation)
    tags: dict[str, str]
    entry: float | None = None
    entry_ts: datetime | None = None
    exit_ts: datetime | None = None
    exit_reason: str = ""
    pnl_per_unit: float = 0.0
    targets_hit: int = 0
    _left: float = 1.0
    _filled: list[bool] = field(default_factory=list)
    initial_stop: float = 0.0
    mirror: float = 0.0  # >0: a SHORT simulated on mirrored data; real price = mirror - price

    def __post_init__(self) -> None:
        self.initial_stop = self.stop  # ``stop`` trails (breakeven); keep the original

    @property
    def r(self) -> float:
        return self.pnl_per_unit / self.risk_per_unit if self.risk_per_unit else 0.0

    @property
    def closed(self) -> bool:
        return self.exit_ts is not None


@dataclass(frozen=True)
class FillModel:
    slip: float
    through: float
    taker: float
    maker: float
    be_after: int
    be_offset: float
    mirror: float = 0.0  # mirrored data (short test): fees are charged on the real price

    def fee_px(self, px: float) -> float:
        return self.mirror - px if self.mirror else px

    @classmethod
    def from_settings(cls, s: Settings, tick: Decimal) -> FillModel:
        p, ex = s.execution.paper, s.execution
        t = float(tick)
        return cls(
            p.slippage_ticks * t,
            p.limit_fill_through_ticks * t,
            p.taker_fee_rate,
            p.maker_fee_rate,
            ex.move_stop_to_breakeven_after_targets,
            ex.breakeven_offset_ticks * t,
        )


def step(c: Candidate, price: float, ts: datetime, fm: FillModel) -> None:
    """Advance one candidate's bracket by one print."""
    if c.closed:
        return
    if c.entry is None:
        c.entry = price + fm.slip
        c.entry_ts = ts
        c.pnl_per_unit -= fm.fee_px(c.entry) * fm.taker
        c._filled = [False] * len(c.targets)
        if c.entry <= c.stop:  # gapped through the stop: flattened at once
            _exit(c, price - fm.slip, fm.taker, c._left, ts, "entry below stop", fm)
        return
    if price <= c.stop:
        reason = "breakeven stop" if c.targets_hit and c.stop >= c.entry else "stop"
        _exit(c, price - fm.slip, fm.taker, c._left, ts, reason, fm)
        return
    for i, (tp, alloc) in enumerate(c.targets):
        if not c._filled[i] and price >= tp + fm.through:
            c._filled[i] = True
            c.targets_hit += 1
            last = all(c._filled)
            _exit(c, tp, fm.maker, c._left if last else alloc, ts, "all targets" if last else "", fm)
            if c.closed:
                return
            if fm.be_after and c.targets_hit >= fm.be_after:
                c.stop = max(c.stop, c.entry + fm.be_offset)


def _exit(
    c: Candidate, px: float, fee: float, qty: float, ts: datetime, reason: str, fm: FillModel
) -> None:
    assert c.entry is not None
    qty = min(qty, c._left)
    c.pnl_per_unit += qty * (px - c.entry) - qty * fm.fee_px(px) * fee
    c._left -= qty
    if c._left <= 1e-12 or reason in ("stop", "breakeven stop", "entry below stop", "end of data"):
        c._left = 0.0
        c.exit_ts = ts
        c.exit_reason = reason or "all targets"


def tags_for(result: ScanResult, signal: TradeSignal) -> dict[str, str]:
    c = result.candidate
    w = max(c.windows, key=lambda x: x.sessions)
    t: dict[str, str] = {
        "low_type": c.low_type,
        "sweep": f"{w.sweep.value}{' reclaimed' if w.reclaimed else ''}" if w.swept else "untested",
    }
    if result.context is not None:
        cw = next((x for x in result.context.windows if x.sessions == w.sessions), None)
        if cw is not None:
            t["behavior"] = cw.low_auction.behavior.value
            t["state"] = cw.state.value
        t["day_type"] = result.context.current.day_type.value
    ab = result.absorption.latest_bid_absorption if result.absorption else None
    t["absorption"] = ab.status.value if ab and ab.status is not AbsorptionStatus.BROKEN else "none"
    ex = signal.components.get("exhaustion")
    t["exhaustion"] = "n/a" if ex is None else ("high" if ex >= 0.5 else "low")
    t["divergence"] = "yes" if signal.components.get("divergence") == 1.0 else "no"
    t["gex"] = result.gex.regime.value if result.gex else "unknown"
    return t


def simulate_symbol(
    settings: Settings,
    instrument: Instrument,
    trades: Iterable[Trade],
    evaluate_from: datetime,
    mirror: float = 0.0,
) -> list[Candidate]:
    """Replay one symbol; return every candidate with its simulated outcome.

    ``mirror`` > 0: ``trades`` are mirrored (see data.mirror_trades), so every candidate is
    a short at a high in the real market; fees are charged on the real price."""
    cal = SessionCalendar.from_settings(settings.session)
    hb = HistoryBuilder(instrument, settings, cal)
    fm = replace(FillModel.from_settings(settings, instrument.tick_size), mirror=mirror)
    bt = settings.backtest
    interval = parse_interval(settings.footprint.interval)
    warm = max(settings.scanner.atr_period_sessions, max(settings.scanner.lookback_sessions) + 1)
    open_c: list[Candidate] = []
    done: list[Candidate] = []
    # Fast path: while the price stays strictly between the highest open stop and the lowest
    # pending target (+ trade-through), no open bracket can change, so stepping is skipped.
    band_lo, band_hi = math.inf, -math.inf  # empty band: step everything
    next_scan: datetime | None = None
    last: Trade | None = None
    n = 0
    for t in trades:
        hb.on_trade(t)
        last = t
        price = float(t.price)
        if open_c and not band_lo < price < band_hi:
            for c in open_c:
                step(c, price, t.ts, fm)
            if any(c.closed for c in open_c):
                done += [c for c in open_c if c.closed]
                open_c = [c for c in open_c if not c.closed]
            band_lo, band_hi = _band(open_c, fm)
        if next_scan is None:
            next_scan = t.ts - (t.ts - _EPOCH) % interval + interval
        if t.ts < next_scan:
            continue
        next_scan = t.ts - (t.ts - _EPOCH) % interval + interval
        if t.ts < evaluate_from or len(hb.session_bars) < warm:
            continue
        result = scan_and_analyze(hb.snapshot(closed_bars_only=True), settings, cal)
        if result is None:
            continue
        sig = score_setup(result, settings)
        if sig.vetoes or sig.stop is None or not sig.targets or sig.rr is None or sig.risk is None:
            continue
        if sig.coverage < settings.scoring.min_coverage:
            continue
        if sig.score < bt.study_min_score or sig.rr < bt.study_min_rr:
            continue
        n += 1
        open_c.append(Candidate(
            cid=f"{instrument.symbol}-{n}", symbol=instrument.symbol, signal_ts=t.ts,
            score=sig.score, rr=sig.rr, risk_per_unit=float(sig.risk), stop=float(sig.stop),
            targets=[(float(x.price), x.allocation) for x in sig.targets],
            tags=tags_for(result, sig), mirror=fm.mirror,
        ))  # fmt: skip
        band_lo, band_hi = math.inf, -math.inf  # the new candidate enters on the next print
    for c in open_c:  # mark to market at the end of the data
        if last is not None and c.entry is not None:
            _exit(c, float(last.price), fm.taker, c._left, last.ts, "end of data", fm)
            done.append(c)
    log.info("%s: %d candidates", instrument.symbol, len(done))
    return sorted(done, key=lambda c: c.signal_ts)


def _band(open_c: Sequence[Candidate], fm: FillModel) -> tuple[float, float]:
    """(highest stop, lowest unfilled target + through) over open candidates; prices strictly
    inside leave every bracket unchanged. An empty band if any candidate awaits entry."""
    lo, hi = -math.inf, math.inf
    for c in open_c:
        if c.entry is None:
            return math.inf, -math.inf
        lo = max(lo, c.stop)
        for i, (tp, _) in enumerate(c.targets):
            if not c._filled[i]:
                hi = min(hi, tp + fm.through)
    return lo, hi


def warmup_start(settings: Settings, first_day: datetime) -> datetime:
    """History needed before the first evaluated day (ATR + lookbacks + a margin)."""
    need = max(settings.scanner.atr_period_sessions, max(settings.scanner.lookback_sessions)) + 3
    return first_day - timedelta(days=need)
