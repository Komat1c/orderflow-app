from __future__ import annotations

from datetime import date, time, timedelta
from decimal import Decimal

import pytest

from orderflow.core.config import load_settings
from orderflow.core.models import Bar, Side
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.amt import (
    DayType,
    LowBehavior,
    MarketState,
    OpeningType,
    ProfileLevels,
    ValueLocation,
    assess_low_auction,
    classify_day_type,
    classify_market_state,
    classify_opening,
    opening_window_start,
    poor_extremes,
    single_print_zones,
    tails,
)
from orderflow.modules.profile import RowGrid, TPOProfile

from .conftest import CONFIG_PATH, KEY, utc

D = Decimal
S = load_settings(CONFIG_PATH)
GRID = RowGrid(D(1), 1)


def pbar(
    i: int,
    low: float,
    high: float,
    o: float | None = None,
    c: float | None = None,
    minutes: int = 30,
) -> Bar:
    start = utc(2026, 12, 14, 22) + timedelta(minutes=minutes * i)
    o = low if o is None else o
    c = high if c is None else c
    return Bar(
        KEY,
        f"{minutes}m",
        start,
        start + timedelta(minutes=minutes),
        D(str(o)),
        D(str(high)),
        D(str(low)),
        D(str(c)),
        D(1),
        D(1),
        D(0),
        1,
    )


def levels(val: float, vah: float, low: float = 0, high: float = 1e9) -> ProfileLevels:
    d = D
    return ProfileLevels(
        d(str(high)),
        d(str(low)),
        d(str((val + vah) / 2)),
        d(str(vah)),
        d(str(val)),
        d(0),
        d(0),
        d(0),
    )


# --------------------------------------------------------------------------- structure


def test_tails_single_prints_and_poor_extremes() -> None:
    # Period 0 spans 100-110 (selling tail at the top), period 1 rotates 95-103,
    # period 2 rotates 95-103, period 3 prints alone at 90-92 after a gap (buying tail).
    bars = [pbar(0, 100, 110), pbar(1, 95, 103), pbar(2, 95, 103), pbar(3, 90, 93)]
    tpo = TPOProfile.build(GRID, bars)
    upper, lower = tails(tpo)
    assert upper == 7  # 104..110 printed once
    assert lower == 4  # 90..93 printed once; 94 empty stops the run
    assert poor_extremes(tpo, upper, lower, 2) == (False, False)
    flat = TPOProfile.build(GRID, [pbar(0, 95, 100), pbar(1, 95, 100)])
    assert tails(flat) == (0, 0)
    assert poor_extremes(flat, 0, 0, 2) == (True, True)


def test_internal_single_prints_found_between_distributions() -> None:
    bars = [
        pbar(0, 100, 105),
        pbar(1, 100, 105),
        pbar(2, 105, 115),
        pbar(3, 112, 118),
        pbar(4, 112, 118),
    ]
    tpo = TPOProfile.build(GRID, bars)
    upper, lower = tails(tpo)
    assert (upper, lower) == (0, 0)
    assert single_print_zones(tpo, upper, lower, 2) == [(106, 111)]


def test_single_print_zone_touching_top_of_scan_range() -> None:
    bars = [pbar(0, 100, 101), pbar(1, 100, 101), pbar(2, 100, 104), pbar(3, 104, 104)]
    tpo = TPOProfile.build(GRID, bars)
    assert tails(tpo) == (0, 0)
    assert single_print_zones(tpo, 0, 0, 2) == [(102, 103)]


# --------------------------------------------------------------------------- day type


@pytest.mark.parametrize(
    ("high", "low", "close", "ib", "single_rows", "expected"),
    [
        (100, 99.8, 99.9, (100, 99.8), 0, DayType.NON_TREND),
        (110, 90, 100, (102, 98), 0, DayType.NEUTRAL_CENTER),
        (110, 90, 109, (102, 98), 0, DayType.NEUTRAL_EXTREME),
        (110, 99, 105, (110, 100), 0, DayType.NORMAL),
        (120, 98, 119, (102, 98), 0, DayType.TREND),
        (120, 98, 108, (102, 98), 0, DayType.NORMAL_VARIATION),
        (120, 98, 119, (102, 98), 4, DayType.DOUBLE_DISTRIBUTION_TREND),
    ],
)
def test_day_types(high, low, close, ib, single_rows, expected) -> None:  # type: ignore[no-untyped-def]
    got, reasons = classify_day_type(
        D(str(high)),
        D(str(low)),
        D(str(close)),
        D(str(ib[0])),
        D(str(ib[1])),
        D(10),
        single_rows,
        S.amt.day_type,
    )
    assert got is expected, reasons


