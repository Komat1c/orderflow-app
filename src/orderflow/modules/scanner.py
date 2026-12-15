"""Module 1: 3-day / 7-day low scanner.

For each instrument:

* **Reference low** for an N-session window = lowest low of the last N *completed* Cairo
  sessions. The current session is excluded, so "new low made" means the current
  session traded below it.
* **At low** = last price within a configured distance (ATR fraction or ticks) of the
  reference low, on either side.
* **Sweep** = the current session traded below the reference low. Then:
    - ``FOLLOW_THROUGH``: extended at least ``follow_through_atr_fraction`` x ATR below it,
      or closed below it on ``follow_through_min_closes`` consecutive intraday bars;
    - ``NO_FOLLOW_THROUGH``: neither happened and price is back above the low
      (the classic failed auction);
    - ``PENDING``: below the low, no follow-through yet.
  ``reclaimed`` is reported separately, so "follow-through, then reclaimed" (a trap for
  late sellers) is distinguishable from a clean continuation.
* **RVOL** is time-of-session matched: volume so far this session vs the mean volume over
  the same elapsed time in the previous ``rvol_lookback_sessions`` sessions.
"""

from __future__ import annotations

import logging
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum

from orderflow.core.config import AtLowMode, ScannerSettings
from orderflow.core.models import ZERO, Bar, Instrument
from orderflow.core.sessions import Session, SessionCalendar
from orderflow.modules.indicators import InsufficientDataError, atr

log = logging.getLogger(__name__)


class SweepTag(str, Enum):
    NONE = "none"
    FOLLOW_THROUGH = "follow_through"
    NO_FOLLOW_THROUGH = "no_follow_through"
    PENDING = "pending"


@dataclass(frozen=True)
class InstrumentHistory:
    """Everything the scanner needs for one instrument, as of ``now``."""

    instrument: Instrument
    now: datetime
    last_price: Decimal
    completed_sessions: tuple[Bar, ...]  # session bars, oldest first, current excluded
    current_session: Bar | None  # forming session bar (None if no trades yet)
    intraday: tuple[Bar, ...]  # scanner.intraday_interval bars, oldest first


@dataclass(frozen=True)
class WindowResult:
    sessions: int
    reference_low: Decimal
    distance: Decimal  # last price - reference low (negative = below the low)
    distance_atr: float
    distance_ticks: int
    at_low: bool
    swept: bool
    sweep: SweepTag
    extension_below: Decimal  # how far the current session traded below the low
    reclaimed: bool  # swept, and the last price is back above the low
    consecutive_closes_below: int

    @property
    def flagged(self) -> bool:
        return self.at_low or self.swept


@dataclass(frozen=True)
class LowCandidate:
    instrument_key: str
    symbol: str
    ts: datetime
    last_price: Decimal
    atr: Decimal
    rvol: float | None
    windows: tuple[WindowResult, ...]  # flagged windows only
    reasons: tuple[str, ...]
    session_low: Decimal | None = None  # current session's low so far
    tick_size: Decimal | None = None

    @property
    def low_type(self) -> str:
        """e.g. '3D', '7D' or '3D+7D'."""
        return "+".join(f"{w.sessions}D" for w in self.windows)

    @property
    def nearest(self) -> WindowResult:
        return min(self.windows, key=lambda w: abs(w.distance_atr))


def _max_consecutive(flags: Sequence[bool]) -> int:
    best = run = 0
    for f in flags:
        run = run + 1 if f else 0
        best = max(best, run)
    return best


def relative_volume(
    calendar: SessionCalendar, intraday: Sequence[Bar], now: datetime, lookback: int
) -> float | None:
    """Volume so far this session / mean volume over the same elapsed time previously.

    ``intraday`` must be in time order (as built by the pipeline).
    """
    current: Session = calendar.session_for(now)
    elapsed = now - current.start
    sessions = calendar.lookback(now, lookback, include_current=False)

    # Bars are in time order: each session's window is found by binary search.
    def volume(start: datetime, end: datetime) -> Decimal:
        lo = bisect_left(intraday, start, key=lambda b: b.start)
        hi = bisect_left(intraday, end, key=lambda b: b.start)
        return sum((b.volume for b in intraday[lo:hi] if b.end <= end), ZERO)

    now_volume = volume(current.start, now)
    by_session = {s.session_date: volume(s.start, s.start + elapsed) for s in sessions}
    history = [v for v in by_session.values() if v > ZERO]
    if not history:
        return None
    mean = sum(history, ZERO) / len(history)
    return float(now_volume / mean) if mean > ZERO else None


