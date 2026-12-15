"""Volume and TPO (time-price-opportunity) profiles, and value-area math.

Design notes
------------
* Volume profiles are accumulated at **tick** resolution, trade by trade, one per
  session. Composites (3D/7D) are sums of session profiles, and any row height can be
  derived later with :meth:`VolumeProfile.binned`. This keeps composites exact when the
  row height changes as ATR changes.
* TPO profiles are rebuilt cheaply from TPO-period bars (default 30m), so they are
  built directly at the analysis row height.
* Row height = ``row_atr_fraction`` x daily ATR, rounded to whole ticks (overridable per
  symbol). Rows are indexed by integers: ``row = floor(price / (tick * row_ticks))``.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

from orderflow.core.models import ZERO, Bar, Side, Trade

_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class RowGrid:
    tick_size: Decimal
    row_ticks: int

    def __post_init__(self) -> None:
        if self.tick_size <= ZERO or self.row_ticks <= 0:
            raise ValueError("tick_size and row_ticks must be positive")

    @property
    def row_size(self) -> Decimal:
        return self.tick_size * self.row_ticks

    def row(self, price: Decimal) -> int:
        return int((price / self.row_size).to_integral_value(rounding=ROUND_FLOOR))

    def row_low(self, row: int) -> Decimal:
        return self.row_size * row

    def row_high(self, row: int) -> Decimal:
        """Exclusive top edge of the row."""
        return self.row_size * (row + 1)

    def row_mid(self, row: int) -> Decimal:
        return self.row_low(row) + self.row_size / 2


def choose_row_ticks(
    atr: Decimal, tick_size: Decimal, fraction: float, override: int | None = None
) -> int:
    if override is not None:
        return override
    raw = (atr * Decimal(str(fraction)) / tick_size).to_integral_value(rounding=ROUND_HALF_UP)
    return max(1, int(raw))


_PROFILE_IDS = itertools.count(1)
_MERGE_CACHE: dict[tuple[tuple[int, int], ...], VolumeProfile] = {}
_MERGE_CACHE_SIZE = 64


class VolumeProfile:
    """Tick-resolution volume at price, split by aggressor side."""

    def __init__(self, tick_size: Decimal) -> None:
        self._uid = next(_PROFILE_IDS)
        self.tick_size = tick_size
        self.buy: dict[int, Decimal] = defaultdict(Decimal)
        self.sell: dict[int, Decimal] = defaultdict(Decimal)
        self.version = 0  # bumped on every change; keys the caches below
        self._binned_cache: dict[tuple[int, int], dict[int, Decimal]] = {}

    def add(self, trade: Trade) -> None:
        tick = int((trade.price / self.tick_size).to_integral_value(rounding=ROUND_HALF_UP))
        side = self.buy if trade.aggressor is Side.BUY else self.sell
        side[tick] += trade.size
        self.version += 1

    def add_many(self, trades: Iterable[Trade]) -> VolumeProfile:
        for t in trades:
            self.add(t)
        return self

    @classmethod
    def merge(cls, profiles: Sequence[VolumeProfile]) -> VolumeProfile:
        """Sum of profiles. Cached: composites of completed sessions are requested on every
        scan but never change (the key includes each profile's version)."""
        if not profiles:
            raise ValueError("nothing to merge")
        key = tuple((p._uid, p.version) for p in profiles)
        hit = _MERGE_CACHE.get(key)
        if hit is not None:
            return hit
        out = cls._merge(profiles)
        if len(_MERGE_CACHE) >= _MERGE_CACHE_SIZE:
            _MERGE_CACHE.pop(next(iter(_MERGE_CACHE)))
        _MERGE_CACHE[key] = out
        return out

    @classmethod
    def _merge(cls, profiles: Sequence[VolumeProfile]) -> VolumeProfile:
        tick = profiles[0].tick_size
        out = cls(tick)
        for p in profiles:
            if p.tick_size != tick:
                raise ValueError("cannot merge profiles with different tick sizes")
            for k, v in p.buy.items():
                out.buy[k] += v
            for k, v in p.sell.items():
                out.sell[k] += v
        return out

    def is_empty(self) -> bool:
        return not self.buy and not self.sell

    def total_volume(self) -> Decimal:
        return sum(self.buy.values(), ZERO) + sum(self.sell.values(), ZERO)

    def binned(self, grid: RowGrid) -> dict[int, Decimal]:
        """Total volume per analysis row."""
        if grid.tick_size != self.tick_size:
            raise ValueError("grid tick size does not match profile")
        key = (self.version, grid.row_ticks)
        cached = self._binned_cache.get(key)
        if cached is not None:
            return dict(cached)
        out: dict[int, Decimal] = defaultdict(Decimal)
        for side in (self.buy, self.sell):
            for tick, vol in side.items():
                out[tick // grid.row_ticks] += vol
        self._binned_cache = {key: dict(out)}  # keep only the latest version
        return dict(out)

    def binned_delta(self, grid: RowGrid) -> dict[int, Decimal]:
        """Buy minus sell volume per analysis row."""
        out: dict[int, Decimal] = defaultdict(Decimal)
        for tick, vol in self.buy.items():
            out[tick // grid.row_ticks] += vol
        for tick, vol in self.sell.items():
            out[tick // grid.row_ticks] -= vol
        return dict(out)


@dataclass(frozen=True, slots=True)
class TPOProfile:
    """Rows -> indexes of the TPO periods that traded there (index 0 = first period)."""

    grid: RowGrid
    rows: Mapping[int, tuple[int, ...]]
    periods: int

    @classmethod
    def build(cls, grid: RowGrid, period_bars: Sequence[Bar]) -> TPOProfile:
        acc: dict[int, list[int]] = defaultdict(list)
        for i, bar in enumerate(period_bars):
            for r in range(grid.row(bar.low), grid.row(bar.high) + 1):
                acc[r].append(i)
        return cls(grid, {r: tuple(v) for r, v in acc.items()}, len(period_bars))

    def counts(self) -> dict[int, Decimal]:
        return {r: Decimal(len(v)) for r, v in self.rows.items()}

    def count(self, row: int) -> int:
        return len(self.rows.get(row, ()))

    @property
    def high_row(self) -> int:
        return max(self.rows)

    @property
    def low_row(self) -> int:
        return min(self.rows)


@dataclass(frozen=True, slots=True)
class ValueArea:
    poc_row: int
    val_row: int
    vah_row: int
    coverage_pct: float  # actual share of total inside VA (>= target unless profile is tiny)

    def prices(self, grid: RowGrid) -> tuple[Decimal, Decimal, Decimal]:
        """(VAL bottom edge, POC mid, VAH top edge)."""
        return grid.row_low(self.val_row), grid.row_mid(self.poc_row), grid.row_high(self.vah_row)


def point_of_control(hist: Mapping[int, Decimal]) -> int:
    """Row with the most activity; ties go to the row nearest the profile's centre."""
    if not hist:
        raise ValueError("empty profile")
    peak = max(hist.values())
    lo, hi = min(hist), max(hist)
    centre = (lo + hi) / 2
    candidates = [r for r, v in hist.items() if v == peak]
    return min(candidates, key=lambda r: (abs(r - centre), r))


def value_area(hist: Mapping[int, Decimal], pct: float) -> ValueArea:
    """Classic CBOT value area: expand from the POC, two rows at a time, toward the side
    with more activity, until ``pct`` percent of the total is enclosed."""
    poc = point_of_control(hist)
    total = sum(hist.values(), ZERO)
    target = total * Decimal(str(pct)) / _HUNDRED
    lo_bound, hi_bound = min(hist), max(hist)
    lo = hi = poc
    inside = hist[poc]

    def block(start: int, step: int, bound: int) -> tuple[Decimal, int]:
        rows = [start + step * k for k in (1, 2) if (start + step * k - bound) * step <= 0]
        return sum((hist.get(r, ZERO) for r in rows), ZERO), len(rows)

    while inside < target and (lo > lo_bound or hi < hi_bound):
        up, n_up = block(hi, 1, hi_bound)
        down, n_down = block(lo, -1, lo_bound)
        if n_up and (up > down or n_down == 0):
            hi += n_up
            inside += up
        elif n_down and (down > up or n_up == 0):
            lo -= n_down
            inside += down
        else:  # tie: take both sides
            hi += n_up
            lo -= n_down
            inside += up + down
    coverage = float(inside / total * _HUNDRED) if total else 0.0
    return ValueArea(poc, lo, hi, coverage)
