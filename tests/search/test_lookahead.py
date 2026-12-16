"""Look-ahead bias: mutate everything after T with extreme random values; every output
up to T must be bit-for-bit identical."""

from __future__ import annotations

import shutil
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np

from orderflow.search.data import FoldContext, htf_trend, load_dataset
from orderflow.search.simulator import CostModel, RiskModel, run_portfolio
from orderflow.search.strategies import FAMILIES, base_mask, entry_rows


def _mutate_after(src: Path, dst: Path, cut: int, seed: int) -> None:
    shutil.copytree(src, dst)
    rng = np.random.default_rng(seed)
    for f in dst.glob("bars-*.npz"):
        z = dict(np.load(f))
        after = z["t"] > cut
        k = int(after.sum())
        base = rng.integers(1, 10**9, k)
        z["o"][after] = base
        z["c"][after] = base + rng.integers(0, 10**6, k)
        z["h"][after] = np.maximum(z["o"][after], z["c"][after]) + rng.integers(0, 10**7, k)
        z["l"][after] = np.maximum(
            1, np.minimum(z["o"][after], z["c"][after]) - rng.integers(0, 10**7, k)
        )
        z["v"][after] = rng.uniform(1, 1e12, k)
        np.savez_compressed(f, **z)


def test_search_outputs_before_t_ignore_the_future(synthetic_dir: Path, tmp_path: Path) -> None:
    ds = load_dataset(synthetic_dir)
    cut = int(ds.start + (ds.end - ds.start) * 0.6)
    cut -= cut % 86_400
    _mutate_after(synthetic_dir, tmp_path / "mut", cut, 1)
    dm = load_dataset(tmp_path / "mut")
    s, m = ds.setups, dm.setups
    before = s.ts <= cut
    assert np.array_equal(s.ts, m.ts)
    for name in ("i0", "atr_d", "er20", "value_1h", "blocked_gap", "hour", "structural_veto"):
        assert np.array_equal(getattr(s, name)[before], getattr(m, name)[before], equal_nan=True), (
            name
        )
    for tf, lb in (("4h", 10), ("1d", 20)):
        a, b = htf_trend(ds, tf, lb), htf_trend(dm, tf, lb)
        assert np.array_equal(a[0][before], b[0][before], equal_nan=True)
        assert np.array_equal(a[1][before], b[1][before], equal_nan=True)
    ca, cb = FoldContext.fit(ds, ds.start, cut), FoldContext.fit(dm, dm.start, cut)
    assert ca.median_atr == cb.median_atr and ca.er_median == cb.er_median
    assert all(np.array_equal(ca.atr_d_sorted[k], cb.atr_d_sorted[k]) for k in ca.atr_d_sorted)
    assert np.array_equal(
        ca.atr_percentile(ds)[before], cb.atr_percentile(dm)[before], equal_nan=True
    )
    fam = FAMILIES["sweep_reclaim"]
    p = {"min_score": 0.3, "min_ext_below_atr": 0.1, "stop_buffer_atr": 0.2, "target_r": 1.5,
         "max_hold_h": 24, "atr_pct_max": 0.9}  # fmt: skip
    ra = entry_rows(ds, fam, ca, p, base_mask(ds))
    rb = entry_rows(dm, fam, cb, p, base_mask(dm))
    assert np.array_equal(ra[s.ts[ra] <= cut], rb[m.ts[rb] <= cut])
    pa = run_portfolio(
        ds, ra, fam.entry(p), fam.exit(p), ca, CostModel(), RiskModel(), ds.start, cut
    )
    pb = run_portfolio(
        dm, rb, fam.entry(p), fam.exit(p), cb, CostModel(), RiskModel(), dm.start, cut
    )
    closed_a = [t for t in pa.trades if t.fill.exit_t < cut]
    closed_b = [t for t in pb.trades if t.fill.exit_t < cut]
    assert closed_a and [(t.fill, t.qty, t.pnl) for t in closed_a] == [
        (t.fill, t.qty, t.pnl) for t in closed_b
    ]


