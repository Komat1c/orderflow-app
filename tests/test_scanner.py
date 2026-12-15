from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from orderflow.core.config import AtLowMode, load_settings
from orderflow.core.models import Bar, Instrument
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.scanner import (
    InstrumentHistory,
    SweepTag,
    relative_volume,
    scan_instrument,
    scan_universe,
)

from .conftest import CONFIG_PATH, KEY

D = Decimal
CFG = load_settings(CONFIG_PATH).scanner
TODAY = date(2026, 12, 15)


def session_bars(cal: SessionCalendar, lows: list[float], rng: float = 1000) -> list[Bar]:
    """Completed session bars ending yesterday; each spans [low, low + rng]."""
    out = []
    for i, low in enumerate(lows):
        s = cal.session(TODAY - timedelta(days=len(lows) - i))
        out.append(
            Bar(
                KEY,
                "session",
                s.start,
                s.end,
                D(low + rng / 2),
                D(low + rng),
                D(low),
                D(low + rng / 2),
                D(100),
                D(50),
                D(50),
                100,
            )
        )
    return out


def five_min(start: datetime, closes: list[float], volume: float = 1) -> list[Bar]:
    out = []
    for i, c in enumerate(closes):
        t = start + timedelta(minutes=5 * i)
        out.append(
            Bar(
                KEY,
                "5m",
                t,
                t + timedelta(minutes=5),
                D(c),
                D(c + 5),
                D(c - 5),
                D(c),
                D(volume),
                D(volume / 2),
                D(volume / 2),
                1,
            )
        )
    return out


def history(
    cal: SessionCalendar,
    inst: Instrument,
    closes: list[float],
    last: float,
    lows: list[float] | None = None,
) -> InstrumentHistory:
    sessions = session_bars(cal, lows or [99000 + 100 * (i % 5) for i in range(20)])
    start = cal.session(TODAY).start
    intraday = five_min(start, closes)
    now = intraday[-1].end
    cur = Bar(
        KEY,
        "session",
        start,
        cal.session(TODAY).end,
        D(closes[0]),
        max(b.high for b in intraday),
        min(b.low for b in intraday),
        D(last),
        D(1),
        D(1),
        D(0),
        1,
    )
    return InstrumentHistory(inst, now, D(last), tuple(sessions), cur, tuple(intraday))


# Reference lows with the default lows list: last 3 sessions lows 99200/99300/99400 -> 99200;
# last 7 -> 99000. ATR ~ 1000 (each bar 1000 range, small gaps).


def test_not_near_any_low(cairo: SessionCalendar, btc: Instrument) -> None:
    assert scan_instrument(history(cairo, btc, [100500] * 6, 100500), cairo, CFG) is None


def test_at_low_without_sweep(cairo: SessionCalendar, btc: Instrument) -> None:
    c = scan_instrument(history(cairo, btc, [99300, 99250, 99260], 99260), cairo, CFG)
    assert c is not None and c.low_type == "3D"
    w = c.windows[0]
    assert w.at_low and not w.swept and w.sweep is SweepTag.NONE
    assert w.reference_low == D(99200) and w.distance_ticks == 600


def test_sweep_without_follow_through_is_failed_auction(
    cairo: SessionCalendar, btc: Instrument
) -> None:
    # dips to 99150-5 (below 3D low 99200), one close below, then back above
    c = scan_instrument(history(cairo, btc, [99300, 99180, 99260, 99280], 99280), cairo, CFG)
    assert c is not None
    w = next(w for w in c.windows if w.sessions == 3)
    assert w.swept and w.reclaimed and w.sweep is SweepTag.NO_FOLLOW_THROUGH


def test_sweep_with_follow_through_by_closes(cairo: SessionCalendar, btc: Instrument) -> None:
    c = scan_instrument(history(cairo, btc, [99300, 99150, 99140, 99130, 99120], 99120), cairo, CFG)
    w = next(w for w in c.windows if w.sessions == 3)  # type: ignore[union-attr]
    assert w.sweep is SweepTag.FOLLOW_THROUGH and w.consecutive_closes_below == 4


def test_sweep_pending(cairo: SessionCalendar, btc: Instrument) -> None:
    c = scan_instrument(history(cairo, btc, [99300, 99250, 99190], 99190), cairo, CFG)
    w = next(w for w in c.windows if w.sessions == 3)  # type: ignore[union-attr]
    assert w.sweep is SweepTag.PENDING and not w.reclaimed


def test_both_windows_and_ticks_mode(cairo: SessionCalendar, btc: Instrument) -> None:
    lows = [99000] * 20
    c = scan_instrument(history(cairo, btc, [99050, 99010], 99010, lows), cairo, CFG)
    assert c is not None and c.low_type == "3D+7D"
    ticks_cfg = CFG.model_copy(
        update={"at_low_mode": AtLowMode.TICKS, "at_low_ticks": 150}
    )  # 150 x 0.1 = 15.0
    assert scan_instrument(history(cairo, btc, [99050, 99010], 99010, lows), cairo, ticks_cfg)
    assert (
        scan_instrument(history(cairo, btc, [99050, 99080], 99080, lows), cairo, ticks_cfg) is None
    )


def test_insufficient_history_is_skipped(cairo: SessionCalendar, btc: Instrument) -> None:
    h = history(cairo, btc, [99250], 99250, lows=[99000] * 5)
    assert scan_instrument(h, cairo, CFG) is None


def test_relative_volume_is_time_matched(cairo: SessionCalendar) -> None:
    bars = []
    for back in (3, 2, 1):  # three prior sessions (time order): 2 units per bar in the first hour
        bars += five_min(cairo.session(TODAY - timedelta(days=back)).start, [100] * 24, volume=2)
    today = five_min(cairo.session(TODAY).start, [100] * 6, volume=4)  # 30 min in, 4 per bar
    rv = relative_volume(cairo, bars + today, today[-1].end, 3)
    assert rv == 2.0  # 24 units now vs 12 in the same 30 minutes previously
    assert relative_volume(cairo, today, today[-1].end, 3) is None


def test_ranking(cairo: SessionCalendar, btc: Instrument) -> None:
    eth = Instrument("ETHUSDT", btc.venue, btc.asset_class, D("0.01"), D("0.001"), D("20"))
    near = history(cairo, btc, [99210], 99210)
    far = history(cairo, eth, [99300], 99300)
    ranked = scan_universe([far, near], cairo, CFG)
    assert [c.symbol for c in ranked] == ["BTCUSDT", "ETHUSDT"]
