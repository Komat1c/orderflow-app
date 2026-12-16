from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from orderflow.backtest.no_cheat import (
    replay_symbol_multi_strategy,
    run_multi_strategy_no_cheat,
)
from orderflow.core.config import load_settings
from orderflow.core.models import AssetClass, Instrument, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.runtime.api import Api
from orderflow.runtime.arena import StrategyArena
from orderflow.storage.instrument_cache import InstrumentCache

UTC = timezone.utc


def _settings():
    return load_settings("config/settings.yaml", None)


def test_instrument_cache_roundtrip_and_top_turnover(tmp_path: Path) -> None:
    db = tmp_path / "candles.sqlite"
    btc = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.1"), Decimal("0.001"), Decimal("5"))
    pepe = Instrument("1000PEPEUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.000001"), Decimal("100"), Decimal("5"))
    sol = Instrument("SOLUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.01"), Decimal("0.1"), Decimal("5"))

    with InstrumentCache(db) as ic:
        ic.upsert_many(Venue.BYBIT_LINEAR.value, [(btc, 900_000_000.0), (pepe, 120_000_000.0), (sol, 450_000_000.0)])
        loaded = ic.get_map(Venue.BYBIT_LINEAR)
        assert loaded["1000PEPEUSDT"].tick_size == Decimal("0.000001")
        assert loaded["1000PEPEUSDT"].lot_size == Decimal("100")
        top2 = ic.top_by_turnover(Venue.BYBIT_LINEAR, 2)
        assert top2 == ["BTCUSDT", "SOLUSDT"]


def test_single_pass_multi_strategy_replay_and_market_breakdown() -> None:
    s = _settings()
    cal = SessionCalendar.from_settings(s.session)
    inst = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.1"), Decimal("0.001"), Decimal("5"))

    from orderflow.backtest.__main__ import demo_trades

    end = datetime.now(UTC)
    first_day = (end - timedelta(days=4)).date()
    eval_from = cal.session(first_day).start
    trades = list(demo_trades(inst, cal, first_day, end.date()))

    res = replay_symbol_multi_strategy(
        {"standard": s, "mle2_maker": s},
        inst,
        trades,
        eval_from,
        cost_multipliers=(1.0, 2.0),
    )
    assert set(res.keys()) == {"standard", "mle2_maker"}
    assert set(res["standard"].keys()) == {1.0, 2.0}

    # Multi-market demo run produces per-market breakdown + equity curve
    report = run_multi_strategy_no_cheat(
        s,
        Path("config"),
        None,
        ["BTCUSDT", "ETHUSDT"],
        days=16,
        strategies=["standard", "mle2_maker"],
        demo=True,
    )
    assert report["markets_requested"] == 2
    assert report["markets_with_data"] == 2
    assert report["causality_audit"]["passed"] is True
    assert "markets" in report
    assert "equity_curve" in report["strategies"][0]
    assert "by_market" in report["strategies"][0]


@pytest.mark.asyncio
async def test_background_backtest_job_api_routes(tmp_path: Path) -> None:
    s = _settings()
    cal = SessionCalendar.from_settings(s.session)
    inst = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.1"), Decimal("0.001"), Decimal("5"))
    now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)

    arena = StrategyArena(
        s, tmp_path / "arena", Path("config"), {"BTCUSDT": inst}, cal,
        clock=lambda: now, strategies=["standard", "mle2_maker"],
    )
    await arena.start()
    try:
        rt = SimpleNamespace(
            s=s,
            config_dir=Path("config"),
            arena=arena,
            candle_cache_path=tmp_path / "candles.sqlite",
            engine=None,
            phase="running",
            venue=Venue.BYBIT_LINEAR,
            pinned=["BTCUSDT"],
        )
        api = Api(rt, "tok")

        code, _, body = await api._route(
            "POST",
            "/api/backtest/start",
            {},
            {"universe": "custom", "symbols": ["BTCUSDT"], "days": 16, "strategies": ["standard"], "demo": True},
        )
        assert code == 200
        job_id = json.loads(body)["job_id"]

        # Poll until job finishes
        for _ in range(600):
            c2, _, b2 = await api._route("GET", f"/api/jobs/{job_id}", {}, {})
            assert c2 == 200
            st = json.loads(b2)
            if st["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.1)

        assert st["status"] == "completed"
        assert st["result"]["causality_audit"]["passed"] is True

        # Last report endpoint returns the persisted report
        c3, _, b3 = await api._route("GET", "/api/backtest/last", {}, {})
        assert c3 == 200
        assert json.loads(b3)["ok"] is True
    finally:
        arena.close()
