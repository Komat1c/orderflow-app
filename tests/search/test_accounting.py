"""Accounting and execution sanity on hand-built candles: every number checked by hand."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from orderflow.search.data import Bars, Integrity, integrity_gate
from orderflow.search.simulator import (
    CostModel,
    EntrySpec,
    ExitSpec,
    RiskModel,
    run_portfolio,
    simulate_fill,
)

from .conftest import make_bars

T0 = 1_700_000_000 - 1_700_000_000 % 28_800  # an 8-hour funding boundary
FREE = CostModel(0.0, 0.0, 0.0, 0.0, 0.0, False, 0.0)


def fill(
    b: Bars,
    ex: ExitSpec,
    entry: EntrySpec | None = None,
    costs: CostModel = FREE,
    last: float = 100.0,
    atr: float = 1.0,
    low: float = 99.0,
    median: float = 1.0,
):
    return simulate_fill(
        b, 0, 0, 1, last, atr, low, [], float("nan"), entry or EntrySpec(), ex, costs, median
    )


def test_entry_is_the_next_bar_open_never_the_signal_bar() -> None:
    b = make_bars(
        [
            (T0, 100, 100, 100, 100),
            (T0 + 60, 101, 101.5, 100.5, 101),
            (T0 + 120, 101, 104, 101, 104),
        ]
    )
    f = fill(b, ExitSpec(stop_buffer_atr=0.5, target_r=1.0))
    assert not isinstance(f, str)
    assert f.entry_t == T0 + 60 and f.entry_px == 101.0  # bar 1 open, not bar 0's close
    assert f.risk_px == pytest.approx(101 - 98.5)  # stop = 99 - 0.5 x 1
    assert f.reason == "target" and f.exit_t == T0 + 120  # 103.5 traded through at bar 2


def test_stop_is_taken_first_when_a_bar_holds_both() -> None:
    b = make_bars(
        [(T0, 100, 100, 100, 100), (T0 + 60, 100, 100, 100, 100), (T0 + 120, 100, 103, 98, 101)]
    )  # stop 98.5 and target 101.5 both inside
    f = fill(b, ExitSpec(stop_buffer_atr=0.5, target_r=1.0), last=100.0)
    assert not isinstance(f, str)
    assert f.reason == "stop" and f.net_px == pytest.approx(98.5 - 100.0)


def test_a_bar_opening_through_the_stop_fills_at_its_open() -> None:
    b = make_bars(
        [(T0, 100, 100, 100, 100), (T0 + 60, 100, 100, 100, 100), (T0 + 120, 97, 97.5, 96, 97)]
    )
    f = fill(b, ExitSpec(stop_buffer_atr=0.5, target_r=1.0))
    assert not isinstance(f, str) and f.reason == "gap stop" and f.net_px == pytest.approx(-3.0)


def test_maker_limit_fills_only_strictly_through_and_expires() -> None:
    rows = [(T0, 100, 100, 100, 100), (T0 + 60, 100.4, 100.5, 99.5, 100),  # low == limit
            (T0 + 120, 100, 100.2, 99.6, 100), (T0 + 180, 100, 100, 99.4, 99.6),
            (T0 + 240, 99.6, 104, 99.6, 104)]  # fmt: skip
    b = make_bars(rows)
    ex = ExitSpec(stop_buffer_atr=0.5, target_r=1.0)
    lim = EntrySpec("limit", limit_offset_atr=0.5, expiry_bars=2)  # limit 99.5, bars 1-2 only
    assert fill(b, ex, lim) == "limit entry not filled"  # touched at 99.5, never through
    f = fill(b, ex, EntrySpec("limit", limit_offset_atr=0.5, expiry_bars=3))
    assert not isinstance(f, str) and f.entry_t == T0 + 180 and f.entry_px == 99.5


def test_volatility_scaled_slippage_and_market_costs() -> None:
    c = CostModel(
        maker=0.0002,
        taker=0.00055,
        half_spread=0.0001,
        base_slippage=0.0003,
        vol_slope_k=0.5,
        funding_enabled=False,
    )
    assert c.slippage(1.0, 1.0) == pytest.approx(0.0003)
    assert c.slippage(0.5, 1.0) == pytest.approx(0.0003)  # calmer than median: no discount
    assert c.slippage(3.0, 1.0) == pytest.approx(0.0003 * (1 + 0.5 * 2))
    assert c.scaled(2.0).slippage(3.0, 1.0) == pytest.approx(0.0012)
    b = make_bars(
        [(T0, 100, 100, 100, 100), (T0 + 60, 100, 100, 100, 100), (T0 + 120, 100, 103, 100, 103)]
    )
    f = fill(b, ExitSpec(stop_buffer_atr=0.5, target_r=1.0), costs=c, atr=3.0, median=1.0)
    assert not isinstance(f, str)
    entry = 100 * (1 + 0.0001 + 0.0006)
    assert f.entry_px == pytest.approx(entry)
    tp = entry + (entry - 97.5)  # stop = 99 - 0.5 x ATR 3
    assert f.net_px == pytest.approx(tp - entry - entry * 0.00055 - tp * 0.0002)


def test_funding_is_charged_at_each_8h_boundary_crossed() -> None:
    c = CostModel(0.0, 0.0, 0.0, 0.0, 0.0, True, 0.0001)
    start = T0 - 120  # signal 2 minutes before a funding time
    rows = [(start + 60 * i, 100, 100.2, 99.8, 100) for i in range(int(9 * 3600 / 60))]
    rows.append((start + 9 * 3600, 100, 110, 100, 110))  # target after 16:00 + ...
    b = make_bars(rows)
    f = fill(b, ExitSpec(stop_buffer_atr=0.5, target_r=5.0, max_hold_h=48), costs=c)
    assert not isinstance(f, str)
    crossed = f.exit_t // 28_800 - f.entry_t // 28_800
    assert crossed == 2  # 08h and 16h boundaries
    assert f.funding_px == pytest.approx(2 * 0.0001 * 100)


def test_gap_blocks_entries_until_the_block_ends() -> None:
    raw = {"symbol": "X", "tick": 0.1, "seconds": 60,
           "t": np.array([0, 60, 120, 5000, 5060]), "o": np.full(5, 1000), "h": np.full(5, 1001),
           "l": np.full(5, 999), "c": np.full(5, 1000), "v": np.array([1.0, 1, 0, 1, 1])}  # fmt: skip
    integ = Integrity()
    b = integrity_gate(raw, gap_seconds=900, integ=integ)
    assert integ.zero_value_bars == 1 and b.n == 4  # zero-value bar dropped, not filled in
    assert list(b.after_gap) == [False, False, True, False] and integ.gaps == 1


def test_integrity_gate_rejects_malformed_and_duplicates() -> None:
    raw = {"symbol": "X", "tick": 1.0, "seconds": 60, "t": np.array([0, 0, 60, 120]),
           "o": np.array([10, 10, 10, 10]), "h": np.array([11, 11, 9, 11]),
           "l": np.array([9, 9, 9, 9]), "c": np.array([10, 10, 10, 10]),
           "v": np.ones(4)}  # fmt: skip
    integ = Integrity()
    b = integrity_gate(raw, 900, integ)
    assert integ.duplicate_bars == 1 and integ.malformed_bars == 1 and list(b.t) == [0, 120]


def _portfolio_ds(n_sym: int = 2) -> SimpleNamespace:
    rows = [(T0 + 60 * i, 100, 100.3, 99.7, 100) for i in range(200)]
    bars = {f"S{i}": make_bars(rows) for i in range(n_sym)}
    ts = np.array([T0 + 30, T0 + 31, T0 + 32], dtype=np.int64)[: n_sym + 1]
    sym = np.array([0, 1, 0])[: ts.size]
    num = {"last": np.full(ts.size, 100.0), "atr": np.ones(ts.size),
           "session_low": np.full(ts.size, 99.0), "stop": np.full(ts.size, np.nan)}  # fmt: skip
    setups = SimpleNamespace(ts=ts, sym=sym, num=num, i0=np.ones(ts.size, dtype=np.int64),
                             targets=[[]] * ts.size, value_1h=np.full(ts.size, 1e9))  # fmt: skip
    return SimpleNamespace(symbols=list(bars), bars=bars, setups=setups)


def test_shared_equity_slots_and_clusters() -> None:
    ds = _portfolio_ds()
    ctx = SimpleNamespace(median_atr={0: 1.0, 1: 1.0})
    ex = ExitSpec(stop_buffer_atr=0.5, target_r=5.0)
    rows = np.arange(3)
    one = RiskModel(max_open=1)
    r = run_portfolio(ds, rows, EntrySpec(), ex, ctx, FREE, one, 0, 2**40)  # type: ignore[arg-type]
    assert len(r.trades) == 1 and r.skipped == {
        "max open positions": 1,
        "already in a trade on the symbol": 1,
    }
    cl = RiskModel(max_open=3, clusters={"c": ["S0", "S1"]}, cluster_slots=1)
    r = run_portfolio(ds, rows, EntrySpec(), ex, ctx, FREE, cl, 0, 2**40)  # type: ignore[arg-type]
    assert len(r.trades) == 1 and r.skipped["correlated cluster full"] == 1
    lev = RiskModel(max_open=3, max_leverage=1.0, risk_pct=10.0)  # wants 2.5 x equity
    r = run_portfolio(ds, rows, EntrySpec(), ex, ctx, FREE, lev, 0, 2**40)  # type: ignore[arg-type]
    t = r.trades[0]
    assert t.qty * t.fill.entry_px == pytest.approx(25_000.0)  # capped at 1x equity
    assert r.skipped.get("no margin or liquidity left") == 1  # second symbol: margin used up
    risk_usd = 25_000 * 0.005
    r = run_portfolio(ds, rows[:1], EntrySpec(), ex, ctx, FREE, RiskModel(), 0, 2**40)  # type: ignore[arg-type]
    assert r.trades[0].qty == pytest.approx(risk_usd / 1.5)  # risk / (100 - 98.5)


def test_short_mirrors_a_long_with_real_signed_costs_and_funding() -> None:
    c = CostModel(maker=0.0002, taker=0.00055, half_spread=0.0001, base_slippage=0.0003,
                  vol_slope_k=0.0, funding_enabled=True, funding_rate_8h=0.0001)  # fmt: skip
    start = T0 - 120
    rows = [(start, 100, 100, 100, 100), (start + 60, 100, 100.2, 99.8, 100)]
    rows += [(start + 120 + 60 * i, 100, 100.2, 99.8, 100) for i in range(5)]
    rows.append((start + 600, 100, 100.1, 97, 97.5))  # down through the target 98
    b = make_bars(rows)
    f = simulate_fill(b, 0, 0, 1, 100.0, 1.0, float("nan"), [], float("nan"), EntrySpec(),
                      ExitSpec(max_hold_h=24), c, 1.0, -1, 101.0, 98.0)  # fmt: skip
    assert not isinstance(f, str)
    entry = 100 * (1 - 0.0004)  # sells at the bid: half-spread + slippage below the open
    assert f.direction == -1 and f.entry_px == pytest.approx(entry)
    assert f.risk_px == pytest.approx(101.0 - entry)  # stop above
    assert f.reason == "target" and f.exit_t == start + 600
    crossed = f.exit_t // 28_800 - f.entry_t // 28_800
    assert crossed == 1  # the 8h boundary at T0
    gross = entry - 98.0 - entry * 0.00055 - 98.0 * 0.0002
    assert f.funding_px == pytest.approx(-0.0001 * entry)  # a short RECEIVES funding
    assert f.net_px == pytest.approx(gross + 0.0001 * entry)


def test_short_stop_above_and_conservative_order() -> None:
    rows = [
        (T0, 100, 100, 100, 100),
        (T0 + 60, 100, 100, 100, 100),
        (T0 + 120, 100, 101.5, 97, 100),
    ]  # both the stop 101 and the target 98 inside
    b = make_bars(rows)
    f = simulate_fill(b, 0, 0, 1, 100.0, 1.0, float("nan"), [], float("nan"), EntrySpec(),
                      ExitSpec(), FREE, 1.0, -1, 101.0, 98.0)  # fmt: skip
    assert not isinstance(f, str) and f.reason == "stop" and f.net_px == pytest.approx(-1.0)
    gap = make_bars(
        [
            (T0, 100, 100, 100, 100),
            (T0 + 60, 100, 100, 100, 100),
            (T0 + 120, 103, 103.5, 102.5, 103),
        ]
    )
    g = simulate_fill(gap, 0, 0, 1, 100.0, 1.0, float("nan"), [], float("nan"), EntrySpec(),
                      ExitSpec(), FREE, 1.0, -1, 101.0, 98.0)  # fmt: skip
    assert not isinstance(g, str) and g.reason == "gap stop" and g.net_px == pytest.approx(-3.0)
    lim = simulate_fill(b, 0, 0, 1, 100.0, 1.0, float("nan"), [], float("nan"),
                        EntrySpec("limit", 1.0, 2), ExitSpec(), FREE, 1.0, -1, 103.0, 98.0)  # fmt: skip
    assert not isinstance(lim, str) and lim.entry_px == 101.0  # sell limit 101, high 101.5 > it
