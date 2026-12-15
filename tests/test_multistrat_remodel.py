from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from orderflow.core.config import load_settings
from orderflow.core.models import AssetClass, Instrument, Side, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.engine import ExecutionEngine
from orderflow.execution.models import ManagedTrade, PlannedTarget
from orderflow.execution.paper import PaperBroker
from orderflow.execution.store import StateStore
from orderflow.runtime.api import Api
from orderflow.runtime.arena import StrategyArena

UTC = timezone.utc


def _settings():
    return load_settings("config/settings.yaml", None)


def test_managed_trade_strategy_persistence() -> None:
    now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    t = ManagedTrade(
        trade_id="abc12345",
        symbol="BTCUSDT",
        side=Side.BUY,
        created_ts=now,
        planned_qty=Decimal("0.01"),
        entry_ref=Decimal("90000"),
        stop_price=Decimal("89000"),
        targets=[PlannedTarget(Decimal("92000"), 1.0, "POC")],
        risk_per_unit=Decimal("1000"),
        score=0.72,
        strategy="mle2_maker",
    )
    raw = t.to_dict()
    assert raw["strategy"] == "mle2_maker"
    restored = ManagedTrade.from_dict(raw)
    assert restored.strategy == "mle2_maker"
    # Backwards compatibility: legacy rows without strategy default to "standard"
    del raw["strategy"]
    assert ManagedTrade.from_dict(raw).strategy == "standard"


@pytest.mark.asyncio
async def test_multi_strategy_live_symbol_lock_and_api_controls(tmp_path: Path) -> None:
    s = _settings()
    cal = SessionCalendar.from_settings(s.session)
    inst = Instrument(
        "BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP,
        Decimal("0.1"), Decimal("0.001"), Decimal("5"),
    )
    now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    store = StateStore(tmp_path / "main.sqlite")
    paper = PaperBroker({"BTCUSDT": inst}, s.execution.paper, Decimal("10000"))
    eng = ExecutionEngine(s, paper, store, {"BTCUSDT": inst}, cal, clock=lambda: now)
    await eng.start()

    arena = StrategyArena(
        s, tmp_path / "arena_root", Path("config"), {"BTCUSDT": inst}, cal,
        clock=lambda: now, strategies=["standard", "mle2_maker", "conservative"],
    )
    await arena.start()
    try:
        sig = SimpleNamespace(
            accepted=True,
            symbol="BTCUSDT",
            score=0.75,
            entry=Decimal("90000"),
            stop=Decimal("89000"),
            risk=Decimal("1000"),
            targets=[PlannedTarget(Decimal("92200"), 1.0, "POC")],
        )
        # First strategy opens live position on BTCUSDT tagged as mle2_maker
        t1, r1 = await eng.submit(sig, strategy="mle2_maker", strategy_settings=arena.runners["mle2_maker"].settings)
        assert t1 is not None and r1 == []
        assert t1.strategy == "mle2_maker"

        # Second strategy attempting BTCUSDT is blocked by symbol lock (no collision!)
        t2, r2 = await eng.submit(sig, strategy="standard", strategy_settings=arena.runners["standard"].settings)
        assert t2 is None
        assert any("already in a trade" in x for x in r2)

        # Verify remodeled API routes work cleanly
        rt = SimpleNamespace(
            s=s, arena=arena, engine=eng, candle_cache_path=tmp_path / "candles.sqlite",
            phase="running", venue=Venue.BYBIT_LINEAR, pinned=["BTCUSDT"],
        )
        api = Api(rt, "tok")
        code, _, body = await api._route("POST", "/api/arena/mode", {}, {"multi_strategy_live": False, "fast_start_from_cache": True})
        assert code == 200
        res = json.loads(body)
        assert res["multi_strategy_live"] is False and res["fast_start_from_cache"] is True

        code, _, body = await api._route("POST", "/api/arena/all", {}, {"enabled": False, "keep_primary": True})
        assert code == 200
        assert json.loads(body)["active"] == ["standard"]

        code, _, body = await api._route("POST", "/api/arena/all", {}, {"enabled": True})
        assert code == 200
        assert len(json.loads(body)["active"]) == 3
    finally:
        arena.close()
        store.close()
