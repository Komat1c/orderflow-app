from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from orderflow.core.config import FootprintSettings, ValidationError, load_settings
from orderflow.core.models import Instrument, Side
from orderflow.modules.footprint import (
    DivergenceKind,
    FootprintBar,
    FootprintBuilder,
    LargeTradeDetector,
    analyze_bar,
    build_order_flow_context,
    cumulative_delta,
    delta_divergences,
    pivot_lows,
)
from orderflow.pipeline.bars import epoch_buckets

from .conftest import CONFIG_PATH, KEY, trade, utc

D = Decimal
CFG = load_settings(CONFIG_PATH).footprint
T0 = utc(2026, 12, 15, 0, 0)
FIVE = timedelta(minutes=5)


def fb(
    i: int,
    o: float,
    h: float,
    low: float,
    c: float,
    bid: dict[int, float] | None = None,
    ask: dict[int, float] | None = None,
) -> FootprintBar:
    """Footprint bar with row size 1.0 (tick 1, row_ticks 1)."""
    start = T0 + FIVE * i
    return FootprintBar(
        KEY,
        "5m",
        start,
        start + FIVE,
        1,
        D(1),
        D(str(o)),
        D(str(h)),
        D(str(low)),
        D(str(c)),
        {k: D(str(v)) for k, v in (bid or {}).items()},
        {k: D(str(v)) for k, v in (ask or {}).items()},
        1,
        D(0),
        D(0),
        D(0),
        D(0),
        0,
        0,
        (),
    )


def series(lows_highs_deltas: list[tuple[float, float, float]]) -> list[FootprintBar]:
    out = []
    for i, (low, high, delta) in enumerate(lows_highs_deltas):
        ask = {int(low): max(delta, 0) + 1}
        bid = {int(low): max(-delta, 0) + 1}
        out.append(fb(i, (low + high) / 2, high, low, (low + high) / 2, bid, ask))
    return out


# --------------------------------------------------------------------------- builder


def test_builder_accumulates_levels_and_delta(btc: Instrument) -> None:
    b = FootprintBuilder(btc, "5m", epoch_buckets(FIVE), 10, CFG)  # 1.0 per level
    b.on_trade(trade(T0, "100.0", "2", Side.BUY))
    b.on_trade(trade(T0 + timedelta(seconds=10), "100.9", "1", Side.SELL))
    b.on_trade(trade(T0 + timedelta(seconds=20), "99.5", "4", Side.SELL))
    bar = b.partial()
    assert bar is not None
    assert bar.ask == {100: D(2)} and bar.bid == {100: D(1), 99: D(4)}
    assert bar.delta == D(-3) and bar.max_delta == D(2) and bar.min_delta == D(-3)
    assert (bar.high_row, bar.low_row) == (100, 99)
    b.set_row_ticks(50)  # applies to the next bar only
    closed = b.on_trade(trade(T0 + FIVE, "100.0", "1", Side.BUY))
    assert len(closed) == 1 and closed[0].row_ticks == 10
    assert b.partial().row_ticks == 50  # type: ignore[union-attr]
    assert b.on_trade(trade(T0, "100", "1", Side.BUY)) == [] and b.late_trades == 1
    assert len(b.flush_until(T0 + 2 * FIVE)) == 1 and b.partial() is None
    with pytest.raises(ValueError):
        b.set_row_ticks(0)


def test_large_trade_detection_and_cap(btc: Instrument) -> None:
    det = LargeTradeDetector(multiple=10, alpha=0.5, min_notional=1000)
    assert not det.check(trade(T0, "100", "1", Side.BUY))  # seeds the EWMA
    assert det.check(trade(T0, "100", "20", Side.SELL))  # 20 >= 10 x 1, notional 2000
    assert not det.check(trade(T0, "100", "8", Side.BUY))  # EWMA rose to 10.5

    cfg = CFG.model_copy(
        update={
            "large_trade_min_notional": 0,
            "max_large_trades_kept_per_bar": 2,
            "large_trade_ewma_alpha": 0.001,
        }
    )
    b = FootprintBuilder(btc, "5m", epoch_buckets(FIVE), 1, cfg)
    for k, size in enumerate(["0.01", "1", "2", "3", "0.01"]):
        b.on_trade(trade(T0 + timedelta(seconds=k), "100", size, Side.BUY if k % 2 else Side.SELL))
    bar = b.partial()
    assert bar.large_buy_count == 2 and bar.large_sell_count == 1  # type: ignore[union-attr]
    assert [t.size for t in bar.largest_trades] == [D(2), D(3)]  # type: ignore[union-attr]


# --------------------------------------------------------------------------- bar stats


