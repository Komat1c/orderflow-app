"""Event-driven study pass: replay ticks through modules 1-8 and simulate every setup.

For each symbol the trade stream is replayed through the *same* code the live bot runs
(HistoryBuilder -> scan_and_analyze -> score_setup) with a scan at every closed footprint
bar. Every setup that passes the hard vetoes and the study floors
(``backtest.study_min_score`` / ``study_min_rr``) becomes a **candidate**, and its bracket
is simulated on the following ticks with the paper broker's fill rules:

* entry (market): the next print after the signal, plus ``paper.slippage_ticks``; taker fee;
* entry (limit post-only, ``scoring.entry``): a resting bid at the signal's limit price,
  filled only when a print trades ``paper.limit_fill_through_ticks`` below it within
  ``execution.entry_timeout_s`` (else the setup is dropped as not filled); maker fee;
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
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from orderflow.core.config import EntryMode, Settings, parse_interval
from orderflow.core.models import Instrument, Trade
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import AbsorptionStatus, IcebergEvent
from orderflow.modules.gex import GexResult
from orderflow.modules.scoring import TradeSignal, score_setup
from orderflow.pipeline.replay import (
    HistoryBuilder,
    ScanResult,
    history_sessions,
    scan_and_analyze,
)

if TYPE_CHECKING:
    from orderflow.backtest.data import Recordings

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
    limit: float | None = None  # limit entry price (None = market entry)
    entry_deadline: datetime | None = None  # limit entry cancelled after this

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
        if c.limit is not None:
            if c.entry_deadline is not None and ts > c.entry_deadline:
                c.exit_ts, c.exit_reason, c._left = ts, UNFILLED, 0.0  # cancelled: no trade
                return
            if price > c.limit - fm.through:  # not traded through: the bid still rests
                return
            c.entry = c.limit
            c.pnl_per_unit -= fm.fee_px(c.entry) * fm.maker
        else:
            c.entry = price + fm.slip
            c.pnl_per_unit -= fm.fee_px(c.entry) * fm.taker
        c.entry_ts = ts
        c._filled = [False] * len(c.targets)
        if (price if c.limit is not None else c.entry) <= c.stop:  # gapped through the stop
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
            _exit(
                c, tp, fm.maker, c._left if last else alloc, ts, "all targets" if last else "", fm
            )
            if c.closed:
                return
            if fm.be_after and c.targets_hit >= fm.be_after:
                c.stop = max(c.stop, c.entry + fm.be_offset)


UNFILLED = "entry not filled"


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


# Sections that decide what the shared replay sees; strategies may differ only elsewhere
# (scoring, risk, execution, runtime, backtest, ...).
SCAN_SECTIONS = (
    "session", "bars", "scanner", "profile", "amt", "volume_nodes", "footprint",
    "absorption", "iceberg", "exhaustion", "gex",
)  # fmt: skip


def scan_settings_differ(a: Settings, b: Settings) -> list[str]:
    """Sections that change the market analysis itself (so one replay can't serve both)."""
    return [s for s in SCAN_SECTIONS if getattr(a, s) != getattr(b, s)]


@dataclass
class _Track:
    """One strategy's state during a shared replay."""

    settings: Settings
    fm: FillModel
    open_c: list[Candidate] = field(default_factory=list)
    done: list[Candidate] = field(default_factory=list)
    band_lo: float = math.inf  # empty band: step everything
    band_hi: float = -math.inf
    n: int = 0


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
    out = simulate_strategies({"": settings}, instrument, trades, evaluate_from, mirror)
    return out[""]


def simulate_strategies(
    strategies: dict[str, Settings],
    instrument: Instrument,
    trades: Iterable[Trade],
    evaluate_from: datetime,
    mirror: float = 0.0,
    recordings: Recordings | None = None,
    evaluate_until: datetime | None = None,
    stats: dict[str, dict[str, int]] | None = None,
    on_scan: Callable[[datetime, ScanResult, HistoryBuilder], None] | None = None,
) -> dict[str, list[Candidate]]:
    """Replay one symbol ONCE and score every strategy on the same scans.

    The market analysis (scanner, profiles, footprint, ...) runs once per bar close with the
    first strategy's settings; each strategy then applies its own scoring, study floor and
    fill model and keeps its own open brackets. All strategies must share the analysis
    settings (see SCAN_SECTIONS), which every bundled profile does.

    ``recordings``: icebergs and GEX recorded live by the app. Each scan sees only what had
    happened by then, as the live bot would: the latest icebergs (on days the order book was
    recorded) and the latest GEX snapshot; scoring rejects GEX older than its staleness limit.

    ``evaluate_until``: no new setups from then on; the replay continues only until every
    open bracket has closed (a chunk of a longer run). ``stats``, if given, receives per
    strategy the number of setups and of limit entries that never filled (not counted as
    trades). ``on_scan`` is called with every scan result (the strategy search records
    them)."""
    if not strategies:
        return {}
    names = list(strategies)
    base = strategies[names[0]]
    for name in names[1:]:
        bad = scan_settings_differ(base, strategies[name])
        if bad:
            raise ValueError(
                f"strategy {name!r} changes the market analysis ({', '.join(bad)}): "
                "it can't share a replay; backtest it on its own"
            )
    cal = SessionCalendar.from_settings(base.session)
    hb = HistoryBuilder(instrument, base, cal)
    tracks = {
        name: _Track(st, replace(FillModel.from_settings(st, instrument.tick_size), mirror=mirror))
        for name, st in strategies.items()
    }
    interval = parse_interval(base.footprint.interval)
    warm = max(base.scanner.atr_period_sessions, max(base.scanner.lookback_sessions) + 1)
    next_scan: datetime | None = None
    last: Trade | None = None
    ice_buf: deque[IcebergEvent] = deque(maxlen=base.iceberg.max_events_kept)
    ice_i = gex_i = 0
    latest_gex: GexResult | None = None
    for t in trades:
        hb.on_trade(t)
        last = t
        price = float(t.price)
        for tr in tracks.values():
            # Fast path: while the price stays strictly between the highest open stop and
            # the lowest pending target (+ trade-through), no open bracket can change.
            if tr.open_c and not tr.band_lo < price < tr.band_hi:
                for c in tr.open_c:
                    step(c, price, t.ts, tr.fm)
                if any(c.closed for c in tr.open_c):
                    tr.done += [c for c in tr.open_c if c.closed]
                    tr.open_c = [c for c in tr.open_c if not c.closed]
                tr.band_lo, tr.band_hi = _band(tr.open_c, tr.fm)
        if evaluate_until is not None and t.ts >= evaluate_until:
            if not any(tr.open_c for tr in tracks.values()):
                break  # chunk done: nothing left to close
            continue
        if next_scan is None:
            next_scan = t.ts - (t.ts - _EPOCH) % interval + interval
        if t.ts < next_scan:
            continue
        next_scan = t.ts - (t.ts - _EPOCH) % interval + interval
        if t.ts < evaluate_from or len(hb.session_bars) < warm:
            continue
        icebergs: list[IcebergEvent] | None = None
        if recordings is not None:  # only what was known at this moment
            while ice_i < len(recordings.icebergs) and recordings.icebergs[ice_i].ts <= t.ts:
                ice_buf.append(recordings.icebergs[ice_i])
                ice_i += 1
            while gex_i < len(recordings.gex) and recordings.gex[gex_i].ts <= t.ts:
                latest_gex = recordings.gex[gex_i]
                gex_i += 1
            if t.ts.astimezone(UTC).date() in recordings.iceberg_days:
                icebergs = list(ice_buf)
        result = scan_and_analyze(
            hb.snapshot(closed_bars_only=True), base, cal, icebergs, latest_gex
        )
        if result is None:
            continue
        if on_scan is not None:
            on_scan(t.ts, result, hb)
        for tr in tracks.values():
            _consider(tr, result, instrument, t.ts)
    for tr in tracks.values():
        for c in tr.open_c:  # mark to market at the end of the data
            if last is not None and c.entry is not None:
                _exit(c, float(last.price), tr.fm.taker, c._left, last.ts, "end of data", tr.fm)
                tr.done.append(c)
    out: dict[str, list[Candidate]] = {}
    for name, tr in tracks.items():
        filled = [c for c in tr.done if c.entry is not None]
        if stats is not None:
            stats[name] = {"setups": tr.n, "unfilled": tr.n - len(filled)}
        log.info(
            "%s%s: %d candidates%s", instrument.symbol, f" [{name}]" if name else "",
            len(filled), f" ({tr.n - len(filled)} limit entries not filled)"
            if tr.n > len(filled) else "",
        )  # fmt: skip
        out[name] = sorted(filled, key=lambda c: c.signal_ts)
    return out


def _consider(tr: _Track, result: ScanResult, instrument: Instrument, ts: datetime) -> None:
    """Score one scan for one strategy; open a candidate if it passes the study floor."""
    st = tr.settings
    sig = score_setup(result, st)
    if sig.vetoes or sig.stop is None or not sig.targets or sig.rr is None or sig.risk is None:
        return
    if sig.coverage < st.scoring.min_coverage:
        return
    if sig.score < st.backtest.study_min_score or sig.rr < st.backtest.study_min_rr:
        return
    tr.n += 1
    limit = st.scoring.entry is EntryMode.LIMIT_POST_ONLY
    tr.open_c.append(Candidate(
        cid=f"{instrument.symbol}-{tr.n}", symbol=instrument.symbol, signal_ts=ts,
        score=sig.score, rr=sig.rr, risk_per_unit=float(sig.risk), stop=float(sig.stop),
        targets=[(float(x.price), x.allocation) for x in sig.targets],
        tags=tags_for(result, sig), mirror=tr.fm.mirror,
        limit=float(sig.entry) if limit else None,
        entry_deadline=ts + timedelta(seconds=float(st.execution.entry_timeout_s))
        if limit else None,
    ))  # fmt: skip
    tr.band_lo, tr.band_hi = math.inf, -math.inf  # the new candidate enters on the next print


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
    """History needed before the first evaluated day: everything the analysis keeps (ATR,
    lookbacks, RVOL, naked POCs) plus a margin, so a chunk of a long run starts in exactly
    the state the continuous replay would have reached."""
    return first_day - timedelta(days=history_sessions(settings) + 2)
