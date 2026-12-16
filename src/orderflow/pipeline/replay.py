"""Replay trades into the inputs of the scanner (module 1) and auction context (module 2).

The same ``HistoryBuilder`` serves backtests (fed from historical files) and live runs
(fed from the bus), so both paths compute identical features.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cached_property

from orderflow.core.config import BarAlignment, Settings, parse_interval
from orderflow.core.models import Bar, Instrument, Trade
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import (
    AbsorptionContext,
    IcebergEvent,
    build_absorption_context,
)
from orderflow.modules.amt import AuctionContext, SessionData, analyze_auction
from orderflow.modules.exhaustion import ExhaustionResult, score_exhaustion
from orderflow.modules.footprint import (
    FootprintBar,
    FootprintBuilder,
    OrderFlowContext,
    build_order_flow_context,
)
from orderflow.modules.gex import GexResult, is_fresh
from orderflow.modules.indicators import InsufficientDataError, atr
from orderflow.modules.profile import RowGrid, VolumeProfile, choose_row_ticks
from orderflow.modules.scanner import InstrumentHistory, LowCandidate, scan_instrument
from orderflow.modules.volume_nodes import (
    NakedPoc,
    VolumeLevels,
    analyze_volume_levels,
    naked_pocs,
)
from orderflow.pipeline.bars import (
    BarBuilder,
    BucketFn,
    epoch_buckets,
    session_anchored_buckets,
    session_buckets,
)


def history_sessions(settings: Settings) -> int:
    """Sessions of history the analysis keeps (everything older is pruned): a replay that
    starts this many sessions early reaches exactly the state of one that started earlier."""
    return (
        max(
            max(settings.scanner.lookback_sessions) + 1,
            settings.scanner.atr_period_sessions,
            settings.scanner.rvol_lookback_sessions,
            settings.volume_nodes.naked_poc_lookback_sessions + 1,
        )
        + 2
    )


class HistoryBuilder:
    def __init__(self, instrument: Instrument, settings: Settings, calendar: SessionCalendar):
        self.instrument = instrument
        self.s = settings
        self.calendar = calendar
        labels = {
            settings.scanner.intraday_interval,
            settings.profile.tpo_period,
            settings.amt.opening.bar_interval,
        }
        self._builders: dict[str, BarBuilder] = {}
        for label in labels:
            self._builders[label] = BarBuilder(label, self._bucket_for(label))
        fp = settings.footprint
        self._fp_override = fp.row_ticks_override.get(instrument.symbol)
        self.footprint = FootprintBuilder(
            instrument, fp.interval, self._bucket_for(fp.interval), self._fp_override or 1, fp
        )
        self.footprint_bars: deque[FootprintBar] = deque(maxlen=fp.keep_bars)
        self._session_builder = BarBuilder("session", session_buckets(calendar))
        self.closed: dict[str, list[Bar]] = defaultdict(list)
        self.session_bars: list[Bar] = []
        self.profiles: dict[date, VolumeProfile] = {}
        self.last_trade: Trade | None = None
        self._keep_sessions = history_sessions(settings)

    def _bucket_for(self, label: str) -> BucketFn:
        delta = parse_interval(label)
        if self.s.bars.align is BarAlignment.SESSION:
            return session_anchored_buckets(delta, self.calendar)
        return epoch_buckets(delta)

    def _update_footprint_rows(self) -> None:
        """At each new session, size footprint levels from the daily ATR."""
        if self._fp_override is not None:
            return
        try:
            a = atr(
                self.session_bars, self.s.scanner.atr_period_sessions, self.s.scanner.atr_method
            )
        except InsufficientDataError:
            return  # keep the current (initially tick-level) rows until ATR exists
        self.footprint.set_row_ticks(
            choose_row_ticks(a, self.instrument.tick_size, self.s.footprint.row_atr_fraction)
        )

    def on_trade(self, trade: Trade, footprint: bool = True) -> None:
        """``footprint=False`` for warm-up trades synthesised from candles: they are fine for
        bars and profiles but must never be read as real order flow."""
        d = self.calendar.session_date(trade.ts)
        profile = self.profiles.get(d)
        if profile is None:
            profile = self.profiles[d] = VolumeProfile(self.instrument.tick_size)
            self._prune(d)
            self.session_bars.extend(self._session_builder.flush_until(trade.ts))
            self._update_footprint_rows()
        profile.add(trade)
        for label, b in self._builders.items():
            self.closed[label].extend(b.on_trade(trade))
        self.session_bars.extend(self._session_builder.on_trade(trade))
        if footprint:
            self.footprint_bars.extend(self.footprint.on_trade(trade))
        self.last_trade = trade

    def _prune(self, today: date) -> None:
        cutoff = today - timedelta(days=self._keep_sessions)
        for d in [d for d in self.profiles if d < cutoff]:
            del self.profiles[d]
        start = self.calendar.session(cutoff).start
        for label, bars in self.closed.items():
            self.closed[label] = [b for b in bars if b.start >= start]
        self.session_bars = [b for b in self.session_bars if b.start >= start]

    def _bars(self, label: str, now: datetime, *, include_partial: bool = True) -> list[Bar]:
        b = self._builders[label]
        self.closed[label].extend(b.flush_until(now))
        if not include_partial:
            return list(self.closed[label])
        partial = b.partial(self.instrument.key)
        return self.closed[label] + ([partial] if partial else [])

    def _session_data(
        self,
        d: date,
        tpo: list[Bar],
        tpo_starts: list[datetime],
        opening: list[Bar],
        opening_starts: list[datetime],
    ) -> SessionData | None:
        """Bars are sorted by start, so each session is a binary-searched slice."""
        session = self.calendar.session(d)
        a, b = bisect_left(tpo_starts, session.start), bisect_left(tpo_starts, session.end)
        if a == b or d not in self.profiles:
            return None
        c, e = bisect_left(opening_starts, session.start), bisect_left(opening_starts, session.end)
        return SessionData(session, self.profiles[d], tuple(tpo[a:b]), tuple(opening[c:e]))

    def snapshot(
        self, now: datetime | None = None, *, closed_bars_only: bool = False
    ) -> Snapshot:
        if self.last_trade is None:
            raise ValueError("no trades yet")
        now = now or self.last_trade.ts
        self.session_bars.extend(self._session_builder.flush_until(now))
        current_bar = self._session_builder.partial(self.instrument.key)
        intraday = self._bars(
            self.s.scanner.intraday_interval, now, include_partial=not closed_bars_only
        )
        tpo = self._bars(self.s.profile.tpo_period, now)
        opening = self._bars(self.s.amt.opening.bar_interval, now)
        today = self.calendar.session_date(now)
        tpo_starts = [b.start for b in tpo]
        opening_starts = [b.start for b in opening]
        dates = sorted(d for d in self.profiles if d < today)

        def build_completed() -> list[SessionData]:
            return [
                sd
                for d in dates
                if (sd := self._session_data(d, tpo, tpo_starts, opening, opening_starts))
            ]

        history = InstrumentHistory(
            instrument=self.instrument,
            now=now,
            last_price=self.last_trade.price,
            completed_sessions=tuple(b for b in self.session_bars if b.end <= now),
            current_session=current_bar,
            intraday=tuple(intraday),
        )
        self.footprint_bars.extend(self.footprint.flush_until(now))
        if closed_bars_only:
            footprint: tuple[FootprintBar, ...] = tuple(self.footprint_bars)
        else:
            fp_partial = self.footprint.partial()
            footprint = (*self.footprint_bars, *((fp_partial,) if fp_partial else ()))
        return Snapshot(
            history,
            build_completed,
            self._session_data(today, tpo, tpo_starts, opening, opening_starts),
            footprint,
        )


class Snapshot:
    """Inputs for one scan. Completed-session data is built only if a module asks for it,
    because most scans stop at the scanner (no low nearby)."""

    def __init__(
        self,
        history: InstrumentHistory,
        completed: list[SessionData] | Callable[[], list[SessionData]],
        current: SessionData | None,
        footprint: tuple[FootprintBar, ...] = (),
    ) -> None:
        self.history = history
        self._completed = completed
        self.current = current
        self.footprint = footprint

    @cached_property
    def completed(self) -> list[SessionData]:
        c = self._completed
        return c() if callable(c) else c


@dataclass(frozen=True)
class ScanResult:
    candidate: LowCandidate
    context: AuctionContext | None
    note: str | None = None
    volume_levels: tuple[VolumeLevels, ...] = ()
    naked_pocs: tuple[NakedPoc, ...] = ()
    order_flow: OrderFlowContext | None = None
    absorption: AbsorptionContext | None = None
    exhaustion: ExhaustionResult | None = None
    gex: GexResult | None = None
    gex_note: str | None = None
    # today's closed scanner.intraday_interval bars, oldest first (for entry confirmation)
    today_bars: tuple[Bar, ...] = ()


def scan_and_analyze(
    snap: Snapshot,
    settings: Settings,
    calendar: SessionCalendar,
    icebergs: Sequence[IcebergEvent] | None = None,
    gex: GexResult | None = None,
) -> ScanResult | None:
    """Module 1 then, for candidates only, modules 2-7 (2 and 3 share one row grid).

    ``icebergs``: events from a live :class:`IcebergDetector`; ``None`` when no L2 data.
    ``gex``: latest Deribit GEX for this instrument's currency, if it has liquid options.
    """
    candidate = scan_instrument(snap.history, calendar, settings.scanner)
    if candidate is None:
        return None
    if snap.current is None:
        return ScanResult(candidate, None, "current session has no TPO bar yet")
    sessions = snap.history.completed_sessions
    ref_lows = {n: min(b.low for b in sessions[-n:]) for n in settings.scanner.lookback_sessions}
    inst = snap.history.instrument
    row_ticks = choose_row_ticks(
        candidate.atr,
        inst.tick_size,
        settings.profile.row_atr_fraction,
        settings.profile.row_ticks_override.get(inst.symbol),
    )
    grid = RowGrid(inst.tick_size, row_ticks)
    try:
        context = analyze_auction(
            inst.key,
            snap.completed,
            snap.current,
            ref_lows,
            snap.history.last_price,
            candidate.atr,
            grid,
            calendar.tz,
            settings.profile,
            settings.amt,
        )
    except ValueError as exc:
        return ScanResult(candidate, None, f"auction context unavailable: {exc}")

    later = (*sessions, *((snap.history.current_session,) if snap.history.current_session else ()))
    pocs = naked_pocs(snap.completed, later, grid, settings.volume_nodes)
    levels = tuple(
        analyze_volume_levels(
            snap.completed[-n:],
            n,
            snap.history.last_price,
            candidate.atr,
            pocs,
            grid,
            settings.volume_nodes,
        )
        for n in settings.scanner.lookback_sessions
    )
    flow = build_order_flow_context(
        snap.footprint, calendar.session_for(snap.history.now).start, settings.footprint
    )
    absorption = build_absorption_context(
        snap.footprint, settings.absorption, settings.iceberg, icebergs
    )
    exhaustion = score_exhaustion(snap.footprint, settings.exhaustion, settings.footprint)
    gex_used, gex_note = _select_gex(inst.symbol, gex, snap.history.now, settings)
    day_start = calendar.session_for(snap.history.now).start
    now = snap.history.now
    today_bars = tuple(b for b in snap.history.intraday if b.start >= day_start and b.end <= now)
    return ScanResult(
        candidate, context, None, levels, tuple(pocs), flow, absorption, exhaustion,
        gex_used, gex_note, today_bars,
    )  # fmt: skip


def _select_gex(
    symbol: str, gex: GexResult | None, now: datetime, settings: Settings
) -> tuple[GexResult | None, str | None]:
    cfg = settings.gex
    if not cfg.enabled:
        return None, "GEX disabled"
    currency = cfg.symbols.get(symbol)
    if currency is None:
        return None, f"no liquid options for {symbol}: GEX not applied"
    if gex is None:
        return None, "no GEX snapshot available"
    if gex.currency != currency:
        return None, f"GEX snapshot is for {gex.currency}, expected {currency}"
    if not is_fresh(gex, now, cfg):
        return None, f"GEX snapshot from {gex.ts:%Y-%m-%d %H:%M} UTC is stale"
    return gex, None
