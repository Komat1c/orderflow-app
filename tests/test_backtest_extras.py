"""Bybit trade data, limit-order entries, chunked replays and the demo-vs-backtest check."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from orderflow.backtest import data
from orderflow.backtest.__main__ import Job, Part, chunk_jobs, merge_parts
from orderflow.backtest.reconcile import (
    DemoTrade,
    demo_trades,
    extract,
    match_trades,
    write_reconcile,
)
from orderflow.backtest.simulate import UNFILLED, Candidate, FillModel, step
from orderflow.core.config import DAY_TYPES, load_settings
from orderflow.core.models import AssetClass, Instrument, Side, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.modules.amt import DayType

from .conftest import CONFIG_PATH

T0 = datetime(2026, 3, 2, 8, tzinfo=UTC)
D = Decimal
BTC = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, D("0.1"), D("0.001"), D(5))
FM = FillModel(slip=1.0, through=1.0, taker=0.001, maker=0.0002, be_after=1, be_offset=0.0)


# --- Bybit trade files -------------------------------------------------------------------


def _bybit_file(path: Path, rows: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "timestamp,symbol,side,size,price,tickDirection,trdMatchID,grossValue,homeNotional,foreignNotional"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write("\n".join([head, *rows]) + "\n")


def test_bybit_files_are_sorted_merged_and_keep_the_taker_side(tmp_path: Path) -> None:
    s = T0.timestamp()
    path = data.day_file(tmp_path, "BTCUSDT", T0.date(), data.BYBIT)
    assert path.name == "BTCUSDT2026-03-02.csv.gz"
    # newest first (as some Bybit files are); two buys at 100.0 in the same second merge
    _bybit_file(path, [
        f"{s + 5.2:.4f},BTCUSDT,Buy,1.0,100.1,PlusTick,c,1,1,1",
        f"{s + 0.3:.4f},BTCUSDT,Sell,1.5,100.0,MinusTick,b,1,1,1",
        f"{s + 0.2:.4f},BTCUSDT,Buy,2.0,100.0,ZeroPlusTick,a2,1,1,1",
        f"{s + 0.1:.4f},BTCUSDT,Buy,1.0,100.0,PlusTick,a1,1,1,1",
    ])  # fmt: skip
    merged = list(data.load_bybit_trades([path], BTC, 1000))
    assert [(float(t.price), float(t.size), t.aggressor) for t in merged] == [
        (100.0, 3.0, Side.BUY), (100.0, 1.5, Side.SELL), (100.1, 1.0, Side.BUY)
    ]  # fmt: skip
    assert merged[0].ts == T0 + timedelta(milliseconds=100)
    raw = list(data.load_bybit_trades([path], BTC, 0))
    assert [t.ts for t in raw] == sorted(t.ts for t in raw) and len(raw) == 4


def test_stream_trades_reads_bybit_and_caches(tmp_path: Path) -> None:
    s = T0.timestamp()
    _bybit_file(data.day_file(tmp_path, "BTCUSDT", T0.date(), data.BYBIT),
                [f"{s:.4f},BTCUSDT,Sell,0.5,99.9,MinusTick,x,1,1,1"])  # fmt: skip
    got = list(data.stream_trades(tmp_path, "http://unused", BTC, T0.date(), T0.date(), 1000,
                                  download=False, source=data.BYBIT))  # fmt: skip
    assert [(t.price, t.aggressor) for t in got] == [(D("99.9"), Side.SELL)]
    assert data.compact_file(tmp_path, "BTCUSDT", T0.date(), 1000).exists()


def test_bybit_columns_must_be_known(tmp_path: Path) -> None:
    path = tmp_path / "x.csv.gz"
    with gzip.open(path, "wt") as fh:
        fh.write("time,what\n1,2\n")
    with pytest.raises(ValueError, match="unexpected Bybit columns"):
        list(data.load_bybit_trades([path], BTC, 1000))


# --- limit entries -----------------------------------------------------------------------


def _limit(deadline_s: float = 30) -> Candidate:
    return Candidate("c", "BTCUSDT", T0, 0.7, 2.0, 10.0, 90.0, [(110.0, 1.0)], {},
                     limit=100.0, entry_deadline=T0 + timedelta(seconds=deadline_s))  # fmt: skip


def test_limit_entry_fills_only_when_traded_through_and_pays_maker() -> None:
    c = _limit()
    step(c, 100.0, T0 + timedelta(seconds=1), FM)  # touched, not traded through
    assert c.entry is None and not c.closed
    step(c, 99.0, T0 + timedelta(seconds=2), FM)  # 1 tick-equivalent through: filled at 100
    assert c.entry == 100.0 and c.pnl_per_unit == pytest.approx(-100.0 * 0.0002)
    step(c, 111.0, T0 + timedelta(seconds=3), FM)
    assert c.exit_reason == "all targets" and c.r == pytest.approx((10 - 0.02 - 0.022) / 10)


def test_unfilled_limit_entry_is_cancelled_at_the_deadline() -> None:
    c = _limit(30)
    step(c, 101.0, T0 + timedelta(seconds=10), FM)
    step(c, 98.0, T0 + timedelta(seconds=31), FM)  # too late
    assert c.closed and c.entry is None and c.exit_reason == UNFILLED


def test_limit_fill_on_a_crash_through_the_stop_exits_at_once() -> None:
    c = _limit()
    step(c, 85.0, T0 + timedelta(seconds=1), FM)
    assert c.exit_reason == "entry below stop" and c.r < -1


# --- chunked replays -----------------------------------------------------------------------


def test_chunks_cover_the_period_and_only_inner_chunks_run_on() -> None:
    base = Job("c", None, BTC, "", "", False, False, None)
    jobs = chunk_jobs(base, date(2024, 1, 1), date(2024, 12, 31), 183, 5)
    assert [(j.first, j.last, j.exit_days) for j in jobs] == [
        ("2024-01-01", "2024-07-01", 5), ("2024-07-02", "2024-12-31", 0)
    ]  # fmt: skip


def test_merge_parts_joins_chunks_in_time_order() -> None:
    def c(ts: datetime) -> Candidate:
        return Candidate("x", "BTCUSDT", ts, 0.5, 2.0, 1.0, 90.0, [(110.0, 1.0)], {})

    late = Part("BTCUSDT", "2024-07-02", "2024-12-31", BTC, {"s": [c(T0 + timedelta(days=200))]},
                {"days": 183, "gex_days": 0}, {"s": {"setups": 3, "unfilled": 1}})  # fmt: skip
    early = Part("BTCUSDT", "2024-01-01", "2024-07-01", BTC, {"s": [c(T0)]},
                 {"days": 183, "gex_days": 2}, {"s": {"setups": 2, "unfilled": 0}})  # fmt: skip
    [m] = merge_parts(["BTCUSDT"], [late, early])
    assert [x.signal_ts for x in m.results["s"]] == [T0, T0 + timedelta(days=200)]
    assert m.coverage == {"days": 366, "gex_days": 2} and m.stats == {
        "s": {"setups": 5, "unfilled": 1}
    }
    assert (m.first, m.last) == ("2024-01-01", "2024-12-31")


def test_a_chunk_reaches_the_same_state_as_the_continuous_replay() -> None:
    """Chunk boundaries must not change any setup or result (warm-up covers all history the
    analysis keeps; the earlier chunk keeps replaying until its trades close)."""
    from orderflow.backtest.__main__ import demo_trades as synth
    from orderflow.backtest.__main__ import strategy_settings
    from orderflow.backtest.simulate import simulate_strategies, warmup_start
    from orderflow.runtime.__main__ import load_offline_instruments

    st = strategy_settings(CONFIG_PATH, None, ["standard"])
    s = st["standard"]
    cal = SessionCalendar.from_settings(s.session)
    inst = load_offline_instruments(Path(CONFIG_PATH).parent / "instruments.yaml")["BTCUSDT"]
    first, mid, last = date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 3)
    trades = list(synth(inst, cal, first, last))

    def since(d: date) -> list[Any]:
        w = warmup_start(s, datetime.combine(d, datetime.min.time(), UTC))
        return [t for t in trades if t.ts >= w]

    whole = simulate_strategies(st, inst, since(first), cal.session(first).start)["standard"]
    a = simulate_strategies(st, inst, since(first), cal.session(first).start,
                            evaluate_until=cal.session(mid).end)["standard"]  # fmt: skip
    nxt = mid + timedelta(days=1)
    b = simulate_strategies(st, inst, since(nxt), cal.session(nxt).start)["standard"]
    assert whole and a and b
    key = [(c.signal_ts, round(c.r, 9), c.exit_reason) for c in whole]
    assert key == [(c.signal_ts, round(c.r, 9), c.exit_reason) for c in a + b]


# --- demo vs backtest ----------------------------------------------------------------------


def _cand(ts: datetime, r_exit: float, symbol: str = "BTCUSDT", score: float = 0.7) -> Candidate:
    c = Candidate("x", symbol, ts, score, 2.0, 10.0, 90.0, [(120.0, 1.0)], {"strategy": "s1"})
    no = FillModel(0.0, 0.0, 0.0, 0.0, 0, 0.0)
    step(c, 100.0, ts + timedelta(seconds=1), no)
    step(c, r_exit, ts + timedelta(hours=1), no)
    return c


def _payload(tmp_path: Path, trades: list[dict[str, Any]]) -> Path:
    p = tmp_path / "demo.json"
    p.write_text(json.dumps({
        "version": 1, "overrides_yaml": "risk: {sizing: fixed_notional}\n",
        "instruments": {"BTCUSDT": {"tick_size": "0.1"}}, "trades": trades,
    }))  # fmt: skip
    return p


def test_demo_trades_match_their_backtest_setups(tmp_path: Path) -> None:
    settings = load_settings(CONFIG_PATH)
    cal = SessionCalendar.from_settings(settings.session)
    hit = _cand(T0, 90.0)  # -1R in the backtest
    other = _cand(T0 + timedelta(hours=5), 120.0)
    demo = [
        {"trade_id": "a", "symbol": "BTCUSDT", "strategy": "s1",
         "created": (T0 + timedelta(seconds=40)).isoformat(),
         "closed": (T0 + timedelta(hours=1)).isoformat(), "entry": "100.5",
         "qty": "2", "risk_per_unit": "10", "net_pnl": "-24", "exit_reason": "stop"},
        {"trade_id": "b", "symbol": "ETHUSDT", "strategy": "s1",
         "created": (T0 + timedelta(hours=2)).isoformat(), "closed": None, "entry": None,
         "qty": "0", "risk_per_unit": "1", "net_pnl": "0", "exit_reason": ""},
    ]  # fmt: skip
    path = _payload(tmp_path, demo)
    parsed = demo_trades(json.loads(path.read_text()))
    assert parsed[0].r == pytest.approx(-1.2)  # -24 / (10 x 2)
    ms = match_trades(parsed, {"s1": [hit, other]}, {"s1": (0.6, 1.0)})
    assert ms[0].cand is hit and ms[0].same_strategy and ms[0].accepted
    assert ms[1].cand is None

    out = tmp_path / "report"
    out.mkdir()
    (out / "README.md").write_text("# Backtest\n\nbody\n")
    account = SimpleNamespace(
        taken=[SimpleNamespace(candidate=hit), SimpleNamespace(candidate=other)]
    )
    summary = write_reconcile(out, path, {"s1": [hit, other]}, account, cal, {"BTCUSDT": BTC})  # type: ignore[arg-type]
    assert summary["found"] == 1 and summary["backtest_only"] == 1
    assert summary["mean_r_gap"] == pytest.approx(-1.0 - -1.2)
    assert summary["mean_entry_bps"] == pytest.approx(50.0)
    readme = (out / "README.md").read_text()
    assert readme.startswith("# Backtest\n\n## Demo vs backtest") and "body" in readme
    assert (out / "reconcile.md").exists()

    extract(json.loads(path.read_text()), tmp_path / "o.yaml", tmp_path / "i.json")
    assert "fixed_notional" in (tmp_path / "o.yaml").read_text()
    assert json.loads((tmp_path / "i.json").read_text()) == {"BTCUSDT": {"tick_size": "0.1"}}


def test_demo_trade_without_result_has_no_r() -> None:
    t = DemoTrade.parse({"symbol": "X", "created": T0.isoformat(), "qty": "0",
                         "risk_per_unit": "1", "net_pnl": "0"})  # fmt: skip
    assert t.r is None and t.strategy == "standard"


def test_day_types_in_config_match_the_classifier() -> None:
    assert set(DAY_TYPES) == {d.value for d in DayType}
