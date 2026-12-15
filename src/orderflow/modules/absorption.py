"""Module 5: absorption and iceberg detection.

Absorption (from footprint bars)
--------------------------------
**Bid absorption at a low** (bullish): at a level near the bar's low, aggressive sellers
traded heavily (bid volume of at least ``min_volume_multiple`` x the recent average level
volume, and at least ``min_aggressor_share`` of that level's volume). Yet price did not
trade more than ``max_penetration`` beyond the level, in that bar or in the next
``confirm_bars`` bars. Passive buyers soaked up the selling.

**Ask absorption at a high** (bearish) is the mirror image.

Each event has a status:
  * ``CONFIRMED``: the level held for ``confirm_bars`` subsequent bars;
  * ``PENDING``: holding so far, but not enough bars have closed yet;
  * ``BROKEN``: price went through. The aggressors won, which is evidence of initiative
    rather than absorption, and scoring treats it as a negative.

"Average level volume" is the mean volume per footprint level over the previous
``reference_bars`` bars, which normalises for time of day and activity.

Icebergs (from live L2 + trades)
--------------------------------
At the best bid (or ask) we compare what traded at that price with the most size ever
displayed there. A refill is counted when, after trades at the level, the displayed size
is larger than what should remain (previous size minus traded volume). If at least ``min_executed_multiple`` x the peak displayed size has
traded, the displayed size has refilled at least ``min_refreshes`` times after being
hit, and the level is still in the book, there was hidden or replenishing liquidity.

Limitations: Binance depth arrives as 100ms-aggregated diffs and trades arrive on a
separate stream, so very fast refills are invisible and ordering between the streams is
approximate. Treat an iceberg flag as supporting evidence, not proof. Historical replays
have no L2 data, so iceberg confirmation is ``None`` (unknown) there, never ``False``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import Enum

from orderflow.core.config import AbsorptionSettings, IcebergSettings, PenetrationUnit
from orderflow.core.models import ZERO, Side, Trade
from orderflow.core.orderbook import L2Book
from orderflow.modules.footprint import FootprintBar


class AbsorptionStatus(str, Enum):
    CONFIRMED = "confirmed"
    PENDING = "pending"
    BROKEN = "broken"


@dataclass(frozen=True)
class IcebergEvent:
    resting_side: Side  # BUY = hidden bid (absorbs sellers)
    price: Decimal
    executed: Decimal
    displayed_peak: Decimal
    refreshes: int
    first_ts: datetime
    ts: datetime


@dataclass(frozen=True)
class AbsorptionEvent:
    passive_side: Side  # BUY = passive buyers absorbed aggressive sellers (bullish)
    bar_start: datetime
    level_low: Decimal
    level_high: Decimal
    aggressive_volume: Decimal
    volume_multiple: float  # vs average level volume
    aggressor_share: float
    limit_price: Decimal  # price beyond which the absorption counts as broken
    extreme_after: Decimal  # furthest price reached beyond the level since (low or high)
    bars_held: int
    status: AbsorptionStatus
    iceberg: bool | None  # None = no L2 data available

    def describe(self) -> str:
        who = (
            "buyers absorbed selling"
            if self.passive_side is Side.BUY
            else "sellers absorbed buying"
        )
        ice = {None: "no L2", True: "iceberg seen", False: "no iceberg"}[self.iceberg]
        return (
            f"{self.status.value} absorption at {self.level_low}-{self.level_high}: {who} "
            f"({self.aggressive_volume} aggressive, {self.volume_multiple:.1f}x avg level, "
            f"{self.aggressor_share:.0%} one-sided, held {self.bars_held} bars, {ice})"
        )


# ----------------------------------------------------------------------------- absorption


def average_level_volume(bars: Sequence[FootprintBar]) -> Decimal | None:
    per_bar = [b.volume / len(set(b.bid) | set(b.ask)) for b in bars if b.bid or b.ask]
    return sum(per_bar, ZERO) / len(per_bar) if per_bar else None


def _limit(bar: FootprintBar, row: int, side: Side, cfg: AbsorptionSettings) -> Decimal:
    if cfg.penetration_unit is PenetrationUnit.LEVELS:
        step = bar.row_size * cfg.max_penetration
    else:
        step = bar.tick_size * cfg.max_penetration
    if side is Side.BUY:  # bid absorption: price must not go below level low - step
        return bar.row_price(row) - step
    return bar.row_price(row + 1) + step


def _match_iceberg(
    side: Side,
    low: Decimal,
    high: Decimal,
    start: datetime,
    until: datetime,
    icebergs: Sequence[IcebergEvent] | None,
) -> bool | None:
    if icebergs is None:
        return None
    return any(
        e.resting_side is side and low <= e.price < high and start <= e.ts < until
        for e in icebergs
    )


def detect_absorption(
    bars: Sequence[FootprintBar],
    cfg: AbsorptionSettings,
    icebergs: Sequence[IcebergEvent] | None = None,
    match_window_bars: int = 0,
) -> list[AbsorptionEvent]:
    """At most one event per bar per side (the heaviest qualifying level), oldest first."""
    bars = list(bars)
    events: list[AbsorptionEvent] = []
    first = max(0, len(bars) - cfg.lookback_bars)
    for i in range(first, len(bars)):
        ref = bars[max(0, i - cfg.reference_bars) : i]
        if len(ref) < cfg.min_reference_bars:
            continue
        avg = average_level_volume(ref)
        if not avg:
            continue
        bar = bars[i]
        after = bars[i + 1 : i + 1 + cfg.confirm_bars]
        for side in (Side.BUY, Side.SELL):
            ev = _bar_event(bar, after, side, avg, cfg)
            if ev is None:
                continue
            until_idx = min(len(bars) - 1, i + match_window_bars)
            ice = _match_iceberg(
                side, ev.level_low, ev.level_high, bar.start, bars[until_idx].end, icebergs
            )
            events.append(replace(ev, iceberg=ice))
    return events


def _bar_event(
    bar: FootprintBar,
    after: Sequence[FootprintBar],
    passive: Side,
    avg: Decimal,
    cfg: AbsorptionSettings,
) -> AbsorptionEvent | None:
    if passive is Side.BUY:  # aggressive sellers (bid volume) near the low
        rows = range(bar.low_row, bar.low_row + cfg.extreme_zone_levels)
        hit, other = bar.bid, bar.ask
    else:  # aggressive buyers (ask volume) near the high
        rows = range(bar.high_row - cfg.extreme_zone_levels + 1, bar.high_row + 1)
        hit, other = bar.ask, bar.bid
    best: tuple[Decimal, int] | None = None
    for r in rows:
        vol = hit.get(r, ZERO)
        total = vol + other.get(r, ZERO)
        if not total or vol < avg * Decimal(str(cfg.min_volume_multiple)):
            continue
        if vol / total < Decimal(str(cfg.min_aggressor_share)):
            continue
        if best is None or vol > best[0]:
            best = (vol, r)
    if best is None:
        return None
    vol, row = best
    limit = _limit(bar, row, passive, cfg)
    window = [bar, *after]
    if passive is Side.BUY:
        extreme = min(b.low for b in window)
        broken = extreme < limit
    else:
        extreme = max(b.high for b in window)
        broken = extreme > limit
    if broken:
        status = AbsorptionStatus.BROKEN
    elif len(after) >= cfg.confirm_bars:
        status = AbsorptionStatus.CONFIRMED
    else:
        status = AbsorptionStatus.PENDING
    total = vol + other.get(row, ZERO)
    return AbsorptionEvent(
        passive_side=passive,
        bar_start=bar.start,
        level_low=bar.row_price(row),
        level_high=bar.row_price(row + 1),
        aggressive_volume=vol,
        volume_multiple=float(vol / avg),
        aggressor_share=float(vol / total),
        limit_price=limit,
        extreme_after=extreme,
        bars_held=len(after) if not broken else 0,
        status=status,
        iceberg=None,
    )


@dataclass(frozen=True)
class AbsorptionContext:
    events: tuple[AbsorptionEvent, ...]
    latest_bid_absorption: AbsorptionEvent | None  # bullish, not broken
    latest_ask_absorption: AbsorptionEvent | None  # bearish, not broken
    broken_bid_absorptions: int  # sellers broke through passive buyers (bearish evidence)
    broken_ask_absorptions: int  # buyers broke through passive sellers (bullish evidence)
    l2_available: bool
    reasons: tuple[str, ...]


def build_absorption_context(
    bars: Sequence[FootprintBar],
    cfg: AbsorptionSettings,
    iceberg_cfg: IcebergSettings,
    icebergs: Sequence[IcebergEvent] | None = None,
) -> AbsorptionContext:
    events = detect_absorption(bars, cfg, icebergs, iceberg_cfg.match_window_bars)
    alive = [e for e in events if e.status is not AbsorptionStatus.BROKEN]
    bid = next((e for e in reversed(alive) if e.passive_side is Side.BUY), None)
    ask = next((e for e in reversed(alive) if e.passive_side is Side.SELL), None)

    def broken(side: Side) -> int:
        return sum(
            1 for e in events if e.passive_side is side and e.status is AbsorptionStatus.BROKEN
        )

    broken_bid, broken_ask = broken(Side.BUY), broken(Side.SELL)
    reasons = [e.describe() for e in (bid, ask) if e is not None]
    if not alive:
        reasons.append(f"no holding absorption in the last {cfg.lookback_bars} bars")
    if broken_bid:
        reasons.append(f"{broken_bid} bid absorption(s) broken: sellers pushed through")
    if broken_ask:
        reasons.append(f"{broken_ask} ask absorption(s) broken: buyers pushed through")
    if icebergs is None:
        reasons.append("iceberg check unavailable (no L2 data)")
    return AbsorptionContext(
        tuple(events), bid, ask, broken_bid, broken_ask, icebergs is not None, tuple(reasons)
    )


# ----------------------------------------------------------------------------- icebergs


@dataclass
class _Watch:
    price: Decimal
    displayed_peak: Decimal
    last_size: Decimal
    first_ts: datetime
    executed: Decimal = ZERO
    executed_since_book: Decimal = ZERO
    refreshes: int = 0
    reported: bool = False


class IcebergDetector:
    """Streams trades and book states for one instrument; watches the best bid and ask."""

    def __init__(self, instrument_key: str, cfg: IcebergSettings) -> None:
        self.instrument_key = instrument_key
        self._cfg = cfg
        self._watch: dict[Side, _Watch | None] = {Side.BUY: None, Side.SELL: None}
        self.events: deque[IcebergEvent] = deque(maxlen=cfg.max_events_kept)

    def on_trade(self, trade: Trade) -> None:
        resting = Side.BUY if trade.aggressor is Side.SELL else Side.SELL
        w = self._watch[resting]
        if w is not None and trade.price == w.price:
            w.executed += trade.size
            w.executed_since_book += trade.size

    def on_book(self, book: L2Book, ts: datetime) -> list[IcebergEvent]:
        """Call after each applied book update. Returns newly detected icebergs."""
        new: list[IcebergEvent] = []
        for side, best in ((Side.BUY, book.best_bid()), (Side.SELL, book.best_ask())):
            if best is None:
                self._watch[side] = None
                continue
            w = self._watch[side]
            if w is None or w.price != best.price:
                self._watch[side] = _Watch(best.price, best.size, best.size, ts)
                continue
            # Refill: more is displayed than should remain after the trades since the last
            # book update. This also catches hit-and-refill inside one 100ms diff, where
            # the displayed size looks unchanged.
            if w.executed_since_book > ZERO and best.size > w.last_size - w.executed_since_book:
                w.refreshes += 1
            w.displayed_peak = max(w.displayed_peak, best.size)
            w.last_size = best.size
            w.executed_since_book = ZERO
            if not w.reported and self._qualifies(w):
                w.reported = True
                ev = IcebergEvent(
                    side, w.price, w.executed, w.displayed_peak, w.refreshes, w.first_ts, ts
                )
                self.events.append(ev)
                new.append(ev)
        return new

    def _qualifies(self, w: _Watch) -> bool:
        return (
            w.executed >= w.displayed_peak * Decimal(str(self._cfg.min_executed_multiple))
            and w.refreshes >= self._cfg.min_refreshes
            and w.executed * w.price >= Decimal(str(self._cfg.min_executed_notional))
        )
