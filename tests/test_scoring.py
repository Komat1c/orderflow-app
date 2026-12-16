"""Module 8. Starts from a real synthetic scan just after a failed sweep (R:R ~3.5,
score too low) and adds or removes evidence to exercise every component and veto."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from orderflow.core.config import (
    DAY_TYPES,
    EntryMode,
    RrBasis,
    ScoringSettings,
    Settings,
    ValidationError,
)
from orderflow.core.models import Bar, Instrument, Side
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import AbsorptionEvent, AbsorptionStatus
from orderflow.modules.amt import LowBehavior, MarketState
from orderflow.modules.exhaustion import ExhaustionResult
from orderflow.modules.footprint import Divergence, DivergenceKind
from orderflow.modules.gex import compute_gex
from orderflow.modules.scanner import SweepTag
from orderflow.modules.scoring import Decision, log_decision, score_setup, turn_confirmed
from orderflow.modules.volume_nodes import NodeKind, VolumeNode
from orderflow.pipeline.replay import ScanResult
from orderflow.sim.synthetic_options import synthetic_chain

from .test_scan_end_to_end import S as S_DEFAULT
from .test_scan_end_to_end import run

# The mechanism tests below use the textbook shallow-sweep reversal as their base setup, so
# they run with the data-driven vetoes off and the original trap credit; the vetoes have
# their own tests at the end of the file.
S = S_DEFAULT.model_copy(
    update={
        "scoring": S_DEFAULT.scoring.model_copy(
            update={
                "veto_no_follow_through_sweep": False,
                "veto_imbalance_down": False,
                "trap_credit": 0.6,
            }
        )
    }
)

D = Decimal
SWEEP = [(0, 100000), (2, 99400), (2.4, 98800), (2.75, 99400), (6, 99800)]


@pytest.fixture(scope="module")
def base(btc_module: Instrument) -> ScanResult:
    cal = SessionCalendar.from_settings(S.session)
    r = run(cal, btc_module, SWEEP, 2.6)
    assert r is not None and r.context is not None
    return r


@pytest.fixture(scope="module")
def btc_module() -> Instrument:
    from orderflow.core.models import AssetClass, Venue

    return Instrument(
        "BTCUSDT", Venue.BINANCE_USDM, AssetClass.CRYPTO_PERP, D("0.1"), D("0.001"), D("100")
    )


def with_evidence(r: ScanResult) -> ScanResult:
    """Add the order-flow and gamma evidence a textbook reversal would show."""
    c = r.candidate
    low = c.session_low
    assert low is not None and r.absorption and r.order_flow
    ab = AbsorptionEvent(
        Side.BUY,
        c.ts - timedelta(minutes=20),
        low,
        low + 4,
        D(40),
        6.0,
        0.9,
        low - 4,
        low,
        2,
        AbsorptionStatus.CONFIRMED,
        True,
    )
    div = Divergence(
        DivergenceKind.BULLISH, c.ts - timedelta(hours=1), c.ts, low + 300, low, D(-50), D(-20)
    )
    ex = ExhaustionResult(Side.SELL, 0.9, {}, 4, low, 3, True, ("test",))
    now = c.ts
    gex = compute_gex(
        "BTC",
        synthetic_chain(now, float(c.last_price) * 1.0, put_peak=float(low) / float(c.last_price)),
        c.last_price,
        now,
        S.gex.model_copy(update={"dealer_put_sign": 1}),
    )
    return replace(
        r,
        absorption=replace(r.absorption, latest_bid_absorption=ab),
        order_flow=replace(r.order_flow, divergences=(div,)),
        exhaustion=ex,
        gex=gex,
        gex_note=None,
    )


def test_base_scan_is_rejected_on_score_only(base: ScanResult) -> None:
    s = score_setup(base, S)
    assert s.decision is Decision.REJECT
    assert s.rejections == (f"score {s.score:.2f} below {S.scoring.min_score}",)
    assert s.components["failed_sweep"] == 1.0 and s.components["gamma"] is None
    assert s.coverage == pytest.approx(0.9)  # gamma weight 0.1 unavailable
    assert s.rr is not None and s.rr > 3


def test_textbook_reversal_is_accepted(base: ScanResult) -> None:
    s = score_setup(with_evidence(base), S)
    assert s.decision is Decision.ACCEPT, s.rejections
    assert s.score >= 0.8 and s.coverage == 1.0 and s.rr is not None and s.rr >= 2
    assert s.components["absorption"] == 1.0 and s.components["divergence"] == 1.0
    assert s.components["gamma"] == 1.0  # positive regime + at the put wall
    assert s.stop is not None and s.stop < base.candidate.session_low  # type: ignore[operator]
    assert s.entry > base.candidate.last_price  # slippage paid on entry
    assert [t.allocation for t in s.targets] == pytest.approx(
        [
            a / sum(S.scoring.target_allocations[: len(s.targets)])
            for a in S.scoring.target_allocations[: len(s.targets)]
        ]
    )
    assert all(t.price > s.entry for t in s.targets)
    assert "ACCEPT BTCUSDT long" in s.summary()


def test_still_below_low_is_vetoed(base: ScanResult) -> None:
    w = max(base.candidate.windows, key=lambda x: x.sessions)
    below = replace(w, reclaimed=False, sweep=SweepTag.PENDING)
    cand = replace(base.candidate, windows=(below,))
    s = score_setup(with_evidence(replace(base, candidate=cand)), S)
    assert s.decision is Decision.REJECT and any("still below" in x for x in s.rejections)
    assert s.components["failed_sweep"] == 0.0


def test_trap_and_untested_credit(base: ScanResult) -> None:
    w = max(base.candidate.windows, key=lambda x: x.sessions)
    trap = replace(base.candidate, windows=(replace(w, sweep=SweepTag.FOLLOW_THROUGH),))
    assert score_setup(replace(base, candidate=trap), S).components["failed_sweep"] == 0.6
    untested = replace(
        base.candidate, windows=(replace(w, swept=False, sweep=SweepTag.NONE, reclaimed=False),)
    )
    assert score_setup(replace(base, candidate=untested), S).components["failed_sweep"] == 0.3


def test_initiative_acceptance_is_vetoed(base: ScanResult) -> None:
    assert base.context is not None
    wins = tuple(
        replace(w, low_auction=replace(w.low_auction, behavior=LowBehavior.INITIATIVE))
        for w in base.context.windows
    )
    r = with_evidence(replace(base, context=replace(base.context, windows=wins)))
    s = score_setup(r, S)
    assert any("initiative" in x for x in s.rejections) and s.components["value_reclaim"] == 0.0


def test_imbalance_down_penalty(base: ScanResult) -> None:
    assert base.context is not None
    wins = tuple(replace(w, state=MarketState.IMBALANCE_DOWN) for w in base.context.windows)
    r = with_evidence(base)
    plain = score_setup(r, S).score
    penalised = score_setup(replace(r, context=replace(base.context, windows=wins)), S).score
    assert penalised == pytest.approx(plain * S.scoring.imbalance_down_penalty)


def _lvn(zone_low: Decimal) -> VolumeNode:
    return VolumeNode(NodeKind.LVN, 0, zone_low + 5, zone_low, zone_low + 10, 0.2, 0.5)


def test_stop_behind_lvn_and_fallbacks(base: ScanResult) -> None:
    r = with_evidence(base)
    low = base.candidate.session_low
    assert low is not None and r.volume_levels
    near = replace(r, volume_levels=(replace(r.volume_levels[0], lvns=(_lvn(low + 20),)),))
    s = score_setup(near, S)
    assert s.stop_basis is not None and s.stop_basis.startswith("below LVN")
    assert s.components["invalidation"] == 1.0
    far = replace(r, volume_levels=(replace(r.volume_levels[0], lvns=(_lvn(low - 3000),)),))
    s_far = score_setup(far, S)
    assert s_far.stop_basis is not None and "today's low" in s_far.stop_basis
    assert s_far.components["invalidation"] == 0.5


def test_tiny_stop_is_widened_and_wide_stop_rejected(base: ScanResult) -> None:
    r = with_evidence(base)
    c = r.candidate
    hugging = replace(r, candidate=replace(c, session_low=c.last_price - 1))
    s = score_setup(hugging, S)
    assert s.stop_basis is not None and "widened" in s.stop_basis
    assert s.entry - s.stop >= c.atr * D(str(S.scoring.min_stop_atr)) - D("0.1")  # type: ignore[operator]
    far_low = replace(r, candidate=replace(c, session_low=c.last_price - c.atr))
    assert any("stop too wide" in x for x in score_setup(far_low, S).rejections)


def test_rr_basis_first_is_more_conservative(base: ScanResult) -> None:
    r = with_evidence(base)
    weighted = score_setup(r, S)
    first_cfg = S.model_copy(
        update={"scoring": S.scoring.model_copy(update={"rr_basis": RrBasis.FIRST})}
    )
    first = score_setup(r, first_cfg)
    assert first.rr is not None and weighted.rr is not None and first.rr < weighted.rr


def test_no_targets_rejected(base: ScanResult) -> None:
    cfg = S.model_copy(update={"scoring": S.scoring.model_copy(update={"min_target_atr": 50.0})})
    s = score_setup(with_evidence(base), cfg)
    assert s.targets == () and "no target above the entry" in s.rejections and s.rr is None


def test_decision_log_jsonl(base: ScanResult, tmp_path: Path) -> None:
    s = score_setup(with_evidence(base), S)
    path = tmp_path / "logs" / "decisions.jsonl"
    log_decision(s, str(path))
    log_decision(score_setup(base, S), str(path))
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    assert [r["decision"] for r in rows] == ["accept", "reject"]
    assert rows[0]["targets"][0]["label"] and rows[1]["rejections"]


def test_config_guards() -> None:
    raw = S.scoring.model_dump()
    for bad in (
        {"weights": {"failed_sweep": 1}},
        {"directions": ["long", "short"]},
        {"target_allocations": [0.5, 0.5]},
        {"target_allocations": [0.5, 0.3, 0.3]},
        {"min_stop_atr": 1.0},
        {"gamma_credit": {"positive": 1}},
    ):
        with pytest.raises(ValidationError):
            ScoringSettings.model_validate({**raw, **bad})


def test_vetoes_exclude_threshold_misses(base: ScanResult) -> None:
    s = score_setup(base, S)
    assert s.rejections and s.vetoes == ()  # only the score threshold failed
    w = max(base.candidate.windows, key=lambda x: x.sessions)
    below = replace(base.candidate, windows=(replace(w, reclaimed=False, sweep=SweepTag.PENDING),))
    v = score_setup(replace(base, candidate=below), S).vetoes
    assert len(v) == 1 and "still below" in v[0]


# --- data-driven vetoes (defaults in settings.yaml) -----------------------------------------


def test_shallow_sweep_is_vetoed_by_default(base: ScanResult) -> None:
    sig = score_setup(with_evidence(base), S_DEFAULT)
    assert sig.decision is Decision.REJECT
    assert any("shallow sweep" in v for v in sig.vetoes)


def test_deep_sweep_gets_full_credit_by_default(base: ScanResult) -> None:
    w = max(base.candidate.windows, key=lambda x: x.sessions)
    deep = replace(base.candidate, windows=(replace(w, sweep=SweepTag.FOLLOW_THROUGH),))
    sig = score_setup(with_evidence(replace(base, candidate=deep)), S_DEFAULT)
    assert sig.components["failed_sweep"] == 1.0
    assert not any("shallow sweep" in v for v in sig.vetoes)


def test_downtrend_low_is_vetoed_by_default(base: ScanResult) -> None:
    assert base.context is not None
    wins = tuple(replace(w, state=MarketState.IMBALANCE_DOWN) for w in base.context.windows)
    r = replace(base, context=replace(base.context, windows=wins))
    assert any("downtrend" in v for v in score_setup(r, S_DEFAULT).vetoes)
    assert not any("downtrend" in v for v in score_setup(r, S).vetoes)  # switch off: penalty


def test_require_deep_sweep(base: ScanResult) -> None:
    cfg = S.model_copy(
        update={"scoring": S.scoring.model_copy(update={"require_deep_sweep": True})}
    )
    shallow = score_setup(with_evidence(base), cfg)
    assert any("not a deep sweep" in v for v in shallow.vetoes)
    w = max(base.candidate.windows, key=lambda x: x.sessions)
    deep = replace(base.candidate, windows=(replace(w, sweep=SweepTag.FOLLOW_THROUGH),))
    sig = score_setup(with_evidence(replace(base, candidate=deep)), cfg)
    assert not any("not a deep sweep" in v for v in sig.vetoes)


def test_require_components_filters_by_evidence(base: ScanResult) -> None:
    def with_req(req: dict[str, float]) -> Settings:
        return S.model_copy(
            update={"scoring": S.scoring.model_copy(update={"require_components": req})}
        )

    sig = score_setup(with_evidence(base), S)
    have = sig.components["exhaustion"]
    assert have is not None and have > 0
    ok = score_setup(with_evidence(base), with_req({"exhaustion": have}))
    assert not any("strategy needs" in v for v in ok.vetoes)
    assert have < 1.0
    no = score_setup(with_evidence(base), with_req({"exhaustion": min(1.0, have + 0.01)}))
    assert any("strategy needs exhaustion" in v for v in no.vetoes)
    missing = score_setup(base, with_req({"absorption": 0.6}))  # no footprint evidence added
    assert any("strategy needs absorption" in v for v in missing.vetoes)


def test_new_strategy_profiles_load_and_are_paper_only() -> None:
    from orderflow.core.config import load_settings

    from .conftest import CONFIG_PATH

    expect = {"absorption": "absorption", "exhaustion": "exhaustion",
              "delta_divergence": "divergence", "value_reclaim": "value_reclaim",
              "gamma_support": "gamma"}  # fmt: skip
    for name, comp in expect.items():
        s = load_settings(CONFIG_PATH, CONFIG_PATH.parent / "profiles" / f"{name}.yaml")
        assert s.runtime.live_eligible is False
        assert set(s.scoring.require_components or {}) == {comp}


def test_require_min_window_sessions(base: ScanResult) -> None:
    w = max(base.candidate.windows, key=lambda x: x.sessions)

    def need(n: int) -> list[str]:
        cfg = S.model_copy(
            update={"scoring": S.scoring.model_copy(update={"require_min_window_sessions": n})}
        )
        return [
            v for v in score_setup(with_evidence(base), cfg).vetoes if "strategy trades only" in v
        ]

    assert not need(w.sessions)
    assert need(w.sessions + 1)


def test_second_batch_of_strategy_profiles() -> None:
    from orderflow.core.config import load_settings

    from .conftest import CONFIG_PATH

    def load(name: str) -> Settings:
        return load_settings(CONFIG_PATH, CONFIG_PATH.parent / "profiles" / f"{name}.yaml")

    for name in [
        "seven_day_low",
        "confluence",
        "deep_sweep_absorption",
        "buying_tail",
        "quick_exit",
    ]:
        assert load(name).runtime.live_eligible is False, name
    assert load("seven_day_low").scoring.require_min_window_sessions == 7
    assert set(load("confluence").scoring.require_components or {}) == {"absorption", "divergence"}
    assert load("deep_sweep_absorption").scoring.require_deep_sweep
    q = load("quick_exit").scoring
    assert q.max_targets == 1 and q.target_allocations == [1.0]
    assert load("mle2_maker").scoring.fee_rate_round_trip == 0.00075  # stop exits pay taker


# --- strategy filters: wait for the turn, day types; limit entries ------------------------


def _bar(start: datetime, low: float, high: float, close: float) -> Bar:
    return Bar("BINANCE_USDM:BTCUSDT", "5m", start, start + timedelta(minutes=5), D(str(close)),
               D(str(high)), D(str(low)), D(str(close)), D(1), D(0), D(1), 1)  # fmt: skip


def _with_bars(r: ScanResult, bars: list[Bar]) -> ScanResult:
    low = min(b.low for b in bars)
    return replace(r, today_bars=tuple(bars), candidate=replace(r.candidate, session_low=low))


def test_turn_confirmed_needs_a_close_above_the_low_bars_high(base: ScanResult) -> None:
    t = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)  # 15m-aligned
    m = timedelta(minutes=5)
    # 15m bar 1 makes the low (high 100.5); bar 2 closes 100.4; bar 3 closes 100.6
    b1 = [
        _bar(t, 100, 100.5, 100.2),
        _bar(t + m, 99, 100.4, 99.5),
        _bar(t + 2 * m, 99.2, 100, 99.8),
    ]
    b2 = [_bar(t + 3 * m, 99.5, 100.4, 100.1), _bar(t + 4 * m, 99.9, 100.4, 100.3),
          _bar(t + 5 * m, 100, 100.45, 100.4)]  # fmt: skip
    b3 = [_bar(t + 6 * m, 100.2, 100.7, 100.5), _bar(t + 7 * m, 100.3, 100.8, 100.6)]
    ok, why = turn_confirmed(_with_bars(base, b1 + b2), "15m")
    assert not ok and "no 15m close above 100.5" in why
    ok, _ = turn_confirmed(_with_bars(base, b1 + b2 + b3), "15m")
    assert not ok  # bar 3 is still forming (2 of 3 bars closed)
    b3.append(_bar(t + 8 * m, 100.4, 100.9, 100.7))
    ok, why = turn_confirmed(_with_bars(base, b1 + b2 + b3), "15m")
    assert ok and "closed at 100.7" in why
    # a new low in the forming bar resets it
    r = _with_bars(base, b1 + b2 + b3)
    r = replace(r, candidate=replace(r.candidate, session_low=D("98")))
    assert not turn_confirmed(r, "15m")[0]


def test_confirm_turn_and_day_type_filters_are_vetoes(base: ScanResult) -> None:
    r = with_evidence(base)
    conf = S.model_copy(update={"scoring": S.scoring.model_copy(update={"confirm_turn": True})})
    sig = score_setup(replace(r, today_bars=()), conf)
    assert any("waiting for the turn" in v for v in sig.vetoes)
    assert r.context is not None
    today = r.context.current.day_type.value
    other = next(d for d in DAY_TYPES if d != today)
    for want, vetoed in (([other], True), ([today], False)):
        cfg = S.model_copy(
            update={"scoring": S.scoring.model_copy(update={"require_day_types": want})}
        )
        sig = score_setup(r, cfg)
        assert any("strategy trades only on" in v for v in sig.vetoes) is vetoed
    with pytest.raises(ValidationError):
        ScoringSettings.model_validate({**S.scoring.model_dump(), "require_day_types": ["sunny"]})


def test_limit_entry_rests_below_the_last_trade(base: ScanResult) -> None:
    cfg = S.model_copy(update={"scoring": S.scoring.model_copy(
        update={"entry": EntryMode.LIMIT_POST_ONLY, "limit_offset_ticks": 1})})  # fmt: skip
    sig = score_setup(with_evidence(base), cfg)
    assert sig.entry == base.candidate.last_price - D("0.1")
    market = score_setup(with_evidence(base), S)
    assert market.entry > base.candidate.last_price and sig.rr and market.rr and sig.rr > market.rr
