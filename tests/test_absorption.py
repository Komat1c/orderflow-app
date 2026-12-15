from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from orderflow.core.config import (
    AbsorptionSettings,
    PenetrationUnit,
    ValidationError,
    load_settings,
)
from orderflow.core.models import BookLevel, BookUpdate, Instrument, Side
from orderflow.core.orderbook import L2Book
from orderflow.modules.absorption import (
    AbsorptionStatus,
    IcebergDetector,
    IcebergEvent,
    build_absorption_context,
    detect_absorption,
)
from orderflow.modules.footprint import FootprintBar, FootprintBuilder
from orderflow.pipeline.bars import epoch_buckets

from .conftest import CONFIG_PATH, KEY, trade
from .test_footprint import FIVE, T0, fb

D = Decimal
S = load_settings(CONFIG_PATH)
CFG, ICE = S.absorption, S.iceberg


def normal(i: int) -> FootprintBar:
    """Two units on each of levels 100-104: average level volume = 2."""
    return fb(
        i,
        102,
        104,
        100,
        102,
        bid={r: 1 for r in range(100, 105)},
        ask={r: 1 for r in range(100, 105)},
    )


def reference() -> list[FootprintBar]:
    return [normal(i) for i in range(6)]


def selling_into_bid(i: int) -> FootprintBar:
    """20 aggressive sells at the 100 level; it holds."""
    return fb(i, 103, 104, 100, 101, bid={100: 20, 101: 1}, ask={100: 2, 102: 2, 104: 1})


def holds(i: int, low: float = 100.5) -> FootprintBar:
    return fb(i, 101, 103, low, 102, bid={int(low): 1}, ask={102: 1})


def test_bid_absorption_confirmed() -> None:
    bars = [*reference(), selling_into_bid(6), holds(7), holds(8, 99.2)]
    [ev] = detect_absorption(bars, CFG)
    assert ev.passive_side is Side.BUY and ev.status is AbsorptionStatus.CONFIRMED
    assert (ev.level_low, ev.level_high, ev.limit_price) == (D(100), D(101), D(99))
    assert ev.volume_multiple == 10.0 and ev.aggressor_share == pytest.approx(20 / 22)
    assert ev.bars_held == 2 and ev.iceberg is None and "confirmed" in ev.describe()


def test_bid_absorption_pending_then_broken() -> None:
    [pending] = detect_absorption([*reference(), selling_into_bid(6), holds(7)], CFG)
    assert pending.status is AbsorptionStatus.PENDING
    [broken] = detect_absorption([*reference(), selling_into_bid(6), holds(7, 98.5)], CFG)
    assert broken.status is AbsorptionStatus.BROKEN and broken.extreme_after == D("98.5")


def test_two_sided_trade_or_thin_volume_is_not_absorption() -> None:
    two_sided = fb(6, 103, 104, 100, 101, bid={100: 20}, ask={100: 15})
    assert detect_absorption([*reference(), two_sided, holds(7), holds(8)], CFG) == []
    thin = fb(6, 103, 104, 100, 101, bid={100: 5}, ask={102: 1})  # 5 < 3 x 2
    assert detect_absorption([*reference(), thin, holds(7), holds(8)], CFG) == []
    assert detect_absorption([*reference()[:3], selling_into_bid(3), holds(4)], CFG) == []


def test_ask_absorption_at_high() -> None:
    buying = fb(6, 101, 104, 100, 103, bid={101: 1, 104: 2}, ask={104: 20})
    after = [fb(7, 103, 104.8, 102, 103, ask={104: 1}), fb(8, 103, 104.5, 102, 102, bid={102: 1})]
    [ev] = detect_absorption([*reference(), buying, *after], CFG)
    assert ev.passive_side is Side.SELL and ev.status is AbsorptionStatus.CONFIRMED
    assert ev.limit_price == D(106)  # top of the 104 level + 1 level


def test_ticks_penetration_unit() -> None:
    cfg = CFG.model_copy(update={"penetration_unit": PenetrationUnit.TICKS, "max_penetration": 0})
    [ev] = detect_absorption([*reference(), selling_into_bid(6), holds(7, 99.9), holds(8)], cfg)
    assert ev.limit_price == D(100) and ev.status is AbsorptionStatus.BROKEN


def test_iceberg_matching() -> None:
    bars = [*reference(), selling_into_bid(6), holds(7), holds(8)]
    seen = IcebergEvent(Side.BUY, D("100.4"), D(30), D(5), 3, bars[6].start, bars[6].start)
    other_side = IcebergEvent(Side.SELL, D("100.4"), D(30), D(5), 3, bars[6].start, bars[6].start)
    assert detect_absorption(bars, CFG, [seen], 2)[0].iceberg is True
    assert detect_absorption(bars, CFG, [other_side], 2)[0].iceberg is False
    assert detect_absorption(bars, CFG, [], 2)[0].iceberg is False