def test_recorded_setups_before_t_ignore_the_future() -> None:
    """The replay side: the same trades up to T, wild trades after: every setup row recorded
    up to T is identical."""
    from dataclasses import replace
    from decimal import Decimal

    from orderflow.backtest.__main__ import demo_trades, strategy_settings
    from orderflow.backtest.simulate import simulate_strategies
    from orderflow.core.sessions import SessionCalendar
    from orderflow.runtime.__main__ import load_offline_instruments
    from orderflow.search.data.record import SetupRecorder

    from ..conftest import CONFIG_PATH

    st = strategy_settings(CONFIG_PATH, None, ["standard"])
    s = st["standard"]
    cal = SessionCalendar.from_settings(s.session)
    inst = load_offline_instruments(Path(CONFIG_PATH).parent / "instruments.yaml")["BTCUSDT"]
    first, last = date(2026, 11, 20), date(2026, 11, 30)
    trades = list(demo_trades(inst, cal, first, last))
    cut = datetime(2026, 11, 26, 9, tzinfo=UTC)
    rng = np.random.default_rng(5)
    wild = [replace(t, price=Decimal(int(rng.integers(1, 10**7))) / 10,
                    size=Decimal(int(rng.integers(1, 10**6))) / 1000) if t.ts > cut else t
            for t in trades]  # fmt: skip
    rows = []
    for stream in (trades, wild):
        rec = SetupRecorder(s)
        simulate_strategies(st, inst, stream, cal.session(first).start, on_scan=rec)
        rows.append([r for r in rec.rows if datetime.fromisoformat(r[0]) <= cut])
    assert rows[0] and rows[0] == rows[1]


def test_bar_signals_before_t_ignore_the_future(synthetic_dir: Path, tmp_path: Path) -> None:
    from orderflow.search.data import bar_book, daily_range, rolling_vwap
    from orderflow.search.strategies import FAMILIES, base_mask, selection

    ds = load_dataset(synthetic_dir)
    cut = int(ds.start + (ds.end - ds.start) * 0.6)
    cut -= cut % 86_400
    _mutate_after(synthetic_dir, tmp_path / "mut", cut, 2)
    dm = load_dataset(tmp_path / "mut")
    a, b = bar_book(ds), bar_book(dm)
    before = a.ts <= cut
    assert np.array_equal(a.ts, b.ts) and np.array_equal(a.i0, b.i0)
    assert np.all(a.ts[a.i0 >= 0] <= ds.bars["BTCUSDT"].t[-1] + 60)
    for name in ("atr_d", "er20", "value_1h"):
        assert np.array_equal(getattr(a, name)[before], getattr(b, name)[before], equal_nan=True)
    assert np.array_equal(a.num["last"][before], b.num["last"][before])
    for h in (4, 24):
        assert np.array_equal(rolling_vwap(ds, a, h)[before], rolling_vwap(dm, b, h)[before],
                              equal_nan=True)  # fmt: skip
    for n in (3, 10):
        for x, y in zip(daily_range(ds, a, n), daily_range(dm, b, n), strict=True):
            assert np.array_equal(x[before], y[before], equal_nan=True)
    ctx_a, ctx_b = FoldContext.fit(ds, ds.start, cut), FoldContext.fit(dm, dm.start, cut)
    p = {"side": "both", "vwap_hours": 12, "entry_dev_atr": 0.3, "stop_atr": 1.0,
         "target_frac": 1.0, "max_er": 1.0}  # fmt: skip
    fam = FAMILIES["vwap_stretch"]
    _, sa = selection(ds, fam, ctx_a, p, base_mask(ds))
    _, sb = selection(dm, fam, ctx_b, p, base_mask(dm))
    ka, kb = a.ts[sa.rows] <= cut, b.ts[sb.rows] <= cut
    assert ka.sum() > 10 and np.array_equal(sa.rows[ka], sb.rows[kb])
    assert set(np.unique(sa.direction)) == {-1, 1}
    for x, y in ((sa.direction, sb.direction), (sa.stop_px, sb.stop_px),
                 (sa.target_px, sb.target_px)):  # fmt: skip
        assert np.array_equal(x[ka], y[kb])
    # and a 5-minute row only ever enters after its bar closed
    bars = ds.bars["BTCUSDT"]
    m = (a.sym == 0) & (a.i0 >= 0)
    assert np.all(bars.t[a.i0[m]] >= a.ts[m])
    assert np.all(bars.t[np.clip(a.i0[m] - 1, 0, None)] < a.ts[m])
