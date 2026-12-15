from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from orderflow.backtest.no_cheat import (
    AntiCheatFillModel,
    CausalCandidate,
    monte_carlo_dd_95,
    purged_walk_forward_oos,
    run_multi_strategy_no_cheat,
    step_candidate,
    validate_candles_no_interpolation,
)
from orderflow.core.config import load_settings
from orderflow.core.models import AssetClass, Instrument, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.runtime.arena import StrategyArena, discover_strategies
from orderflow.storage.candle_cache import (
    ONE_MIN_MS,
    CandleCache,
    compute_missing_ranges,
    sync_bybit_klines,
)

UTC = timezone.utc


def _base_settings():
    return load_settings("config/settings.yaml", None)


@pytest.mark.asyncio
async def test_candle_cache_incremental_sync(tmp_path: Path) -> None:
    db = tmp_path / "candles.sqlite"
    t0 = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=10)
    t2 = t0 + timedelta(minutes=15)

    calls: list[tuple[datetime, datetime]] = []

    async def fake_fetch(client: Any, sym: str, interval: str, s: datetime, e: datetime) -> list[list[Any]]:
        calls.append((s, e))
        rows = []
        cur = int(s.timestamp() * 1000)
        end_ms = int(e.timestamp() * 1000)
        while cur < end_ms:
            rows.append([str(cur), "100", "101", "99", "100.5", "50", "5000"])
            cur += ONE_MIN_MS
        return rows

    r1 = await sync_bybit_klines(db, None, "BTCUSDT", t0, t1, fetcher=fake_fetch)
    assert len(r1) == 10
    assert len(calls) == 1

    r2 = await sync_bybit_klines(db, None, "BTCUSDT", t0, t1, fetcher=fake_fetch)
    assert len(r2) == 10
    assert len(calls) == 1

    r3 = await sync_bybit_klines(db, None, "BTCUSDT", t0, t2, fetcher=fake_fetch)
    assert len(r3) == 15
    assert len(calls) == 2

    with CandleCache(db) as cache:
        summ = cache.summary()
        assert len(summ) == 1
        assert summ[0]["candles"] == 15


def test_missing_ranges_head_and_tail() -> None:
    t0 = 1_700_000_000_000
    missing = compute_missing_ranges(t0, t0 + 20 * ONE_MIN_MS, t0 + 5 * ONE_MIN_MS, t0 + 10 * ONE_MIN_MS)
    assert len(missing) == 2
    assert missing[0] == (t0, t0 + 5 * ONE_MIN_MS)
    assert missing[1] == (t0 + 11 * ONE_MIN_MS, t0 + 20 * ONE_MIN_MS)


@pytest.mark.asyncio
async def test_multi_strategy_arena_isolation_and_stats(tmp_path: Path) -> None:
    s = _base_settings()
    cal = SessionCalendar.from_settings(s.session)
    inst = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.1"), Decimal("0.001"), Decimal("5"))
    t_now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)

    arena = StrategyArena(
        s,
        tmp_path,
        Path("config"),
        {"BTCUSDT": inst},
        cal,
        clock=lambda: t_now,
        strategies=["standard", "conservative", "mle2_maker"],
    )
    await arena.start()
    try:
        assert set(arena.runners) == {"standard", "conservative", "mle2_maker"}
        assert arena.set_enabled("conservative", False) is True
        lb = arena.leaderboard()
        by_name = {r["strategy"]: r for r in lb["strategies"]}
        assert by_name["conservative"]["enabled"] is False
        assert by_name["standard"]["enabled"] is True
        assert by_name["mle2_maker"]["enabled"] is True
        assert len(discover_strategies(Path("config"))) >= 2
    finally:
        arena.close()