def test_context_summary() -> None:
    ctx = build_absorption_context(
        [*reference(), selling_into_bid(6), holds(7), holds(8)], CFG, ICE
    )
    assert ctx.latest_bid_absorption is not None and ctx.latest_ask_absorption is None
    assert not ctx.l2_available and any("no L2" in r for r in ctx.reasons)
    empty = build_absorption_context(reference(), CFG, ICE, icebergs=[])
    assert empty.l2_available and any("no holding absorption" in r for r in empty.reasons)
    broken = build_absorption_context([*reference(), selling_into_bid(6), holds(7, 98)], CFG, ICE)
    assert broken.broken_bid_absorptions == 1 and broken.latest_bid_absorption is None


def test_absorption_from_real_trade_stream(btc: Instrument) -> None:
    """Trades -> footprint -> absorption, end to end."""
    fpb = FootprintBuilder(btc, "5m", epoch_buckets(FIVE), 10, S.footprint)  # $1 levels
    bars: list[FootprintBar] = []
    t = T0
    for i in range(6):  # quiet two-sided trade around 100-104
        for k in range(10):
            px = f"{100 + (k % 5)}.5"
            bars += fpb.on_trade(
                trade(t + timedelta(seconds=20 * k), px, "1", Side.BUY if k % 2 else Side.SELL)
            )
        t += FIVE
    for k in range(25):  # heavy market selling at 100.x; price never leaves the level
        bars += fpb.on_trade(trade(t + timedelta(seconds=5 * k), "100.2", "2", Side.SELL))
    bars += fpb.on_trade(trade(t + timedelta(seconds=200), "100.6", "1", Side.BUY))
    for j in (1, 2, 3):
        bars += fpb.on_trade(trade(t + FIVE * j, "101.5", "1", Side.BUY))
    [ev] = [e for e in detect_absorption(bars, CFG) if e.passive_side is Side.BUY]
    assert ev.level_low == D(100) and ev.status is AbsorptionStatus.CONFIRMED


# --------------------------------------------------------------------------- icebergs


def book_at(bid: float, bid_size: float, ask: float = 101, ask_size: float = 1) -> L2Book:
    b = L2Book(KEY)
    b.apply_snapshot(
        BookUpdate(
            KEY,
            T0,
            (BookLevel(D(str(bid)), D(str(bid_size))),),
            (BookLevel(D(str(ask)), D(str(ask_size))),),
            True,
            1,
        )
    )
    return b


def test_iceberg_detected_on_refilling_bid() -> None:
    cfg = ICE.model_copy(update={"min_executed_notional": 0})
    det = IcebergDetector(KEY, cfg)
    assert det.on_book(book_at(100, 1), T0) == []
    events = []
    for k in range(1, 4):  # each time 1 unit trades, the bid shows 1 again (refill)
        det.on_trade(trade(T0 + timedelta(seconds=k), "100", "1", Side.SELL))
        events += det.on_book(book_at(100, 1), T0 + timedelta(seconds=k))
    [ev] = events  # reported once, when the thresholds are first met
    assert ev.resting_side is Side.BUY and ev.price == D(100)
    assert ev.refreshes == 2 and ev.executed == D(2) and ev.displayed_peak == D(1)


def test_no_iceberg_when_size_simply_depletes() -> None:
    cfg = ICE.model_copy(update={"min_executed_notional": 0})
    det = IcebergDetector(KEY, cfg)
    det.on_book(book_at(100, 5), T0)
    for k, left in enumerate([4, 3, 2], start=1):
        det.on_trade(trade(T0 + timedelta(seconds=k), "100", "1", Side.SELL))
        assert det.on_book(book_at(100, left), T0 + timedelta(seconds=k)) == []
    det.on_book(book_at(99, 3), T0 + timedelta(seconds=9))  # new best bid: watch restarts
    assert not det.events


def test_notional_floor_blocks_small_icebergs() -> None:
    det = IcebergDetector(KEY, ICE)  # 25k floor; 3 x 100 is far below it
    det.on_book(book_at(100, 1), T0)
    for k in range(1, 5):
        det.on_trade(trade(T0 + timedelta(seconds=k), "100", "1", Side.SELL))
        det.on_book(book_at(100, 1), T0 + timedelta(seconds=k))
    assert not det.events


def test_absorption_config_guards() -> None:
    raw = CFG.model_dump()
    with pytest.raises(ValidationError):
        AbsorptionSettings.model_validate({**raw, "min_aggressor_share": 0.5})
    with pytest.raises(ValidationError):
        AbsorptionSettings.model_validate({**raw, "min_reference_bars": 100})
