"""Module 2: Auction Market Theory context.

Everything here is a pure function of session data, so it is deterministic and easy to
test. Each classifier also returns plain-English ``reasons`` for the decision log.

Conventions
-----------
* "Value" for the 3D/7D windows is the composite of the last N **completed** sessions,
  that is, value already established before today. Today's activity is judged against it.
* Day type and opening type follow Dalton's taxonomy, implemented as explicit,
  configurable heuristics. They are approximations of a discretionary read, not
  ground truth; every threshold is in ``settings.yaml``.
* Crypto has no exchange open. The "open" is the Cairo session start, unless
  ``amt.opening.anchor_time`` moves it (e.g. to the US cash open).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from itertools import pairwise
from zoneinfo import ZoneInfo

from orderflow.core.config import (
    AcceptanceSettings,
    AmtSettings,
    DayTypeSettings,
    MarketStateSettings,
    OpeningSettings,
    ProfileSettings,
)
from orderflow.core.models import Bar, Side
from orderflow.core.sessions import Session
from orderflow.modules.profile import RowGrid, TPOProfile, ValueArea, VolumeProfile, value_area


class DayType(str, Enum):
    NON_TREND = "non_trend"
    NORMAL = "normal"
    NORMAL_VARIATION = "normal_variation"
    TREND = "trend"
    DOUBLE_DISTRIBUTION_TREND = "double_distribution_trend"
    NEUTRAL_CENTER = "neutral_center"
    NEUTRAL_EXTREME = "neutral_extreme"


class OpeningType(str, Enum):
    OPEN_DRIVE = "open_drive"
    OPEN_TEST_DRIVE = "open_test_drive"
    OPEN_REJECTION_REVERSE = "open_rejection_reverse"
    OPEN_AUCTION = "open_auction"
    UNKNOWN = "unknown"  # not enough bars yet


class MarketState(str, Enum):
    BALANCE = "balance"
    IMBALANCE_UP = "imbalance_up"
    IMBALANCE_DOWN = "imbalance_down"


class ValueLocation(str, Enum):
    BELOW_VALUE = "below_value"
    INSIDE_VALUE = "inside_value"
    ABOVE_VALUE = "above_value"


class LowBehavior(str, Enum):
    NOT_TESTED = "not_tested"
    RESPONSIVE = "responsive"  # probe below the low was rejected: buyers responded
    INITIATIVE = "initiative"  # time is building below the low: sellers accepted
    UNDETERMINED = "undetermined"


# ----------------------------------------------------------------------------- inputs


@dataclass(frozen=True)
class SessionData:
    """Raw material for one Cairo session."""

    session: Session
    volume: VolumeProfile
    tpo_bars: tuple[Bar, ...]  # profile.tpo_period bars, oldest first
    opening_bars: tuple[Bar, ...]  # amt.opening.bar_interval bars, oldest first

    def __post_init__(self) -> None:
        if not self.tpo_bars:
            raise ValueError(f"session {self.session.session_date} has no TPO bars")

    @property
    def high(self) -> Decimal:
        return max(b.high for b in self.tpo_bars)

    @property
    def low(self) -> Decimal:
        return min(b.low for b in self.tpo_bars)

    @property
    def open(self) -> Decimal:
        return self.tpo_bars[0].open

    @property
    def close(self) -> Decimal:
        return self.tpo_bars[-1].close


# ----------------------------------------------------------------------------- outputs


@dataclass(frozen=True)
class ProfileLevels:
    """Key prices of a profile (session or composite)."""

    high: Decimal
    low: Decimal
    poc: Decimal
    vah: Decimal
    val: Decimal
    tpo_poc: Decimal
    tpo_vah: Decimal
    tpo_val: Decimal

    def location_of(self, price: Decimal) -> ValueLocation:
        if price < self.val:
            return ValueLocation.BELOW_VALUE
        if price > self.vah:
            return ValueLocation.ABOVE_VALUE
        return ValueLocation.INSIDE_VALUE


@dataclass(frozen=True)
class SessionStructure:
    session_date: date
    provisional: bool  # True while the session is still trading
    levels: ProfileLevels
    open: Decimal
    close: Decimal
    ib_high: Decimal
    ib_low: Decimal
    upper_tail_rows: int
    lower_tail_rows: int
    excess_high: bool
    excess_low: bool
    poor_high: bool
    poor_low: bool
    single_prints: tuple[tuple[Decimal, Decimal], ...]  # (low, high) price zones
    day_type: DayType
    opening_type: OpeningType
    opening_direction: Side | None
    reasons: tuple[str, ...] = field(default=())


@dataclass(frozen=True)
class LowAuction:
    reference_low: Decimal
    location: ValueLocation  # last price vs composite value
    behavior: LowBehavior
    periods_closed_below: int
    reclaimed_low: bool  # traded below the reference low, now back above it
    reclaimed_val: bool  # traded below composite VAL this session, now back above it
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class WindowContext:
    sessions: int
    composite: ProfileLevels
    state: MarketState
    low_auction: LowAuction
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class AuctionContext:
    instrument_key: str
    grid: RowGrid
    current: SessionStructure
    prior: SessionStructure
    windows: tuple[WindowContext, ...]


# ----------------------------------------------------------------------------- profile levels


def profile_levels(
    volume: VolumeProfile, tpo: TPOProfile, grid: RowGrid, va_pct: float
) -> ProfileLevels:
    if volume.is_empty():
        raise ValueError("volume profile is empty")
    vol_va: ValueArea = value_area(volume.binned(grid), va_pct)
    tpo_va: ValueArea = value_area(tpo.counts(), va_pct)
    val, poc, vah = vol_va.prices(grid)
    t_val, t_poc, t_vah = tpo_va.prices(grid)
    return ProfileLevels(
        high=grid.row_high(tpo.high_row),
        low=grid.row_low(tpo.low_row),
        poc=poc,
        vah=vah,
        val=val,
        tpo_poc=t_poc,
        tpo_vah=t_vah,
        tpo_val=t_val,
    )


# ----------------------------------------------------------------------------- structure


def tails(tpo: TPOProfile) -> tuple[int, int]:
    """(upper, lower) count of single-TPO rows running in from each extreme."""
    if tpo.periods < 2 or max((len(v) for v in tpo.rows.values()), default=0) < 2:
        return 0, 0
    hi, lo = tpo.high_row, tpo.low_row
    upper = 0
    r = hi
    while r > lo and tpo.count(r) == 1:
        upper += 1
        r -= 1
    lower = 0
    r = lo
    while r < hi - upper and tpo.count(r) == 1:
        lower += 1
        r += 1
    return upper, lower


def single_print_zones(
    tpo: TPOProfile, upper_tail: int, lower_tail: int, min_rows: int
) -> list[tuple[int, int]]:
    """Internal runs of single-TPO rows (tails excluded), as (low_row, high_row)."""
    zones: list[tuple[int, int]] = []
    start: int | None = None
    top = tpo.high_row - upper_tail
    for r in range(tpo.low_row + lower_tail, top + 1):
        single = tpo.count(r) == 1
        if single and start is None:
            start = r
        if (not single or r == top) and start is not None:
            end = r if single else r - 1
            if end - start + 1 >= min_rows:
                zones.append((start, end))
            start = None
    return zones


def poor_extremes(
    tpo: TPOProfile, upper_tail: int, lower_tail: int, min_tpos: int
) -> tuple[bool, bool]:
    poor_high = upper_tail == 0 and tpo.count(tpo.high_row) >= min_tpos
    poor_low = lower_tail == 0 and tpo.count(tpo.low_row) >= min_tpos
    return poor_high, poor_low


def initial_balance(tpo_bars: Sequence[Bar], periods: int) -> tuple[Decimal, Decimal]:
    ib = tpo_bars[:periods]
    return max(b.high for b in ib), min(b.low for b in ib)


def classify_day_type(
    high: Decimal,
    low: Decimal,
    close: Decimal,
    ib_high: Decimal,
    ib_low: Decimal,
    atr: Decimal,
    internal_single_rows: int,
    cfg: DayTypeSettings,
) -> tuple[DayType, list[str]]:
    day_range = high - low
    ib_range = ib_high - ib_low
    ext_up, ext_down = high > ib_high, low < ib_low
    pos = float((close - low) / day_range) if day_range else 0.5
    near_high = pos >= 1 - cfg.close_extreme_fraction
    near_low = pos <= cfg.close_extreme_fraction
    ratio = float(day_range / ib_range) if ib_range else float("inf")
    facts = f"range={day_range} IB={ib_range} ratio={ratio:.2f} close_pos={pos:.2f}"

    if day_range <= atr * Decimal(str(cfg.nontrend_max_range_atr)):
        return DayType.NON_TREND, [
            f"non-trend: range below {cfg.nontrend_max_range_atr} ATR ({facts})"
        ]
    if ext_up and ext_down:
        if near_high or near_low:
            return DayType.NEUTRAL_EXTREME, [
                f"neutral extreme: IB broken both ways, close at extreme ({facts})"
            ]
        return DayType.NEUTRAL_CENTER, [
            f"neutral center: IB broken both ways, close mid-range ({facts})"
        ]
    if ratio <= cfg.normal_max_range_ib_ratio:
        return DayType.NORMAL, [f"normal: wide IB contains the day ({facts})"]
    if internal_single_rows >= cfg.double_distribution_min_single_rows:
        return DayType.DOUBLE_DISTRIBUTION_TREND, [
            f"double distribution: {internal_single_rows} single-print rows split the profile ({facts})"
        ]
    trending_close = (ext_up and near_high) or (ext_down and near_low)
    if ratio >= cfg.trend_min_range_ib_ratio and trending_close:
        return DayType.TREND, [f"trend: one-sided extension, close at extreme ({facts})"]
    return DayType.NORMAL_VARIATION, [f"normal variation: one-sided IB extension ({facts})"]


def opening_window_start(session: Session, tz: ZoneInfo, cfg: OpeningSettings) -> datetime:
    if cfg.anchor_time is None:
        return session.start
    local_day = session.start.astimezone(tz).date()
    for day in (local_day, local_day + timedelta(days=1)):
        candidate = datetime.combine(day, cfg.anchor_time, tzinfo=tz).astimezone(
            session.start.tzinfo
        )
        if session.contains(candidate):
            return candidate
    raise ValueError(f"anchor_time {cfg.anchor_time} not inside session {session.session_date}")


def classify_opening(
    bars: Sequence[Bar],
    atr: Decimal,
    references: Sequence[Decimal],
    cfg: OpeningSettings,
) -> tuple[OpeningType, Side | None, list[str]]:
    """Dalton opening types from the bars of the opening window.

    references: prior-session levels (high, low, VAH, VAL) that an open-test-drive tests.
    """
    if not bars:
        return OpeningType.UNKNOWN, None, ["no bars in opening window"]
    k = Decimal
    open_px = bars[0].open
    end_px = bars[-1].close
    net = end_px - open_px
    max_up = max(b.high for b in bars) - open_px
    max_down = open_px - min(b.low for b in bars)
    drive_min = atr * k(str(cfg.drive_min_atr))
    first_min = atr * k(str(cfg.first_move_min_atr))
    tol = atr * k(str(cfg.reference_tolerance_atr))

    first_side: Side | None = None
    for b in bars:
        if b.high - open_px >= first_min and open_px - b.low >= first_min:
            break  # both thresholds crossed in one bar: order unknown
        if b.high - open_px >= first_min:
            first_side = Side.BUY
            break
        if open_px - b.low >= first_min:
            first_side = Side.SELL
            break

    facts = f"open={open_px} end={end_px} up={max_up} down={max_down} ATR={atr:.2f}"
    if abs(net) >= drive_min:
        direction = Side.BUY if net > 0 else Side.SELL
        adverse = max_down if direction is Side.BUY else max_up
        if adverse <= atr * k(str(cfg.drive_max_adverse_atr)):
            return (
                OpeningType.OPEN_DRIVE,
                direction,
                [f"open-drive {direction.value}: no meaningful test against it ({facts})"],
            )
        if first_side is direction.opposite:
            extreme = open_px - max_down if direction is Side.BUY else open_px + max_up
            tested = [
                r
                for r in references
                if (direction is Side.BUY and r < open_px and extreme <= r + tol)
                or (direction is Side.SELL and r > open_px and extreme >= r - tol)
            ]
            if tested:
                return (
                    OpeningType.OPEN_TEST_DRIVE,
                    direction,
                    [
                        f"open-test-drive {direction.value}: tested reference {tested[0]} then drove ({facts})"
                    ],
                )
    if first_side is not None:
        reversed_through = (
            net <= -atr * k(str(cfg.reverse_min_atr))
            if first_side is Side.BUY
            else net >= atr * k(str(cfg.reverse_min_atr))
        )
        if reversed_through:
            direction = first_side.opposite
            return (
                OpeningType.OPEN_REJECTION_REVERSE,
                direction,
                [
                    f"open-rejection-reverse: first move {first_side.value} rejected, back through open ({facts})"
                ],
            )
    return OpeningType.OPEN_AUCTION, None, [f"open-auction: rotation around the open ({facts})"]


def build_session_structure(
    data: SessionData,
    grid: RowGrid,
    atr: Decimal,
    prior: ProfileLevels | None,
    tz: ZoneInfo,
    profile_cfg: ProfileSettings,
    amt_cfg: AmtSettings,
    provisional: bool,
) -> SessionStructure:
    tpo = TPOProfile.build(grid, data.tpo_bars)
    levels = profile_levels(data.volume, tpo, grid, profile_cfg.value_area_pct)
    upper, lower = tails(tpo)
    poor_high, poor_low = poor_extremes(tpo, upper, lower, profile_cfg.poor_extreme_min_tpos)
    zones = single_print_zones(tpo, upper, lower, profile_cfg.single_print_min_rows)
    ib_high, ib_low = initial_balance(data.tpo_bars, profile_cfg.initial_balance_periods)
    longest_zone = max((hi - lo + 1 for lo, hi in zones), default=0)
    day_type, day_reasons = classify_day_type(
        data.high, data.low, data.close, ib_high, ib_low, atr, longest_zone, amt_cfg.day_type
    )

    win_start = opening_window_start(data.session, tz, amt_cfg.opening)
    win_end = win_start + timedelta(minutes=amt_cfg.opening.window_minutes)
    window = [b for b in data.opening_bars if win_start <= b.start and b.end <= win_end]
    complete_window = bool(window) and window[-1].end >= win_end
    refs = [prior.high, prior.low, prior.vah, prior.val] if prior else []
    if complete_window:
        opening, direction, open_reasons = classify_opening(window, atr, refs, amt_cfg.opening)
    else:
        opening, direction, open_reasons = (
            OpeningType.UNKNOWN,
            None,
            ["opening window not complete"],
        )

    reasons = [*day_reasons, *open_reasons]
    if upper >= profile_cfg.min_tail_rows:
        reasons.append(f"excess high: {upper}-row selling tail")
    if lower >= profile_cfg.min_tail_rows:
        reasons.append(f"excess low: {lower}-row buying tail")
    if poor_low:
        reasons.append("poor low: flat bottom, auction unfinished")
    if poor_high:
        reasons.append("poor high: flat top, auction unfinished")
    return SessionStructure(
        session_date=data.session.session_date,
        provisional=provisional,
        levels=levels,
        open=data.open,
        close=data.close,
        ib_high=ib_high,
        ib_low=ib_low,
        upper_tail_rows=upper,
        lower_tail_rows=lower,
        excess_high=upper >= profile_cfg.min_tail_rows,
        excess_low=lower >= profile_cfg.min_tail_rows,
        poor_high=poor_high,
        poor_low=poor_low,
        single_prints=tuple((grid.row_low(lo), grid.row_high(hi)) for lo, hi in zones),
        day_type=day_type,
        opening_type=opening,
        opening_direction=direction,
        reasons=tuple(reasons),
    )


# ----------------------------------------------------------------------------- windows


def composite_levels(
    sessions: Sequence[SessionData], grid: RowGrid, va_pct: float
) -> ProfileLevels:
    volume = VolumeProfile.merge([s.volume for s in sessions])
    tpo = TPOProfile.build(grid, [b for s in sessions for b in s.tpo_bars])
    return profile_levels(volume, tpo, grid, va_pct)


def va_overlap(a: ProfileLevels, b: ProfileLevels, min_width: Decimal) -> float:
    overlap = min(a.vah, b.vah) - max(a.val, b.val)
    width = max(min(a.vah - a.val, b.vah - b.val), min_width)
    return max(0.0, float(overlap / width))


def classify_market_state(
    session_levels: Sequence[ProfileLevels], grid: RowGrid, cfg: MarketStateSettings
) -> tuple[MarketState, list[str]]:
    """Balance when consecutive value areas mostly overlap; otherwise value is migrating."""
    if len(session_levels) < 2:
        return MarketState.BALANCE, ["single session: treated as balance"]
    overlaps = [va_overlap(a, b, grid.row_size) for a, b in pairwise(session_levels)]
    balanced = sum(1 for o in overlaps if o >= cfg.va_overlap_min) / len(overlaps)
    shift = (session_levels[-1].vah + session_levels[-1].val) - (
        session_levels[0].vah + session_levels[0].val
    )
    facts = f"overlapping pairs={balanced:.0%}, overlaps={[round(o, 2) for o in overlaps]}"
    if balanced >= cfg.balance_min_fraction:
        return MarketState.BALANCE, [f"balance: value areas overlap ({facts})"]
    state = MarketState.IMBALANCE_UP if shift > 0 else MarketState.IMBALANCE_DOWN
    return state, [f"{state.value}: value migrating ({facts})"]


def assess_low_auction(
    reference_low: Decimal,
    composite: ProfileLevels,
    current_tpo_bars: Sequence[Bar],
    last_price: Decimal,
    cfg: AcceptanceSettings,
) -> LowAuction:
    """Is the market accepting (initiative) or rejecting (responsive) prices below the low?"""
    location = composite.location_of(last_price)
    probe_idx = next((i for i, b in enumerate(current_tpo_bars) if b.low < reference_low), None)
    traded_below_val = any(b.low < composite.val for b in current_tpo_bars)
    reclaimed_val = traded_below_val and last_price >= composite.val
    if probe_idx is None:
        return LowAuction(
            reference_low,
            location,
            LowBehavior.NOT_TESTED,
            0,
            False,
            reclaimed_val,
            (f"low {reference_low} not traded below this session",),
        )
    after = current_tpo_bars[probe_idx:]
    closed_below = sum(1 for b in after if b.close < reference_low)
    reclaimed = last_price > reference_low
    facts = f"periods closed below={closed_below}, last={last_price}, low={reference_low}"
    if reclaimed and closed_below < cfg.min_periods_closed_beyond:
        behavior = LowBehavior.RESPONSIVE
        why = f"responsive: probe below the low rejected, price back above ({facts})"
    elif not reclaimed and closed_below >= cfg.min_periods_closed_beyond:
        behavior = LowBehavior.INITIATIVE
        why = f"initiative: time building below the low, acceptance ({facts})"
    else:
        behavior = LowBehavior.UNDETERMINED
        why = f"undetermined: mixed evidence ({facts})"
    reasons = [why]
    if reclaimed_val:
        reasons.append(f"reclaimed composite VAL {composite.val}")
    return LowAuction(
        reference_low, location, behavior, closed_below, reclaimed, reclaimed_val, tuple(reasons)
    )


def analyze_auction(
    instrument_key: str,
    completed: Sequence[SessionData],
    current: SessionData,
    reference_lows: Mapping[int, Decimal],
    last_price: Decimal,
    atr: Decimal,
    grid: RowGrid,
    tz: ZoneInfo,
    profile_cfg: ProfileSettings,
    amt_cfg: AmtSettings,
) -> AuctionContext:
    """Full auction context for one instrument at one moment.

    ``completed`` must hold at least ``max(reference_lows) + 1`` sessions (oldest first):
    the windows themselves plus one earlier session, so that every session has a prior.
    """
    longest = max(reference_lows)
    if len(completed) < longest + 1:
        raise ValueError(f"need {longest + 1} completed sessions, got {len(completed)}")

    structures: list[SessionStructure] = []
    prior_levels: ProfileLevels | None = None
    for data in completed[-(longest + 1) :]:
        s = build_session_structure(data, grid, atr, prior_levels, tz, profile_cfg, amt_cfg, False)
        structures.append(s)
        prior_levels = s.levels
    current_struct = build_session_structure(
        current, grid, atr, prior_levels, tz, profile_cfg, amt_cfg, True
    )

    windows = []
    for n, ref_low in sorted(reference_lows.items()):
        sessions = completed[-n:]
        comp = composite_levels(sessions, grid, profile_cfg.value_area_pct)
        state, state_reasons = classify_market_state(
            [s.levels for s in structures[-n:]], grid, amt_cfg.market_state
        )
        low = assess_low_auction(ref_low, comp, current.tpo_bars, last_price, amt_cfg.acceptance)
        windows.append(WindowContext(n, comp, state, low, (*state_reasons, *low.reasons)))
    return AuctionContext(instrument_key, grid, current_struct, structures[-1], tuple(windows))
