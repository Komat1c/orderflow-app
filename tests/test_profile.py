from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from orderflow.core.config import AtrMethod
from orderflow.core.models import Bar, Side
from orderflow.modules.indicators import InsufficientDataError, atr, true_ranges
from orderflow.modules.profile import (
    RowGrid,
    TPOProfile,
    VolumeProfile,
    choose_row_ticks,
    point_of_control,
    value_area,
)

from .conftest import KEY, trade, utc

D = Decimal


def bar(i: int, o: float, h: float, low: float, c: float, interval: str = "session") -> Bar:
    start = utc(2026, 1, 1) + timedelta(days=i)
    return Bar(
        KEY,
        interval,
        start,
        start + timedelta(days=1),
        D(str(o)),
        D(str(h)),
        D(str(low)),
        D(str(c)),
        D(1),
        D(1),
        D(0),
        1,
    )


def hist(values: list[int]) -> dict[int, Decimal]:
    return {i: D(v) for i, v in enumerate(values)}


def test_true_range_and_atr() -> None:
    bars = [bar(0, 10, 12, 9, 11), bar(1, 11, 11.5, 10.5, 11), bar(2, 14, 15, 13, 14)]
    assert true_ranges(bars) == [D(3), D(1), D(4)]  # gap up: |15 - 11| = 4
    assert atr(bars, 3, AtrMethod.SMA) == D(8) / 3
    assert atr(bars, 2, AtrMethod.WILDER) == (D(2) * 1 + D(4)) / 2
    with pytest.raises(InsufficientDataError):
        atr(bars, 4, AtrMethod.SMA)


def test_row_grid() -> None:
    g = RowGrid(D("0.1"), 50)  # 5.0 per row
    assert g.row(D("100.0")) == 20 and g.row(D("104.9")) == 20 and g.row(D("105.0")) == 21
    assert (g.row_low(20), g.row_high(20), g.row_mid(20)) == (D("100.0"), D("105.0"), D("102.50"))
    assert choose_row_ticks(D(2000), D("0.1"), 0.01) == 200
    assert choose_row_ticks(D(1), D("0.1"), 0.01) == 1  # never below one tick
    assert choose_row_ticks(D(2000), D("0.1"), 0.01, override=7) == 7


def test_volume_profile_binning_merge_and_delta() -> None:
    a = VolumeProfile(D("0.1")).add_many(
        [
            trade(utc(2026, 1, 1), "100.0", "2", Side.BUY),
            trade(utc(2026, 1, 1), "100.4", "1", Side.SELL),
        ]
    )
    b = VolumeProfile(D("0.1")).add_many([trade(utc(2026, 1, 1), "100.6", "3", Side.SELL)])
    m = VolumeProfile.merge([a, b])
    g = RowGrid(D("0.1"), 5)
    assert m.binned(g) == {200: D(3), 201: D(3)}
    assert m.binned_delta(g) == {200: D(1), 201: D(-3)}
    assert m.total_volume() == D(6)
    with pytest.raises(ValueError):
        VolumeProfile.merge([a, VolumeProfile(D("0.5"))])


def test_value_area_tie_expands_both_sides() -> None:
    va = value_area(hist([1, 2, 5, 10, 4, 3, 1]), 70)  # total 26, target 18.2
    assert (va.poc_row, va.val_row, va.vah_row) == (3, 1, 5)


def test_value_area_follows_heavier_side() -> None:
    va = value_area(hist([1, 1, 8, 10, 2, 1, 1]), 70)  # down pair 9 > up pair 3
    assert (va.val_row, va.vah_row) == (1, 3)
    assert va.coverage_pct == pytest.approx(19 / 24 * 100)


def test_value_area_at_profile_edge() -> None:
    va = value_area(hist([10, 1, 1, 1]), 90)
    assert va.val_row == 0 and va.vah_row == 2


def test_poc_tie_goes_to_centre() -> None:
    assert point_of_control(hist([5, 1, 5, 1, 1, 1, 5])) == 2  # centre is row 3
    with pytest.raises(ValueError):
        point_of_control({})


def test_tpo_profile_build() -> None:
    g = RowGrid(D(1), 1)
    bars = [bar(0, 10, 12, 10, 11), bar(1, 11, 11, 9, 9)]
    tpo = TPOProfile.build(g, bars)
    assert tpo.rows == {10: (0, 1), 11: (0, 1), 12: (0,), 9: (1,)}
    assert (tpo.high_row, tpo.low_row, tpo.count(10), tpo.count(50)) == (12, 9, 2, 0)
