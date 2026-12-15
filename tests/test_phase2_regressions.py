"""Phase 2 regression tests: closed-bar scanning, data integrity, signals, and backtest validity."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from orderflow.adapters import bybit as bb
from orderflow.backtest.portfolio import PortfolioResult, Taken, simulate_portfolio
from orderflow.backtest.report import write_report
from orderflow.backtest.simulate import Candidate, FillModel, step
from orderflow.backtest.walkforward import Fold, WalkForward, _train_between
from orderflow.core.config import Feed, Settings, Venue, load_settings
from orderflow.core.models import BookLevel, BookUpdate, Instrument, OptionQuote, Side, Trade
from orderflow.core.orderbook import L2Book
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.absorption import (
    AbsorptionContext,
    AbsorptionEvent,
    AbsorptionStatus,
    IcebergDetector,
    IcebergEvent,
    _match_iceberg,
)
from orderflow.modules.amt import tails
from orderflow.modules.exhaustion import score_exhaustion
from orderflow.modules.footprint import FootprintBuilder
from orderflow.modules.gex import compute_gex
from orderflow.modules.profile import RowGrid, TPOProfile, VolumeProfile
from orderflow.modules.scanner import relative_volume
from orderflow.modules.scoring import _absorption
from orderflow.pipeline.bars import BarBuilder, epoch_buckets
from orderflow.pipeline.replay import HistoryBuilder
from orderflow.runtime.__main__ import load_offline_instruments
from orderflow.runtime.feeds import Feed as BaseFeed
from orderflow.runtime.screener import screen_row
from orderflow.runtime.service import Runtime
from orderflow.runtime.warmup import kline_to_trades
from orderflow.storage.writer import BatchWriter, trade_row

from .conftest import CONFIG_PATH, KEY, trade, utc
from .test_amt import GRID as AMT_GRID
from .test_amt import pbar
from .test_bybit import FakeBybit, hourly, ok
from .test_footprint import FIVE, series
from .test_scanner import TODAY, five_min

D = Decimal
S = load_settings(CONFIG_PATH)
ROOT = CONFIG_PATH.parents[1]
T0 = utc(2026, 12, 15, 0, 0)


# --------------------------------------------------------------------------- bar & snapshot integrity


def test_closed_bars_only_excludes_one_trade_forming_bar(
    btc: Instrument, cairo: SessionCalendar
) -> None:
    hb = HistoryBuilder(btc, S, cairo)
    t_bar0 = cairo.session(TODAY).start + timedelta(seconds=10)
    t_bar1 = cairo.session(TODAY).start + timedelta(minutes=5, seconds=1)
    hb.on_trade(trade(t_bar0, "100000.0", "2.0", Side.BUY, 1))
    hb.on_trade(trade(t_bar0 + timedelta(seconds=30), "100010.0", "3.0", Side.SELL, 2))
    hb.on_trade(trade(t_bar1, "99990.0", "0.01", Side.SELL, 3))  # 1-trade forming bar

    full = hb.snapshot()
    closed = hb.snapshot(closed_bars_only=True)
    assert len(full.footprint) == 2 and len(closed.footprint) == 1
    assert len(full.history.intraday) == 2 and len(closed.history.intraday) == 1
    assert closed.footprint[0].trade_count == 2
    assert closed.history.last_price == D("99990.0")


def test_bar_builder_and_footprint_drop_late_trades_after_flush(btc: Instrument) -> None:
    bb_1m = BarBuilder("1m", epoch_buckets(timedelta(minutes=1)))
    bb_1m.on_trade(trade(utc(2026, 1, 1, 0, 1, 10), "100", "1", Side.BUY, 1))
    assert len(bb_1m.flush_until(utc(2026, 1, 1, 0, 2, 0))) == 1
    # Late trade arriving after clock flush must be dropped, not open a duplicate bar
    assert bb_1m.on_trade(trade(utc(2026, 1, 1, 0, 1, 55), "100", "1", Side.BUY, 2)) == []
    assert bb_1m.late_trades == 1 and bb_1m.partial(KEY) is None

    fpb = FootprintBuilder(btc, "5m", epoch_buckets(FIVE), 10, S.footprint)
    fpb.on_trade(trade(T0 + timedelta(seconds=10), "100", "1", Side.BUY, 1))
    assert len(fpb.flush_until(T0 + FIVE)) == 1
    assert fpb.on_trade(trade(T0 + FIVE - timedelta(seconds=1), "100", "1", Side.BUY, 2)) == []
    assert fpb.late_trades == 1 and fpb.partial() is None


def test_volume_profile_merge_cache_uses_unique_ids() -> None:
    seen_uids: set[int] = set()
    for k in range(1, 30):
        vp = VolumeProfile(D("0.1"))
        seen_uids.add(vp._uid)
        vp.add(trade(T0, "100.0", str(k), Side.BUY, k))
        merged = VolumeProfile.merge([vp])
        assert merged.total_volume() == D(k)
    assert len(seen_uids) == 29


def test_warmup_one_sided_kline_preserves_ohlc_and_delta(btc: Instrument) -> None:
    all_buy_up = [
        1765792800000, "100.0", "105.0", "98.0", "104.0", "8",
        1765792859999, "0", 10, "8", "0", "0",
    ]  # fmt: skip
    up_trades = kline_to_trades(all_buy_up, btc)
    assert [t.price for t in up_trades] == [D("100.0"), D("98.0"), D("105.0"), D("104.0")]
    assert [t.aggressor for t in up_trades] == [Side.BUY] * 4
    assert sum(t.size for t in up_trades) == D(8)
    assert sum(t.signed_size for t in up_trades) == D(8)


# --------------------------------------------------------------------------- signal modules


def test_absorption_distance_rejects_stale_absorption_far_below_low() -> None:
    low = D("100000")
    atr_val = D("1000")
    far_below = AbsorptionEvent(
        Side.BUY, T0, D("95000"), D("95010"), D(40), 5.0, 0.9, D("94990"),
        D("95000"), 2, AbsorptionStatus.CONFIRMED, None,
    )  # fmt: skip
    near_below = AbsorptionEvent(
        Side.BUY, T0, D("99900"), D("99910"), D(40), 5.0, 0.9, D("99890"),
        D("99900"), 2, AbsorptionStatus.CONFIRMED, None,
    )  # fmt: skip
    cand = SimpleNamespace(session_low=low, last_price=low, atr=atr_val)

    r_far = SimpleNamespace(
        candidate=cand,
        absorption=AbsorptionContext((far_below,), far_below, None, 0, 0, False, ()),
    )
    assert _absorption(r_far, S.scoring)[0] == 0.0  # type: ignore[arg-type]

    r_near = SimpleNamespace(
        candidate=cand,
        absorption=AbsorptionContext((near_below,), near_below, None, 0, 0, False, ()),
    )
    assert _absorption(r_near, S.scoring)[0] == 1.0  # type: ignore[arg-type]


def test_iceberg_exclusive_upper_bound_and_empty_book_reset() -> None:
    ev_top = IcebergEvent(Side.BUY, D("101"), D(30), D(5), 3, T0, T0)
    ev_in = IcebergEvent(Side.BUY, D("100"), D(30), D(5), 3, T0, T0)
    assert _match_iceberg(Side.BUY, D("100"), D("101"), T0, T0 + FIVE, [ev_top]) is False
    assert _match_iceberg(Side.BUY, D("100"), D("101"), T0, T0 + FIVE, [ev_in]) is True

    cfg = S.iceberg.model_copy(update={"min_executed_notional": 0})
    det = IcebergDetector(KEY, cfg)
    b = L2Book(KEY)
    b.apply_snapshot(
        BookUpdate(KEY, T0, (BookLevel(D("100"), D("1")),), (BookLevel(D("101"), D("1")),), True, 1)
    )
    det.on_book(b, T0)
    det.on_trade(trade(T0 + timedelta(seconds=1), "100", "1", Side.SELL, 1))
    det.on_book(b, T0 + timedelta(seconds=1))  # 1 refresh accumulated
    b.clear()
    det.on_book(b, T0 + timedelta(seconds=2))  # empty book clears watch
    b.apply_snapshot(
        BookUpdate(
            KEY,
            T0 + timedelta(seconds=3),
            (BookLevel(D("100"), D("1")),),
            (BookLevel(D("101"), D("1")),),
            True,
            2,
        )
    )
    det.on_book(b, T0 + timedelta(seconds=3))
    det.on_trade(trade(T0 + timedelta(seconds=4), "100", "1", Side.SELL, 2))
    # Only 1 refresh since book cleared -> must NOT trigger min_refreshes=2
    assert det.on_book(b, T0 + timedelta(seconds=4)) == []


def test_rvol_mid_bar_does_not_count_unclosed_prior_bar(cairo: SessionCalendar) -> None:
    prior = five_min(cairo.session(TODAY - timedelta(days=1)).start, [100] * 10, volume=10)
    today_start = cairo.session(TODAY).start
    today = five_min(today_start, [100] * 2, volume=10)  # 2 closed 5m bars (0..10m)
    # Query at 12m elapsed (mid-bar): prior session should only count its 2 bars ending <= 12m
    rv = relative_volume(cairo, prior + today, today_start + timedelta(minutes=12), 1)
    assert rv == pytest.approx(1.0)


def test_exhaustion_uses_full_divergence_lookback_and_latest_push() -> None:
    fp = S.footprint.model_copy(update={"pivot_left_bars": 2, "pivot_right_bars": 1})
    # 32 bars (> exhaustion.lookback_bars=24, < footprint.divergence_lookback_bars=48):
    # first swing low at index 2 (outside 24-bar window), second at index 30 (latest push).
    spec: list[tuple[float, float, float]] = [
        (105, 107, -1),
        (103, 106, -2),
        (100, 104, -20),
        *[(102, 105, 1) for _ in range(26)],
        (101, 104, 1),
        (99, 103, 1),
        (101, 104, 1),
    ]
    bars = series(spec)
    r = score_exhaustion(bars, S.exhaustion, fp)
    assert r.components["divergence"] == 1.0


def test_amt_disjoint_tpo_periods_return_no_tails() -> None:
    tpo = TPOProfile.build(AMT_GRID, [pbar(0, 100, 105), pbar(1, 106, 110)])
    assert tails(tpo) == (0, 0)


def test_gex_zero_gamma_ignores_far_otm_underflow() -> None:
    now = utc(2026, 12, 15, 10)
    exp = now + timedelta(days=1)
    # Calls only with tiny IV: positive gamma near 100k, underflows to 0.0 far OTM.
    q = OptionQuote(
        "BTC", "BTC-16DEC26-100000-C", exp, D(100_000), True, D(100), D("0.01"), D(100_000), now
    )
    res = compute_gex("BTC", [q], D(100_000), now, S.gex)
    assert res.net_gex > 0 and res.zero_gamma is None


# --------------------------------------------------------------------------- backtest validity


NO_COST = FillModel(slip=0.0, through=0.0, taker=0.0, maker=0.0, be_after=0, be_offset=0.0)


def _closed_cand(
    cid: str,
    symbol: str,
    entry_ts: datetime,
    exit_ts: datetime,
    entry_px: float,
    exit_px: float,
    risk_per_unit: float,
    stop_px: float,
    score: float = 0.8,
    rr: float = 2.5,
) -> Candidate:
    c = Candidate(
        cid,
        symbol,
        entry_ts,
        score,
        rr,
        risk_per_unit,
        stop_px,
        [(entry_px + 1000.0, 1.0)],
        {"low_type": "3D"},
    )
    step(c, entry_px, entry_ts, NO_COST)
    step(c, exit_px, exit_ts, NO_COST)
    return c


def test_portfolio_overnight_loss_leverage_cap_and_zero_equity(cairo: SessionCalendar) -> None:
    day1 = cairo.session(date(2026, 3, 2)).start + timedelta(hours=10)
    day2_early = cairo.session(date(2026, 3, 3)).start + timedelta(hours=1)
    day2_later = cairo.session(date(2026, 3, 3)).start + timedelta(hours=5)

    # Overnight trade enters on day 1, stops out on day 2 for -5R = -2.5% (exceeds 2% daily limit)
    overnight = _closed_cand("o1", "BTCUSDT", day1, day2_early, 100.0, 50.0, 10.0, 90.0)
    next_day = _closed_cand(
        "o2", "ETHUSDT", day2_later, day2_later + timedelta(hours=1), 100.0, 1100.0, 10.0, 90.0
    )
    res = simulate_portfolio([overnight, next_day], S, cairo, 0.6, 2.0, 10_000.0)
    assert [t.candidate.cid for t in res.taken] == ["o1"]
    assert res.skipped.get("daily loss limit") == 1

    # Tight-stop trade: 0.05% risk/unit would require 10x leverage for 0.5% risk; capped to 3x
    tight = _closed_cand(
        "t1", "BTCUSDT", day1, day1 + timedelta(hours=1), 100.0, 99.95, 0.05, 99.95
    )
    res_lev = simulate_portfolio([tight], S, cairo, 0.6, 2.0, 10_000.0)
    assert res_lev.taken[0].risk_usd == pytest.approx(10_000.0 * S.execution.max_leverage * 0.0005)

    # Blown equity (<= 0) skips subsequent trades instead of flipping sign
    wipeout = _closed_cand("w1", "BTCUSDT", day1, day1 + timedelta(minutes=10), 100.0, -2900.0, 10.0, 90.0)
    after = _closed_cand(
        "w2", "ETHUSDT", day2_later, day2_later + timedelta(hours=1), 100.0, 90.0, 10.0, 90.0
    )
    res_zero = simulate_portfolio([wipeout, after], S, cairo, 0.6, 2.0, 10_000.0)
    assert [t.candidate.cid for t in res_zero.taken] == ["w1"]
    assert res_zero.skipped.get("no equity") == 1


def test_walk_forward_train_excludes_trades_closing_after_fold_edge(
    cairo: SessionCalendar,
) -> None:
    s0 = cairo.session(date(2026, 3, 2)).start
    edge = s0 + timedelta(days=5)
    clean = _closed_cand("c1", "BTCUSDT", s0, s0 + timedelta(hours=2), 100.0, 90.0, 10.0, 90.0)
    leaking = _closed_cand(
        "c2", "ETHUSDT", edge - timedelta(hours=1), edge + timedelta(hours=2), 100.0, 90.0, 10.0, 90.0
    )
    assert [c.cid for c in _train_between([clean, leaking], s0, edge)] == ["c1"]


def test_report_oos_curve_monotonic_and_cairo_fold_dates(
    tmp_path: Path, cairo: SessionCalendar
) -> None:
    d1, d2, d3 = date(2026, 12, 12), date(2026, 12, 13), date(2026, 12, 14)
    s1, s2, s3 = cairo.session(d1), cairo.session(d2), cairo.session(d3)
    # Fold 1 trade closes AFTER fold 2 trade
    c1 = _closed_cand("f1", "BTCUSDT", s2.start + timedelta(hours=1), s3.start + timedelta(hours=6), 100.0, 90.0, 10.0, 90.0)
    c2 = _closed_cand("f2", "ETHUSDT", s3.start + timedelta(hours=1), s3.start + timedelta(hours=2), 100.0, 90.0, 10.0, 90.0)
    f1_res = PortfolioResult(10_000.0, [Taken(c1, 50.0, -50.0)], {}, [(c1.exit_ts, 9950.0)])  # type: ignore[list-item]
    f2_res = PortfolioResult(9950.0, [Taken(c2, 50.0, -50.0)], {}, [(c2.exit_ts, 9900.0)])  # type: ignore[list-item]
    wf = WalkForward(
        [
            Fold(1, s1.start, s2.start, s3.start, (0.6, 2.0), "grid", 0.1, 5, f1_res),
            Fold(2, s1.start, s3.start, s3.end, (0.6, 2.0), "grid", 0.1, 5, f2_res),
        ],
        20,
        (0.6, 2.0),
        0.0,
        0,
    )
    cfg_res = PortfolioResult(10_000.0)
    write_report(tmp_path, S, cairo, ["BTCUSDT"], d1, d3, [c1, c2], cfg_res, wf, False, {"BTCUSDT": 2})
    md = (tmp_path / "README.md").read_text(encoding="utf-8")
    # Must show Cairo date 2026-12-12, NOT UTC 2026-12-11
    assert "| 1 | 2026-12-12 | 2026-12-13 → 2026-12-13 |" in md
    assert "| 2 | 2026-12-12 | 2026-12-14 → 2026-12-14 |" in md


# --------------------------------------------------------------------------- storage, screener, adapters, runtime


async def test_batch_writer_restores_rows_on_write_failure() -> None:
    class FlakyConn:
        def __init__(self) -> None:
            self.fail = True
            self.written = 0

        async def execute(self, _query: str, *_args: Any) -> str:
            return "OK"

        async def copy_records_to_table(self, _table: str, *, records: Any, columns: Any) -> str:
            if self.fail:
                self.fail = False
                raise RuntimeError("db down")
            self.written += len(records)
            return "COPY"

    conn = FlakyConn()
    w = BatchWriter(conn, batch_size=10)
    await w.add("trades", trade_row(trade(T0, "100", "1", Side.BUY, 1)))
    with pytest.raises(RuntimeError, match="db down"):
        await w.flush()
    assert w.pending() == 1 and w.rows_written == 0
    await w.flush()
    assert w.pending() == 0 and conn.written == 1 and w.rows_written == 1


async def test_bybit_fetch_klines_drops_unclosed_5m_candle() -> None:
    fake = FakeBybit()
    start = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    end = start + timedelta(minutes=12)  # 00:00 and 00:05 are closed; 00:10 is still open!
    t0 = int(start.timestamp() * 1000)
    rows = [
        [str(t0 + 600_000), "1", "2", "1", "2", "5", "5"],  # 00:10 (unclosed at 00:12)
        [str(t0 + 300_000), "1", "2", "1", "2", "5", "5"],  # 00:05 (closed)
        [str(t0), "1", "2", "1", "2", "5", "5"],  # 00:00 (closed)
    ]
    fake.results[("GET", bb.KLINE_PATH)] = ok({"list": rows})
    async with httpx.AsyncClient(
        base_url="https://x", transport=httpx.MockTransport(fake.handler)
    ) as c:
        got = await bb.fetch_klines(c, "BTCUSDT", "5", start, end)
    assert [int(r[0]) for r in got] == [t0, t0 + 300_000]


def test_screener_flags_swept_when_price_below_low_before_first_hourly_bar(
    cairo: SessionCalendar,
) -> None:
    now = cairo.session(TODAY).start + timedelta(minutes=10)
    inst = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)[
        "SOLUSDT"
    ]
    lows = [100.0] * 16
    # Only completed prior sessions (no hourly bar yet for today -> today_low is None)
    prior_only = [
        r for r in hourly(cairo, now, lows, 100.0, 99.0) if int(r[0]) < int(cairo.session(TODAY).start.timestamp() * 1000)
    ]
    row = screen_row(inst, prior_only, D("99.0"), 5e7, cairo, S, now)
    assert row is not None and row.swept is True


async def test_runtime_feed_retry_resets_builder_and_avoids_nested_data_path(
    tmp_path: Path,
) -> None:
    offline = load_offline_instruments(ROOT / "config" / "instruments.yaml")
    s: Settings = S.model_copy(
        update={
            "runtime": S.runtime.model_copy(update={"feed": Feed.SYNTHETIC}),
            "scoring": S.scoring.model_copy(update={"decision_log_path": None}),
            "news": S.news.model_copy(update={"calendar_path": None}),
        }
    )

    class RetryFeed(BaseFeed):
        def __init__(self) -> None:
            self.books = {}
            self.attempts = 0

        async def load_instruments(self) -> dict[str, Instrument]:
            return {"BTCUSDT": offline["BTCUSDT"]}

        async def run(self, on_trade: Any, on_book: Any, warmed_up: Any) -> None:
            self.attempts += 1
            await on_trade(trade(T0, "100000.0", "2.5", Side.BUY, 1), False)
            if self.attempts == 1:
                raise RuntimeError("temporary disconnect")
            warmed_up()

    data_dir = tmp_path / "data"
    rt = Runtime(s, data_dir, ROOT, offline, feed=RetryFeed())
    assert rt.data_path("data/state.sqlite") == str(data_dir / "state.sqlite")
    await rt.start()
    # Patch sleep to avoid waiting 5s backoff
    orig_sleep = asyncio.sleep

    async def fast_sleep(_d: float) -> None:
        await orig_sleep(0)

    asyncio.sleep = fast_sleep  # type: ignore[assignment]
    try:
        await rt._feed_loop()
    finally:
        asyncio.sleep = orig_sleep  # type: ignore[assignment]
    # Volume must be 2.5 (1x), NOT 5.0 (double-counted across retry)
    prof = next(iter(rt.builders["BTCUSDT"].profiles.values()))
    assert prof.total_volume() == D("2.5")