def test_no_cheat_post_only_and_pessimistic_stop() -> None:
    fm = AntiCheatFillModel(slip=1.0, through=0.5, taker=0.0005, maker=0.0002, be_after=1, be_offset=2.0)
    t0 = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)

    c_exp = CausalCandidate(
        "c1", "BTCUSDT", t0, 0.7, 2.0, entry_ref=100.0, risk_per_unit=5.0,
        stop=95.0, targets=[(110.0, 1.0)], post_only=True, entry_timeout_s=30.0,
    )
    step_candidate(c_exp, 101.0, t0 + timedelta(seconds=10), fm)
    assert c_exp.entry is None
    step_candidate(c_exp, 101.0, t0 + timedelta(seconds=35), fm)
    assert c_exp.closed and c_exp.exit_reason == "maker_expired"

    c_fill = CausalCandidate(
        "c2", "BTCUSDT", t0, 0.7, 2.0, entry_ref=100.0, risk_per_unit=5.0,
        stop=95.0, targets=[(110.0, 1.0)], post_only=True, entry_timeout_s=30.0,
    )
    step_candidate(c_fill, 99.0, t0 + timedelta(seconds=5), fm)
    assert c_fill.entry == 100.0
    step_candidate(c_fill, 94.0, t0 + timedelta(seconds=60), fm)
    assert c_fill.closed and c_fill.exit_reason == "stop" and c_fill.r < 0


def test_no_interpolation_gap_detection() -> None:
    t0 = 1_700_000_000_000
    rows = [
        [t0, "100", "105", "95", "102", "10"],
        [t0 + ONE_MIN_MS, "100", "90", "95", "100", "10"],
        [t0 + 5 * ONE_MIN_MS, "102", "108", "101", "107", "15"],
    ]
    clean, gaps, dropped = validate_candles_no_interpolation(rows)
    assert len(clean) == 2
    assert dropped == 1
    assert (t0 + 5 * ONE_MIN_MS) in gaps


def test_purged_walk_forward_and_demo_no_cheat() -> None:
    s = _base_settings()
    cal = SessionCalendar.from_settings(s.session)
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    cands = []
    for i in range(12):
        sig_ts = t0 + timedelta(days=i)
        c = CausalCandidate(
            f"t-{i}", "BTCUSDT", sig_ts, 0.7, 2.0, 100.0, 2.0, 98.0, [(104.0, 1.0)],
            entry=100.0, entry_ts=sig_ts + timedelta(minutes=1),
            exit_ts=sig_ts + timedelta(hours=3), exit_reason="all targets",
            pnl_per_unit=3.0 if i % 3 != 0 else -2.0,
        )
        cands.append(c)
    wf = purged_walk_forward_oos(cands, s, cal, t0, t0 + timedelta(days=12))
    assert wf["embargo_minutes"] >= 0
    assert wf["oos"]["trades"] > 0
    assert monte_carlo_dd_95([1.5, -1.0, 2.0, -1.0], 0.5, samples=200) >= 0.0

    report = run_multi_strategy_no_cheat(
        s, Path("config"), None, ["BTCUSDT"], days=16, strategies=["standard", "mle2_maker"], demo=True
    )
    assert report["causality_audit"]["passed"] is True
    assert len(report["strategies"]) == 2


@pytest.mark.asyncio
async def test_api_arena_and_cache_routes(tmp_path: Path) -> None:
    import json
    from types import SimpleNamespace
    from orderflow.runtime.api import Api

    s = _base_settings()
    cal = SessionCalendar.from_settings(s.session)
    inst = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.1"), Decimal("0.001"), Decimal("5"))
    t_now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    arena = StrategyArena(s, tmp_path, Path("config"), {"BTCUSDT": inst}, cal, clock=lambda: t_now, strategies=["standard", "mle2_maker"])
    await arena.start()
    try:
        rt = SimpleNamespace(s=s, arena=arena, candle_cache_path=tmp_path / "candles.sqlite", engine=None, phase="running")
        api = Api(rt, "secret-tok")

        code, ctype, _ = api._static("/arena")
        assert code == 200 and "html" in ctype

        code, _, body = await api._route("GET", "/api/arena", {}, {})
        assert code == 200
        data = json.loads(body)
        assert data["enabled"] is True and len(data["strategies"]) == 2

        code, _, body = await api._route("POST", "/api/arena/toggle", {}, {"strategy": "mle2_maker", "enabled": False})
        assert code == 200 and json.loads(body)["enabled"] is False

        code, _, body = await api._route("GET", "/api/cache/status", {}, {})
        assert code == 200 and json.loads(body)["series"] == []
    finally:
        arena.close()