def test_stacked_buy_imbalances_and_auction_flags() -> None:
    # levels 100..105; buyers dominate diagonally on 101-103
    bar = fb(
        0,
        100,
        105,
        100,
        105,
        bid={100: 2, 101: 2, 102: 2, 103: 5, 104: 5, 105: 1},
        ask={100: 1, 101: 9, 102: 7, 103: 6, 104: 2, 105: 3},
    )
    s = analyze_bar(bar, CFG)
    assert s.buy_imbalance_rows == (101, 102, 103)  # 9>=3x2, 7>=3x2, 6>=3x2; 100 has no partner
    assert [(z.side, z.low, z.high, z.levels) for z in s.stacked] == [(Side.BUY, D(101), D(104), 3)]
    assert s.unfinished_high and s.unfinished_low and not s.finished_low_zero_bid
    assert s.delta == D(28 - 17) and not s.bar_delta_divergence
    assert s.poc == D(101)  # 11 at 101 vs 11 at 103: tie goes to the lower level


def test_sell_imbalances_zero_side_and_finished_low() -> None:
    bar = fb(
        0, 105, 105, 100, 100, bid={101: 6, 102: 6, 103: 6, 104: 1}, ask={100: 4, 104: 2, 105: 2}
    )
    s = analyze_bar(bar, CFG)
    assert s.sell_imbalance_rows == (101, 102, 103)  # nothing lifted one level above
    assert s.stacked[0].side is Side.SELL
    assert s.finished_low_zero_bid and not s.unfinished_low
    assert s.bar_delta_divergence is False  # closed down on negative delta: consistent
    tiny = analyze_bar(fb(0, 100, 101, 100, 100, bid={100: 0.001}, ask={101: 10}), CFG)
    assert tiny.sell_imbalance_rows == ()  # below min level volume


def test_bar_delta_divergence() -> None:
    s = analyze_bar(fb(0, 105, 105, 100, 100, bid={100: 1}, ask={102: 5}), CFG)
    assert s.bar_delta_divergence  # closed down while buyers were net aggressive


# --------------------------------------------------------------------------- series


def test_cumulative_delta_with_session_reset() -> None:
    bars = series([(100, 101, 2), (100, 101, -1), (100, 101, 3)])
    assert cumulative_delta(bars) == [D(2), D(1), D(4)]
    assert cumulative_delta(bars, [bars[2].start]) == [D(2), D(1), D(3)]


def test_pivot_lows() -> None:
    lows = [D(x) for x in [10, 9, 8, 9, 10, 7, 8]]
    assert pivot_lows(lows, 2, 1) == [2, 5]
    assert pivot_lows(lows, 2, 0) == [2, 5]
    assert pivot_lows(lows, 3, 1) == [5]


def test_bullish_divergence_lower_low_higher_cvd() -> None:
    cfg = CFG.model_copy(update={"pivot_left_bars": 2, "pivot_right_bars": 1})
    bars = series(
        [
            (105, 110, -1),
            (103, 108, -5),
            (100, 104, -6),
            (102, 106, 2),
            (101, 105, 6),
            (99, 103, 1),
            (101, 106, 3),
        ]
    )
    divs = delta_divergences(bars, cfg)
    assert [d.kind for d in divs] == [DivergenceKind.BULLISH]
    d = divs[0]
    assert (d.first_price, d.second_price) == (D(100), D(99)) and d.second_cvd > d.first_cvd
    assert "bullish" in d.describe()
    # same prices, but CVD makes a lower low too: no divergence
    weak = series(
        [
            (105, 110, -1),
            (103, 108, -5),
            (100, 104, -6),
            (102, 106, 2),
            (101, 105, -1),
            (99, 103, -4),
            (101, 106, 3),
        ]
    )
    assert delta_divergences(weak, cfg) == []


def test_bearish_divergence() -> None:
    cfg = CFG.model_copy(update={"pivot_left_bars": 2, "pivot_right_bars": 1})
    bars = series(
        [
            (95, 100, 1),
            (97, 102, 5),
            (99, 105, 6),
            (96, 103, -2),
            (97, 104, -6),
            (99, 106, -1),
            (95, 101, -3),
        ]
    )
    assert [d.kind for d in delta_divergences(bars, cfg)] == [DivergenceKind.BEARISH]


def test_order_flow_context_summarises_session() -> None:
    bars = [
        fb(0, 100, 105, 100, 105, bid={100: 2, 101: 2, 102: 2}, ask={101: 9, 102: 7, 103: 6}),
        fb(1, 105, 105, 104, 104, bid={104: 1}, ask={105: 1}),
    ]
    ctx = build_order_flow_context(bars, bars[1].start, CFG)
    assert ctx.bars == 1 and ctx.session_cvd == D(0) and ctx.stacked_buy_zones == ()
    full = build_order_flow_context(bars, bars[0].start, CFG)
    assert full.session_cvd == D(16)  # asks 22 - bids 6 and len(full.stacked_buy_zones) == 1
    assert any("stacked buy" in r for r in full.reasons)


def test_config_guards() -> None:
    raw = CFG.model_dump()
    with pytest.raises(ValidationError):
        FootprintSettings.model_validate({**raw, "imbalance_ratio": 1.0})
    with pytest.raises(ValidationError):
        FootprintSettings.model_validate({**raw, "keep_bars": 10})