# --------------------------------------------------------------------------- opening type

ATR = D(1000)  # thresholds: drive 150, max adverse 50, first move 50, reverse 50, tol 50


def path(prices: list[tuple[float, float, float, float]]) -> list[Bar]:
    return [pbar(i, low, high, o, c, minutes=5) for i, (o, high, low, c) in enumerate(prices)]


def test_open_drive() -> None:
    bars = path([(100000, 100060, 99980, 100050), (100050, 100200, 100040, 100190)])
    assert classify_opening(bars, ATR, [], S.amt.opening)[:2] == (OpeningType.OPEN_DRIVE, Side.BUY)


def test_open_test_drive_needs_a_reference_test() -> None:
    bars = path(
        [
            (100000, 100010, 99880, 99900),
            (99900, 100100, 99890, 100090),
            (100090, 100250, 100080, 100240),
        ]
    )
    with_ref = classify_opening(bars, ATR, [D(99900)], S.amt.opening)
    assert with_ref[:2] == (OpeningType.OPEN_TEST_DRIVE, Side.BUY)
    without_ref = classify_opening(bars, ATR, [D(99000)], S.amt.opening)
    assert without_ref[0] is OpeningType.OPEN_REJECTION_REVERSE


def test_open_rejection_reverse() -> None:
    bars = path([(100000, 100100, 99990, 100090), (100090, 100095, 99920, 99930)])
    assert classify_opening(bars, ATR, [], S.amt.opening)[:2] == (
        OpeningType.OPEN_REJECTION_REVERSE,
        Side.SELL,
    )


def test_open_auction_and_empty() -> None:
    bars = path([(100000, 100040, 99960, 100010), (100010, 100030, 99970, 99990)])
    assert classify_opening(bars, ATR, [], S.amt.opening)[0] is OpeningType.OPEN_AUCTION
    assert classify_opening([], ATR, [], S.amt.opening)[0] is OpeningType.UNKNOWN


def test_opening_anchor_time(cairo: SessionCalendar) -> None:
    session = cairo.session(date(2026, 12, 15))
    assert opening_window_start(session, cairo.tz, S.amt.opening) == session.start
    us_open = S.amt.opening.model_copy(update={"anchor_time": time(16, 30)})
    assert opening_window_start(session, cairo.tz, us_open) == utc(2026, 12, 15, 14, 30)


# --------------------------------------------------------------------------- market state


def test_market_state() -> None:
    overlapping = [levels(100, 110), levels(102, 112), levels(99, 109)]
    assert classify_market_state(overlapping, GRID, S.amt.market_state)[0] is MarketState.BALANCE
    falling = [levels(120, 130), levels(110, 119), levels(100, 108)]
    assert classify_market_state(falling, GRID, S.amt.market_state)[0] is MarketState.IMBALANCE_DOWN
    rising = list(reversed(falling))
    assert classify_market_state(rising, GRID, S.amt.market_state)[0] is MarketState.IMBALANCE_UP


# --------------------------------------------------------------------------- low auction

COMPOSITE = levels(val=100, vah=120)


def test_responsive_rejection_of_the_low() -> None:
    bars = [pbar(0, 101, 105, c=102), pbar(1, 95, 103, c=101), pbar(2, 100, 104, c=103)]
    low = assess_low_auction(D(98), COMPOSITE, bars, D(103), S.amt.acceptance)
    assert low.behavior is LowBehavior.RESPONSIVE and low.reclaimed_low and low.reclaimed_val
    assert low.location is ValueLocation.INSIDE_VALUE


def test_initiative_acceptance_below_the_low() -> None:
    bars = [pbar(0, 97, 101, c=97.5), pbar(1, 94, 98, c=95), pbar(2, 93, 96, c=94)]
    low = assess_low_auction(D(98), COMPOSITE, bars, D(94), S.amt.acceptance)
    assert low.behavior is LowBehavior.INITIATIVE and not low.reclaimed_low
    assert low.periods_closed_below == 3 and low.location is ValueLocation.BELOW_VALUE


def test_not_tested_and_undetermined() -> None:
    above = [pbar(0, 99, 105)]
    assert (
        assess_low_auction(D(98), COMPOSITE, above, D(104), S.amt.acceptance).behavior
        is LowBehavior.NOT_TESTED
    )
    one_close_below = [pbar(0, 96, 100, c=97)]
    assert (
        assess_low_auction(D(98), COMPOSITE, one_close_below, D(97), S.amt.acceptance).behavior
        is LowBehavior.UNDETERMINED
    )