def _since(bars: Sequence[Bar], t: datetime) -> Sequence[Bar]:
    """Bars starting at or after ``t`` (``bars`` sorted by start)."""
    return bars[bisect_left(bars, t, key=lambda b: b.start) :]


def _window(
    h: InstrumentHistory,
    n: int,
    a: Decimal,
    session_bars: Sequence[Bar],
    cfg: ScannerSettings,
    current_start: datetime,
) -> WindowResult:
    inst = h.instrument
    ref = min(b.low for b in session_bars[-n:])
    distance = h.last_price - ref
    if cfg.at_low_mode is AtLowMode.ATR:
        at_low = abs(distance) <= a * Decimal(str(cfg.at_low_atr_fraction))
    else:
        at_low = abs(distance) <= inst.tick_size * cfg.at_low_ticks
    session_low = h.current_session.low if h.current_session else h.last_price
    swept = session_low < ref
    today = _since(h.intraday, current_start)
    closes_below = _max_consecutive([b.close < ref for b in today])
    extension = max(ref - session_low, ZERO)
    if not swept:
        tag = SweepTag.NONE
    elif extension >= a * Decimal(str(cfg.follow_through_atr_fraction)) or (
        closes_below >= cfg.follow_through_min_closes
    ):
        tag = SweepTag.FOLLOW_THROUGH
    elif h.last_price > ref:
        tag = SweepTag.NO_FOLLOW_THROUGH
    else:
        tag = SweepTag.PENDING
    return WindowResult(
        sessions=n,
        reference_low=ref,
        distance=distance,
        distance_atr=float(distance / a) if a else 0.0,
        distance_ticks=int(distance / inst.tick_size),
        at_low=at_low,
        swept=swept,
        sweep=tag,
        extension_below=extension,
        reclaimed=swept and h.last_price > ref,
        consecutive_closes_below=closes_below,
    )


def scan_instrument(
    h: InstrumentHistory, calendar: SessionCalendar, cfg: ScannerSettings
) -> LowCandidate | None:
    key = h.instrument.key
    needed = max(max(cfg.lookback_sessions), cfg.atr_period_sessions)
    sessions = h.completed_sessions
    if len(sessions) < needed:
        log.info("%s: skipped, %d completed sessions < %d needed", key, len(sessions), needed)
        return None
    try:
        a = atr(sessions, cfg.atr_period_sessions, cfg.atr_method)
    except InsufficientDataError as exc:
        log.info("%s: skipped, %s", key, exc)
        return None
    if a <= ZERO:
        log.info("%s: skipped, ATR is zero", key)
        return None

    current_start = calendar.session_for(h.now).start
    results = [_window(h, n, a, sessions, cfg, current_start) for n in cfg.lookback_sessions]
    flagged = tuple(w for w in results if w.flagged)
    if not flagged:
        return None
    rvol = relative_volume(calendar, h.intraday, h.now, cfg.rvol_lookback_sessions)
    if rvol is not None and rvol < cfg.min_rvol:
        log.info("%s: dropped, RVOL %.2f < %.2f", key, rvol, cfg.min_rvol)
        return None

    reasons = []
    for w in flagged:
        where = "below" if w.distance < 0 else "above"
        reasons.append(
            f"{w.sessions}D low {w.reference_low}: last {abs(w.distance)} {where} "
            f"({w.distance_atr:+.2f} ATR), at_low={w.at_low}, sweep={w.sweep.value}, "
            f"extension={w.extension_below}, reclaimed={w.reclaimed}"
        )
    reasons.append(
        f"ATR({cfg.atr_period_sessions})={a:.2f}, RVOL={'n/a' if rvol is None else f'{rvol:.2f}'}"
    )
    return LowCandidate(
        key,
        h.instrument.symbol,
        h.now,
        h.last_price,
        a,
        rvol,
        flagged,
        tuple(reasons),
        h.current_session.low if h.current_session else h.last_price,
        h.instrument.tick_size,
    )


def scan_universe(
    histories: Sequence[InstrumentHistory], calendar: SessionCalendar, cfg: ScannerSettings
) -> list[LowCandidate]:
    """Candidates ranked by closeness to a low (in ATR), then by RVOL (higher first)."""
    out = [c for h in histories if (c := scan_instrument(h, calendar, cfg)) is not None]
    return sorted(out, key=lambda c: (abs(c.nearest.distance_atr), -(c.rvol or 0.0)))
