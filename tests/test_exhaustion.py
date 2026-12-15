from __future__ import annotations

import math

import pytest

from orderflow.core.config import ExhaustionSettings, ValidationError, load_settings
from orderflow.core.models import Side
from orderflow.modules.exhaustion import _ramp, score_exhaustion
from orderflow.modules.footprint import FootprintBar

from .conftest import CONFIG_PATH
from .test_footprint import fb, series

S = load_settings(CONFIG_PATH)
CFG, FP = S.exhaustion, S.footprint


def push(i: int, low: float, high: float, sell: float, buy: float, at_low: float) -> FootprintBar:
    r = math.floor(low)
    return fb(
        i,
        high - 0.2,
        high,
        low,
        low + 0.3,
        bid={r: at_low, r + 1: sell - at_low},
        ask={r + 1: buy / 2, r + 2: buy / 2},
    )


def push_up(
    i: int, high: float, low: float, buy: float, sell: float, at_high: float
) -> FootprintBar:
    r = math.floor(high)
    return fb(
        i,
        low + 0.2,
        high,
        low,
        high - 0.3,
        ask={r: at_high, r - 1: buy - at_high},
        bid={r - 1: sell / 2, r - 2: sell / 2},
    )


def ref(i: int = 0) -> FootprintBar:
    return fb(i, 102, 103, 101, 102, bid={101: 3, 102: 3}, ask={102: 3, 103: 3})


def test_classic_exhaustion_scores_high() -> None:
    bars = [
        ref(),
        push(1, 99.5, 102.5, sell=20, buy=5, at_low=6),
        push(2, 98.5, 101.0, sell=15, buy=6, at_low=4),
        push(3, 97.5, 99.5, sell=10, buy=6, at_low=2),
        push(4, 97.0, 98.5, sell=6, buy=7, at_low=0.5),
        fb(5, 98, 99, 97.5, 98.5, bid={97: 1}, ask={98: 2}),
    ]
    r = score_exhaustion(bars, CFG, FP)
    assert r.exhausted_side is Side.SELL and r.complete and r.pushes == 4
    assert r.components == {"volume": 1.0, "range": 1.0, "print": 1.0, "divergence": 0.5}
    assert r.score == pytest.approx(0.85)
    assert r.bars_since_extreme == 1 and str(r.extreme) == "97.0"


def test_continuation_scores_zero() -> None:
    bars = [
        ref(),
        push(1, 99.5, 101.0, sell=6, buy=5, at_low=3),
        push(2, 98.0, 100.0, sell=10, buy=4, at_low=5),
        push(3, 96.0, 98.5, sell=15, buy=3, at_low=8),
        push(4, 93.0, 96.0, sell=20, buy=2, at_low=12),
    ]
    r = score_exhaustion(bars, CFG, FP)
    assert r.score == 0.0 and r.complete


def test_few_pushes_is_partial_and_renormalised() -> None:
    bars = [
        ref(),
        push(1, 99.5, 102.5, sell=20, buy=5, at_low=6),
        push(2, 98.5, 101.0, sell=10, buy=9, at_low=0.2),
    ]
    r = score_exhaustion(bars, CFG, FP)
    assert not r.complete and r.components["volume"] is None and r.components["range"] is None
    # print 1.0 (w .2) and divergence 0.5 (w .3): (0.2 + 0.15) / 0.5
    assert r.score == pytest.approx(0.7)


def test_stale_and_no_new_low() -> None:
    bars = [
        ref(),
        push(1, 99.5, 102.5, 20, 5, 6),
        *[fb(i, 100, 101, 100, 100.5, ask={100: 1}) for i in range(2, 10)],
    ]
    stale = score_exhaustion(bars, CFG, FP)
    assert stale.score == 0.0 and "stale" in stale.reasons[0]
    flat = score_exhaustion([ref(0), ref(1)], CFG, FP)
    assert flat.score == 0.0 and "no new low" in flat.reasons[0]
    assert score_exhaustion([ref()], CFG, FP).score == 0.0


def test_swing_divergence_gives_full_component() -> None:
    fp = FP.model_copy(update={"pivot_left_bars": 2, "pivot_right_bars": 1})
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
    r = score_exhaustion(bars, CFG, fp)
    assert r.components["divergence"] == 1.0
    assert any("bullish delta divergence" in x for x in r.reasons)


def test_buyers_exhausting_at_high() -> None:
    bars = [
        fb(0, 100, 101, 99, 100, bid={99: 3}, ask={101: 3}),
        push_up(1, 102.5, 99.5, buy=20, sell=5, at_high=6),
        push_up(2, 103.5, 101.0, buy=15, sell=6, at_high=4),
        push_up(3, 104.5, 102.5, buy=10, sell=6, at_high=2),
        push_up(4, 105.0, 103.5, buy=6, sell=7, at_high=0.5),
    ]
    r = score_exhaustion(bars, CFG, FP, side=Side.BUY)
    assert r.exhausted_side is Side.BUY and r.score == pytest.approx(0.85)
    assert score_exhaustion(bars, CFG, FP, side=Side.SELL).score == 0.0  # no new lows


def test_ramp() -> None:
    assert (_ramp(0.1, 0.2, 1.0), _ramp(0.6, 0.2, 1.0), _ramp(1.5, 0.2, 1.0)) == (1.0, 0.5, 0.0)


def test_config_guards() -> None:
    raw = CFG.model_dump()
    for bad in (
        {"weights": {"volume": 1}},
        {"weights": dict.fromkeys(raw["weights"], 0)},
        {"max_pushes": 2, "min_pushes": 3},
        {"print_full_ratio": 2.0},
    ):
        with pytest.raises(ValidationError):
            ExhaustionSettings.model_validate({**raw, **bad})
