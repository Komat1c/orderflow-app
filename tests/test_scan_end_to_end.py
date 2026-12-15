"""Modules 1 + 2 end to end on synthetic trade streams (replay -> scan -> auction context).

Synthetic data only checks wiring and labelling; it says nothing about edge.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from orderflow.core.config import load_settings
from orderflow.core.models import Instrument
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.amt import LowBehavior, MarketState
from orderflow.modules.scanner import SweepTag
from orderflow.pipeline.replay import HistoryBuilder, ScanResult, scan_and_analyze
from orderflow.sim.synthetic import SyntheticConfig, generate, waypoints
from orderflow.tools.scan_history import _jsonable, render

from .conftest import CONFIG_PATH

S = load_settings(CONFIG_PATH)
FIRST, TODAY = date(2026, 11, 28), date(2026, 12, 15)
FAST = SyntheticConfig(step=timedelta(seconds=30), noise=8.0, reversion=0.15)


def run(
    cal: SessionCalendar, inst: Instrument, today_path: list[tuple[float, float]], hours: float
) -> ScanResult | None:
    pts = []
    d = FIRST
    while d < TODAY:  # a balanced range: 99,000-101,000 every session
        st = cal.session(d).start
        pts += [
            (st, 100000.0),
            (st + timedelta(hours=6), 101000.0),
            (st + timedelta(hours=14), 99000.0),
            (st + timedelta(hours=20), 100200.0),
        ]
        d += timedelta(days=1)
    t0 = cal.session(TODAY).start
    pts += [(t0 + timedelta(hours=h), p) for h, p in today_path]
    hb = HistoryBuilder(inst, S, cal)
    for t in generate(
        inst, cal.session(FIRST).start, t0 + timedelta(hours=hours), waypoints(pts), FAST
    ):
        hb.on_trade(t)
    return scan_and_analyze(hb.snapshot(), S, cal)


@pytest.fixture(scope="module")
def cal() -> SessionCalendar:
    return SessionCalendar.from_settings(S.session)


def test_failed_auction_at_low_is_responsive(cal: SessionCalendar, btc: Instrument) -> None:
    # quick 20-minute dip ~200 below the range low, then back into value
    r = run(cal, btc, [(0, 100000), (2, 99400), (2.4, 98800), (2.75, 99400), (6, 99800)], 6)
    assert r is not None and r.context is not None, r and r.note
    c = r.candidate
    assert c.low_type == "3D+7D"
    assert all(w.swept and w.reclaimed for w in c.windows)
    assert all(w.sweep is SweepTag.NO_FOLLOW_THROUGH for w in c.windows), c.reasons
    for w in r.context.windows:
        assert w.state is MarketState.BALANCE
        assert w.low_auction.behavior is LowBehavior.RESPONSIVE
        assert w.low_auction.reclaimed_val
    assert r.context.current.excess_low  # the quick dip leaves a buying tail
    assert [v.sessions for v in r.volume_levels] == [3, 7]
    for v in r.volume_levels:
        assert all(lv.distance > 0 for lv in v.above) and all(lv.distance < 0 for lv in v.below)
        assert v.hvns, "a balanced range must have at least one HVN"
    flow = r.order_flow
    assert flow is not None and flow.last_bar is not None and flow.bars > 0
    text = render(r)
    assert "order flow" in text
    assert "3D composite: balance" in text and "responsive" in text
    assert json.loads(json.dumps(_jsonable(r)))["candidate"]["windows"][0]["sweep"] == (
        "no_follow_through"
    )


def test_breakdown_below_low_is_initiative(cal: SessionCalendar, btc: Instrument) -> None:
    # breaks the low and keeps building time lower
    r = run(cal, btc, [(0, 100000), (2, 99300), (3, 98600), (6, 98000), (8, 97700)], 8)
    assert r is not None and r.context is not None
    w3 = next(w for w in r.candidate.windows if w.sessions == 3)
    assert w3.sweep is SweepTag.FOLLOW_THROUGH and not w3.reclaimed
    for w in r.context.windows:
        assert w.low_auction.behavior is LowBehavior.INITIATIVE
        assert w.low_auction.location.value == "below_value"
    # aggressive sellers drove the breakdown
    assert r.order_flow is not None and r.order_flow.session_cvd < 0
    assert r.order_flow.stacked_sell_zones
    # every prior POC sits above a market that broke down, and all are naked or retested
    assert all(n.price > r.candidate.last_price for n in r.naked_pocs)


def test_footprint_levels_scale_with_atr(cal: SessionCalendar, btc: Instrument) -> None:
    hb = HistoryBuilder(btc, S, cal)
    t0 = cal.session(FIRST).start
    path = waypoints([(t0, 100000.0), (t0 + timedelta(days=17), 100000.0)])
    flat = SyntheticConfig(step=timedelta(seconds=60), noise=40.0, reversion=0.02)
    for t in generate(btc, t0, t0 + timedelta(days=17), path, flat):
        hb.on_trade(t)
    snap = hb.snapshot()
    rows = {b.row_ticks for b in snap.footprint}
    assert rows and min(rows) > 1  # ATR exists after 14 sessions, so levels are no longer 1 tick
