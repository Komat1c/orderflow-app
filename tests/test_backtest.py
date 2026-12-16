"""Module 10: bracket simulation, portfolio rules, metrics, walk-forward and report."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from orderflow.backtest import data
from orderflow.backtest.metrics import bootstrap_mean_ci, max_drawdown, stats
from orderflow.backtest.portfolio import AccountSizing, simulate_portfolio
from orderflow.backtest.report import write_report
from orderflow.backtest.simulate import Candidate, FillModel, step
from orderflow.backtest.walkforward import walk_forward
from orderflow.core.config import Settings, load_settings
from orderflow.core.models import Instrument
from orderflow.core.sessions import SessionCalendar

from .conftest import CONFIG_PATH

T0 = datetime(2026, 3, 2, 8, tzinfo=UTC)
NO_COST = FillModel(slip=0.0, through=0.0, taker=0.0, maker=0.0, be_after=1, be_offset=0.0)


@pytest.fixture
def settings() -> Settings:
    return load_settings(CONFIG_PATH)


@pytest.fixture
def cal(settings: Settings) -> SessionCalendar:
    return SessionCalendar.from_settings(settings.session)


def cand(
    cid: str = "c",
    symbol: str = "BTCUSDT",
    stop: float = 90.0,
    score: float = 0.7,
    rr: float = 2.5,
    ts: datetime = T0,
    targets: list[tuple[float, float]] | None = None,
) -> Candidate:
    return Candidate(cid, symbol, ts, score, rr, 10.0, stop,
                     targets or [(110.0, 0.5), (120.0, 0.5)], {"low_type": "3D"})  # fmt: skip


def run(c: Candidate, prices: list[float], fm: FillModel = NO_COST) -> Candidate:
    for i, p in enumerate(prices):
        step(c, p, T0 + timedelta(minutes=i), fm)
    return c


# --- bracket simulation ------------------------------------------------------------------


def test_stop_loses_one_r() -> None:
    c = run(cand(), [100, 95, 90])
    assert c.exit_reason == "stop" and c.r == pytest.approx(-1.0)


def test_targets_then_breakeven() -> None:
    c = run(cand(), [100, 110, 105, 100])  # T1, then back to entry: stopped at breakeven
    assert c.targets_hit == 1 and c.exit_reason == "breakeven stop"
    assert c.r == pytest.approx(0.5)  # half at +10 = +5 per unit = 0.5R
    assert c.initial_stop == 90.0 and c.stop == 100.0


def test_all_targets() -> None:
    c = run(cand(), [100, 110, 121])
    assert c.exit_reason == "all targets" and c.r == pytest.approx(1.5)


def test_limit_needs_trade_through_and_costs_apply() -> None:
    fm = FillModel(slip=1.0, through=1.0, taker=0.001, maker=0.0, be_after=0, be_offset=0.0)
    c = run(cand(), [100, 110, 110.5], fm)  # touched T1 but never traded through
    assert c.targets_hit == 0 and not c.closed
    c = run(cand(), [100, 89], fm)  # entry 101, stop fill 88
    assert c.r == pytest.approx((88 - 101 - 0.101 - 0.088) / 10)


def test_gap_through_stop_on_entry() -> None:
    fm = FillModel(slip=0.5, through=0.0, taker=0.0005, maker=0.0, be_after=0, be_offset=0.0)
    c = run(cand(), [85], fm)
    assert c.exit_reason == "entry below stop" and c.r < 0


# --- portfolio ---------------------------------------------------------------------------


def closed(c: Candidate, minutes: int, r_prices: list[float]) -> Candidate:
    for i, p in enumerate(r_prices):
        step(
            c, p, c.signal_ts + timedelta(minutes=minutes * i / max(len(r_prices) - 1, 1)), NO_COST
        )
    return c


def test_portfolio_one_per_symbol_and_threshold(settings: Settings, cal: SessionCalendar) -> None:
    a = closed(cand("a"), 60, [100, 121])  # +1.5R
    b = closed(cand("b", ts=T0 + timedelta(minutes=10)), 60, [100, 90])  # overlaps a: skipped
    low = closed(cand("low", "ETHUSDT", score=0.1), 60, [100, 90])  # below min_score
    res = simulate_portfolio([a, b, low], settings, cal, 0.6, 2.0, 10_000)
    assert [t.candidate.cid for t in res.taken] == ["a"]
    assert res.skipped == {"already in a trade on the symbol": 1}
    assert res.end_equity == pytest.approx(10_000 * (1 + 0.005 * 1.5))


def test_portfolio_daily_loss_limit(settings: Settings, cal: SessionCalendar) -> None:
    losers = [closed(cand(f"l{i}", f"S{i}", ts=T0 + timedelta(hours=i)), 30, [100, 90])
              for i in range(6)]  # fmt: skip
    res = simulate_portfolio(losers, settings, cal, 0.6, 2.0, 10_000)
    # Same rule as the live engine: trading stops once the session's loss *reaches* 2%.
    # Risk compounds on shrinking equity, so four losers are 1.99% and a fifth is allowed.
    assert len(res.taken) == 5 and res.skipped["daily loss limit"] == 1


def test_portfolio_cooldown_after_stop(settings: Settings, cal: SessionCalendar) -> None:
    cfg = settings.model_copy(
        update={"risk": settings.risk.model_copy(update={"cooldown_after_stop_minutes": 120})}
    )
    loser = closed(cand("a"), 30, [100, 90])  # stopped at T0 + 30 min
    soon = closed(cand("b", ts=T0 + timedelta(minutes=60)), 30, [100, 121])
    later = closed(cand("c", ts=T0 + timedelta(minutes=200)), 30, [100, 121])
    res = simulate_portfolio([loser, soon, later], cfg, cal, 0.6, 2.0, 10_000)
    assert [t.candidate.cid for t in res.taken] == ["a", "c"]
    assert res.skipped == {"cooldown after a stop-out": 1}


def test_portfolio_max_open(settings: Settings, cal: SessionCalendar) -> None:
    cs = [closed(cand(f"o{i}", f"S{i}", ts=T0 + timedelta(minutes=i)), 600, [100, 121])
          for i in range(5)]  # fmt: skip
    res = simulate_portfolio(cs, settings, cal, 0.6, 2.0, 10_000)
    assert len(res.taken) == settings.risk.max_open_trades
    assert res.skipped["max open trades"] == 5 - settings.risk.max_open_trades


# --- metrics -----------------------------------------------------------------------------


def test_drawdown_and_bootstrap() -> None:
    assert max_drawdown([100, 120, 90, 130, 117]) == pytest.approx(0.25)
    lo, hi = bootstrap_mean_ci([1.0, -1.0] * 50, 500, 1) or (0, 0)
    assert lo < 0 < hi
    lo, hi = bootstrap_mean_ci([1.0] * 40 + [-1.0] * 10, 500, 1) or (0, 0)
    assert lo > 0


def test_stats(settings: Settings, cal: SessionCalendar) -> None:
    a = closed(cand("a"), 60, [100, 121])
    b = closed(cand("b", "ETHUSDT", ts=T0 + timedelta(days=1)), 60, [100, 90])
    res = simulate_portfolio([a, b], settings, cal, 0.6, 2.0, 10_000)
    st = stats(res, cal, date(2026, 3, 2), date(2026, 3, 4))
    assert st.trades == 2 and st.win_rate == 0.5
    assert st.expectancy_r == pytest.approx(0.25)
    assert st.profit_factor == pytest.approx(1.5, rel=0.01)


# --- walk-forward and report -------------------------------------------------------------


def synthetic_candidates(days: int) -> list[Candidate]:
    """High-score setups win and low-score ones lose, so walk-forward should prefer a high
    min_score once it has enough training trades."""
    out = []
    for d in range(days):
        for k, (score, prices) in enumerate([(0.75, [100, 121]), (0.45, [100, 90])]):
            c = cand(f"d{d}-{k}", f"S{k}", score=score, rr=2.5,
                     ts=T0 + timedelta(days=d, hours=2 * k))  # fmt: skip
            out.append(closed(c, 30, prices))
    return out


def test_walk_forward_learns_threshold(settings: Settings, cal: SessionCalendar) -> None:
    cs = synthetic_candidates(40)
    wf = walk_forward(cs, settings, cal, T0 - timedelta(hours=8), T0 + timedelta(days=40), 10_000)
    assert len(wf.folds) == settings.backtest.folds - 1
    assert all(f.chosen_from == "grid" and f.chosen[0] > 0.45 for f in wf.folds)
    assert all(t.candidate.r > 0 for t in wf.oos_taken)


def test_report_files(tmp_path: Path, settings: Settings, cal: SessionCalendar) -> None:
    cs = synthetic_candidates(20)
    start, end = T0 - timedelta(hours=8), T0 + timedelta(days=20)
    configured = simulate_portfolio(cs, settings, cal, 0.6, 2.0, 10_000)
    wf = walk_forward(cs, settings, cal, start, end, 10_000)
    v = write_report(tmp_path, settings, cal, ["S0", "S1"], date(2026, 3, 2), date(2026, 3, 21),
                     cs, configured, wf, True, {"S0": 20, "S1": 20})  # fmt: skip
    assert v.label  # any verdict; the content is checked below
    md = (tmp_path / "README.md").read_text()
    assert "## Verdict" in md and "Synthetic data" in md and "Walk-forward" in md
    assert (tmp_path / "equity.svg").read_text().startswith("<svg")
    rows = list(csv.DictReader((tmp_path / "trades.csv").open()))
    assert rows and {"initial_stop", "final_stop", "r", "low_type"} <= set(rows[0])


# --- data --------------------------------------------------------------------------------


def test_load_trades_compresses(tmp_path: Path, btc: Instrument) -> None:
    body = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n"
    ms = int(T0.timestamp() * 1000)
    body += f"1,100.0,1.0,1,1,{ms},false\n2,100.0,2.0,2,2,{ms + 10},false\n"
    body += f"3,100.0,1.5,3,3,{ms + 20},true\n4,100.1,1.0,4,4,{ms + 5000},false\n"
    path = data.day_file(tmp_path, "BTCUSDT", date(2026, 3, 2))
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BTCUSDT-aggTrades-2026-03-02.csv", body)
    path.write_bytes(buf.getvalue())
    trades = list(data.load_trades([path], btc, 1000))
    # Window 1: buys 3.0 at 100.0 and sells 1.5 at 100.0; window 2: one buy at 100.1.
    assert len(trades) == 3
    assert sorted(float(t.size) for t in trades) == [1.0, 1.5, 3.0]


def test_stream_trades_caches_and_skips_missing(tmp_path: Path, btc: Instrument) -> None:
    ms = int(T0.timestamp() * 1000)
    body = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n"
    body += f"1,100.0,1.0,1,1,{ms},false\n2,99.9,0.5,2,2,{ms + 3000},true\n"
    raw = data.day_file(tmp_path, "BTCUSDT", date(2026, 3, 2))
    raw.parent.mkdir(parents=True)
    with zipfile.ZipFile(raw, "w") as z:
        z.writestr("x.csv", body)
    args = (tmp_path, "http://unused", btc, date(2026, 3, 1), date(2026, 3, 2), 1000)
    first = list(data.stream_trades(*args, download=False, keep_raw=False))
    assert not raw.exists()  # raw archive replaced by the small cache
    again = list(data.stream_trades(*args, download=False))
    assert [(t.ts, t.price, t.size, t.aggressor) for t in first] == [
        (t.ts, t.price, t.size, t.aggressor) for t in again
    ]
    assert [t.aggressor.value for t in again] == ["buy", "sell"] and again[0].ts == T0


def test_fixed_thresholds_make_every_fold_out_of_sample(cal: SessionCalendar) -> None:
    from .conftest import CONFIG_PATH as cfg_path

    profile = cfg_path.parent / "profiles" / "deep_sweep.yaml"
    s = load_settings(cfg_path, profile)
    assert s.scoring.require_deep_sweep and s.backtest.grid_min_score == [0.3]
    cs = synthetic_candidates(40)
    wf = walk_forward(cs, s, cal, T0 - timedelta(hours=8), T0 + timedelta(days=40), 10_000)
    assert len(wf.folds) == s.backtest.folds
    assert all(f.chosen_from == "fixed in advance" and f.chosen == (0.3, 1.0) for f in wf.folds)
    assert wf.folds[0].test_start == T0 - timedelta(hours=8)


# --- research: shorts at highs via mirrored data ------------------------------------------


def test_mirror_trades_flips_price_and_aggressor(btc: Instrument) -> None:
    from orderflow.core.models import Side, Trade

    m = data.mirror_constant(Decimal("100.04"), 2.0, Decimal("0.1"))
    assert m == Decimal("200.1")  # on the tick grid
    t = Trade(btc.key, T0, Decimal("100.0"), Decimal(2), Side.BUY, "1")
    [mt] = data.mirror_trades([t], m)
    assert mt.price == Decimal("100.1") and mt.aggressor is Side.SELL and mt.size == 2
    with pytest.raises(ValueError, match="mirror_multiplier"):
        list(data.mirror_trades([Trade(btc.key, T0, Decimal(201), Decimal(1), Side.BUY, "2")], m))


def test_long_on_mirrored_data_is_the_real_short() -> None:
    """A real short: sell at 100 (-slip), stop 110, one target at 80; fees on real prices."""
    m, slip, taker, maker = 200.0, 0.5, 0.001, 0.0002
    fm = FillModel(slip=slip, through=0.0, taker=taker, maker=maker, be_after=0, be_offset=0.0,
                   mirror=m)  # fmt: skip
    # mirrored: entry 100, stop 90, target 120
    c = Candidate("s", "BTCUSDT", T0, 0.7, 2.0, 10.0, 90.0, [(120.0, 1.0)], {}, mirror=m)
    for i, p in enumerate([100.0, 121.0]):
        step(c, p, T0 + timedelta(minutes=i), fm)
    real_entry = 100.0 - slip  # a short sells into the bid: slippage lowers the fill
    real_pnl = (real_entry - 80.0) - real_entry * taker - 80.0 * maker
    assert c.exit_reason == "all targets"
    assert c.pnl_per_unit == pytest.approx(real_pnl)
    c2 = Candidate("s2", "BTCUSDT", T0, 0.7, 2.0, 10.0, 90.0, [(120.0, 1.0)], {}, mirror=m)
    for i, p in enumerate([100.0, 89.0]):  # mirrored 89 = real 111: stopped out
        step(c2, p, T0 + timedelta(minutes=i), fm)
    real_stop_fill = 111.0 + slip  # buying back above the stop
    assert c2.pnl_per_unit == pytest.approx(
        (real_entry - real_stop_fill) - real_entry * taker - real_stop_fill * taker
    )


def test_research_profiles_are_not_app_strategies() -> None:
    from orderflow.runtime.arena import discover_strategies

    from .conftest import CONFIG_PATH

    s = load_settings(CONFIG_PATH, CONFIG_PATH.parent / "research" / "short_highs.yaml")
    assert s.backtest.mirror_short
    assert "short_highs" not in discover_strategies(CONFIG_PATH.parents[1])


# --- many strategies on one replay; the account as the bot trades it ----------------------


def test_strategies_must_share_the_market_analysis(settings: Settings, btc: Instrument) -> None:
    from orderflow.backtest.simulate import simulate_strategies

    ice = settings.iceberg
    other = settings.model_copy(
        update={"iceberg": ice.model_copy(update={"max_events_kept": ice.max_events_kept + 1})}
    )
    with pytest.raises(ValueError, match="changes the market analysis"):
        simulate_strategies({"a": settings, "b": other}, btc, [], T0)


def test_account_routes_highest_score_and_sizes_like_the_bot(
    settings: Settings, cal: SessionCalendar
) -> None:
    from orderflow.backtest.portfolio import AccountSizing, fixed_order_sizer, simulate_account

    low = closed(cand("a", score=0.65), 60, [100, 90])
    high = closed(cand("b", score=0.9), 60, [100, 121])  # same coin, same bar: wins routing
    eth = closed(cand("c", "ETHUSDT", score=0.7, ts=T0 + timedelta(hours=3)), 60, [100, 121])
    per = {"s1": [low], "s2": [high, eth]}
    st = {"s1": settings, "s2": settings}
    res = simulate_account(per, st, settings, cal, 85.0)
    assert sorted(t.candidate.cid for t in res.taken) == ["b", "c"]
    assert {t.candidate.tags["strategy"] for t in res.taken} == {"s2"}

    # Fixed $5-10 orders: a coin whose one lot costs more than $10 is skipped, as live.
    lots = {"BTCUSDT": (1.0, 5.0), "ETHUSDT": (0.01, 5.0)}  # 1 lot of "BTC" at 100 = $100
    sizing = AccountSizing(5, 10)
    res2 = simulate_account(
        per, st, settings, cal, 85.0, lambda ms: fixed_order_sizer(sizing, lots, ms, 3.0)
    )
    assert [t.candidate.cid for t in res2.taken] == ["c"]
    assert res2.skipped == {"smallest order above the max order value": 1}
    # ETH: score 0.7 vs min 0.6 -> $6.25 -> 0.06 lots at 100 = $6, stop 10 below -> $0.60 risk
    assert res2.taken[0].risk_usd == pytest.approx(0.06 * 10.0)
    capped = AccountSizing(5, 10, lot_cap_usd=150)
    res3 = simulate_account(
        per, st, settings, cal, 85.0, lambda ms: fixed_order_sizer(capped, lots, ms, 3.0)
    )
    assert len(res3.taken) == 2  # one BTC lot allowed by the allowance


def test_parse_account() -> None:
    from orderflow.backtest.__main__ import parse_account

    s = load_settings(CONFIG_PATH)
    assert parse_account("85,5,10", s) == (85.0, AccountSizing(5, 10, 0.0))
    assert parse_account("85,5,10,150", s)[1] == AccountSizing(5, 10, 150)
    with pytest.raises(SystemExit):
        parse_account("85,10,5", s)
    assert parse_account(None, s)[1] is None  # % risk sizing by default
