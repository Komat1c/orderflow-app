from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from orderflow.core.config import ValidationError, VolumeNodeSettings, load_settings
from orderflow.core.models import Bar, Side
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.amt import SessionData
from orderflow.modules.profile import RowGrid, VolumeProfile
from orderflow.modules.volume_nodes import (
    NakedPoc,
    NodeKind,
    VolumeNode,
    analyze_volume_levels,
    find_nodes,
    naked_pocs,
    nearest_levels,
    peaks,
    prominence,
    smooth,
)

from .conftest import CONFIG_PATH, KEY, trade, utc

D = Decimal
CFG = load_settings(CONFIG_PATH).volume_nodes
GRID = RowGrid(D(1), 1)


def profile_from(volumes: dict[int, float]) -> VolumeProfile:
    p = VolumeProfile(D(1))
    for price, vol in volumes.items():
        if vol > 0:
            p.add(trade(utc(2026, 1, 1), str(price), str(vol), Side.BUY))
    return p


def two_humps() -> dict[int, float]:
    """Rows 100..140: HVN near 110, thin LVN near 120, HVN near 123."""
    shape = [1, 2, 4, 7, 9, 10, 9, 7, 4, 2, 1, 1, 1, 2, 4, 7, 9, 12, 9, 7, 4, 2, 1, 1]
    vols = {100 + i: 0.5 for i in range(41)}
    for i, v in enumerate(shape[:11]):
        vols[105 + i] = v
    for i, v in enumerate(shape[11:]):
        vols[116 + i] = max(v, 0.5)
    vols[119] = vols[120] = vols[121] = 0.3
    return vols


def test_smooth_and_peaks() -> None:
    assert smooth([0, 3, 0], 3) == [1.5, 1.0, 1.5]
    assert smooth([1, 2], 1) == [1, 2]
    assert peaks([0, 2, 2, 1, 3, 0]) == [1, 4]  # plateau reports its left edge
    assert peaks([1, 1, 1]) == [0]  # flat: a peak with zero prominence
    assert prominence([1, 1, 1], 0) == 0


def test_prominence() -> None:
    series = [0, 5, 1, 3, 0]
    assert prominence(series, 1) == 5  # highest peak: down to the series floor
    assert prominence(series, 3) == 2  # separated from the 5 by the dip to 1


def test_find_hvns_and_lvn() -> None:
    hvns, lvns = find_nodes(profile_from(two_humps()), GRID, CFG)
    assert [n.kind for n in hvns] == [NodeKind.HVN, NodeKind.HVN]
    assert 108 <= hvns[0].row <= 112 and 121 <= hvns[1].row <= 126
    assert len(lvns) == 1 and 118 <= lvns[0].row <= 122
    assert lvns[0].zone_low <= lvns[0].price <= lvns[0].zone_high
    assert all(n.prominence_pct >= CFG.min_prominence_pct for n in hvns + lvns)


def test_noise_bumps_are_not_nodes() -> None:
    flat_noise = {100 + i: 10 + (0.3 if i % 2 else 0) for i in range(30)}
    assert find_nodes(profile_from(flat_noise), GRID, CFG) == ([], [])


def test_edge_lvn_excluded() -> None:
    vols = {100: 0.2, 101: 0.2, **{102 + i: 10.0 for i in range(20)}}
    _, lvns = find_nodes(profile_from(vols), GRID, CFG)
    assert lvns == []


def test_config_validation() -> None:
    base = CFG.model_dump()
    with pytest.raises(ValidationError):
        VolumeNodeSettings.model_validate({**base, "smoothing_rows": 4})
    with pytest.raises(ValidationError):
        VolumeNodeSettings.model_validate({**base, "lvn_max_volume_ratio": 2.0})


def node(kind: NodeKind, price: int) -> VolumeNode:
    return VolumeNode(kind, price, D(price), D(price), D(price), 1.0, 0.5)


def test_nearest_levels_sorted_and_capped() -> None:
    hvns = [node(NodeKind.HVN, p) for p in (90, 110, 120, 130, 140)]
    lvns = [node(NodeKind.LVN, 95)]
    pocs = [NakedPoc(date(2026, 12, 10), D(105), 5)]
    above, below = nearest_levels(D(100), D(10), hvns, lvns, pocs, per_side=3)
    assert [lv.label for lv in above] == ["nPOC 2026-12-10", "HVN", "HVN", "HVN"]
    assert [lv.price for lv in above][1:] == [D(110), D(120), D(130)]  # 140 capped
    assert [lv.label for lv in below] == ["LVN", "HVN"]
    assert above[0].distance_atr == 0.5


def _session(cal: SessionCalendar, d: date, prices: list[int]) -> tuple[SessionData, Bar]:
    s = cal.session(d)
    vp = profile_from({p: 5.0 if i == 0 else 1.0 for i, p in enumerate(prices)})
    lo, hi = D(min(prices)), D(max(prices))
    bar = Bar(KEY, "session", s.start, s.end, lo, hi, lo, hi, D(1), D(1), D(0), 1)
    tpo = Bar(
        KEY, "30m", s.start, s.start + timedelta(minutes=30), lo, hi, lo, hi, D(1), D(1), D(0), 1
    )
    return SessionData(s, vp, (tpo,), ()), bar


def test_naked_pocs(cairo: SessionCalendar) -> None:
    d0 = date(2026, 12, 10)
    a, bar_a = _session(cairo, d0, [120, 115, 125])  # POC 120; later sessions stay below
    b, bar_b = _session(cairo, d0 + timedelta(days=1), [100, 95, 110])  # POC 100, retouched
    c, bar_c = _session(cairo, d0 + timedelta(days=2), [102, 98, 104])  # POC 102: newest
    found = naked_pocs([a, b, c], [bar_a, bar_b, bar_c], GRID, CFG)
    assert [(n.session_date, n.price, n.age_sessions) for n in found] == [
        (c.session.session_date, D("102.5"), 1),
        (a.session.session_date, D("120.5"), 3),
    ]
    tolerant = CFG.model_copy(update={"naked_poc_touch_tolerance_ticks": 11})
    assert [
        n.age_sessions for n in naked_pocs([a, b, c], [bar_a, bar_b, bar_c], GRID, tolerant)
    ] == [1]


def test_analyze_volume_levels(cairo: SessionCalendar) -> None:
    s = cairo.session(date(2026, 12, 14))
    tpo = Bar(
        KEY,
        "30m",
        s.start,
        s.start + timedelta(minutes=30),
        D(100),
        D(140),
        D(100),
        D(140),
        D(1),
        D(1),
        D(0),
        1,
    )
    data = SessionData(s, profile_from(two_humps()), (tpo,), ())
    levels = analyze_volume_levels([data], 1, D("121.6"), D(20), [], GRID, CFG)
    lvn = levels.nearest_below("LVN")
    assert lvn is not None and 118 <= lvn.price <= 122  # invalidation just below price
    assert levels.nearest_above("HVN") is not None  # target above
