"""The Strategies tab keeps its data across app restarts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from orderflow.core.config import load_settings
from orderflow.core.models import AssetClass, Instrument, Side, Trade, Venue
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.models import OrderKind, OrderRequest, OrderRole, TradeState
from orderflow.execution.paper import PaperBroker
from orderflow.runtime.arena import StrategyArena, short_reason

INST = Instrument("BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, Decimal("0.1"),
                  Decimal("0.001"), Decimal(5))  # fmt: skip
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def _tick(px: str, ts: datetime) -> Trade:
    return Trade(INST.key, ts, Decimal(px), Decimal(1), Side.SELL, "x")


async def test_paper_snapshot_round_trip() -> None:
    s = load_settings("config/settings.yaml")
    p = PaperBroker({"BTCUSDT": INST}, s.execution.paper, Decimal(10000))
    await p.on_trade(_tick("90000", NOW))
    await p.place(OrderRequest("e1", "t1", "BTCUSDT", Side.BUY, OrderKind.MARKET,
                               OrderRole.ENTRY, Decimal("0.01")))  # fmt: skip
    await p.on_trade(_tick("90000", NOW))
    await p.place(OrderRequest("s1", "t1", "BTCUSDT", Side.SELL, OrderKind.STOP_MARKET,
                               OrderRole.STOP, Decimal("0.01"), trigger=Decimal(89000),
                               reduce_only=True))  # fmt: skip
    assert p.changes >= 3
    q = PaperBroker({"BTCUSDT": INST}, s.execution.paper, Decimal(10000))
    q.restore(p.snapshot())
    assert await q.positions() == await p.positions()
    assert await q.open_orders() == await p.open_orders()
    assert await q.equity() == await p.equity()
    await q.on_trade(_tick("88900", NOW + timedelta(seconds=5)))  # the restored stop works
    assert not (await q.positions())


def _arena(tmp: Path, clock: Any) -> StrategyArena:
    s = load_settings("config/settings.yaml", None, apply_strategy=False)
    cal = SessionCalendar.from_settings(s.session)
    return StrategyArena(s, tmp, Path("config"), {"BTCUSDT": INST}, cal, clock=clock,
                         strategies=["standard"])  # fmt: skip


def _signal() -> Any:
    from orderflow.modules.scoring import Decision, Target

    return SimpleNamespace(
        accepted=True, decision=Decision.ACCEPT, symbol="BTCUSDT", score=0.8,
        entry=Decimal(90000), stop=Decimal(89000), risk=Decimal(1000),
        targets=(Target(Decimal(93000), "POC", 1.0),), rr=3.0, components={},
    )  # fmt: skip


async def test_open_strategy_trade_survives_a_restart(tmp_path: Path, monkeypatch: Any) -> None:
    import orderflow.runtime.arena as arena_mod

    now = [NOW]
    a = _arena(tmp_path, lambda: now[0])
    await a.start()
    monkeypatch.setattr(arena_mod, "score_setup", lambda result, s: _signal())
    a.runners["standard"].settings = a.runners["standard"].settings.model_copy(
        update={"runtime": a.runners["standard"].settings.runtime.model_copy(
            update={"min_live_minutes": 0})}
    )  # fmt: skip
    await a.on_trade(_tick("90000", NOW))
    await a.on_scan("BTCUSDT", SimpleNamespace(), NOW - timedelta(hours=1))  # type: ignore[arg-type]
    for i in range(3):
        now[0] = NOW + timedelta(seconds=10 * (i + 1))
        await a.on_trade(_tick("90010", now[0]))
        await a.on_tick()
    r = a.runners["standard"]
    [trade] = r.engine.trades.values()
    assert trade.state is TradeState.OPEN and r.signals_accepted == 1
    await a.on_scan("BTCUSDT", SimpleNamespace(), NOW - timedelta(hours=1))  # type: ignore[arg-type]
    assert r.skips == {"already in a trade on this coin": 1}
    a.close()

    b = _arena(tmp_path, lambda: now[0])  # the app restarts
    await b.start()
    rb = b.runners["standard"]
    [again] = rb.engine.trades.values()
    assert again.trade_id == trade.trade_id and again.state is TradeState.OPEN
    assert (await rb.paper.positions())["BTCUSDT"].qty == trade.open_qty
    assert rb.signals_accepted == 2 and rb.skips == {"already in a trade on this coin": 1}
    row = next(x for x in b.leaderboard()["strategies"] if x["strategy"] == "standard")
    assert row["open_trades"] == 1 and row["lost_to_restarts"] == 0
    assert row["not_traded"] == {"already in a trade on this coin": 1}
    # the stop still works after the restart, and the result is recorded
    now[0] += timedelta(minutes=1)
    await b.on_trade(_tick("88900", now[0]))
    await b.on_tick()
    await b.on_trade(_tick("88900", now[0] + timedelta(seconds=1)))
    await b.on_tick()
    closed = [t for t in rb.store.trades_since(NOW) if t.state is TradeState.CLOSED]
    assert closed and closed[0].net_pnl < 0 and "offline" not in (closed[0].exit_reason or "")
    b.close()


async def test_one_failing_strategy_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import orderflow.runtime.arena as arena_mod

    s = load_settings("config/settings.yaml", None, apply_strategy=False)
    cal = SessionCalendar.from_settings(s.session)
    a = StrategyArena(s, tmp_path, Path("config"), {"BTCUSDT": INST}, cal, clock=lambda: NOW,
                      strategies=["standard", "deep_sweep"])  # fmt: skip
    await a.start()
    calls: list[str] = []

    def fake(result: Any, st: Any) -> Any:
        calls.append(st.runtime.strategy)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return SimpleNamespace(accepted=False)

    monkeypatch.setattr(arena_mod, "score_setup", fake)
    sigs = await a.on_scan("BTCUSDT", SimpleNamespace(), NOW)  # type: ignore[arg-type]
    assert len(calls) == 2 and len(sigs) == 1
    assert sum(r.errors for r in a.runners.values()) == 1
    a.close()


def test_lost_trades_are_left_out_and_reasons_are_short() -> None:
    assert short_reason("max open trades (3) reached") == "max open trades reached"
    assert short_reason("one order of BTCUSDT costs at least 95.2 (lot 0.001), above the "
                        "10.00 maximum") == "order too big for the max order value"  # fmt: skip
    assert short_reason("weird 12 thing: x") == "weird thing"


@pytest.mark.parametrize("reason", ["position closed while offline (P&L from exchange)",
                                    "entry not found at reconciliation"])  # fmt: skip
async def test_leaderboard_counts_lost_trades(tmp_path: Path, reason: str) -> None:
    from orderflow.execution.models import ManagedTrade, PlannedTarget

    a = _arena(tmp_path, lambda: NOW)
    await a.start()
    r = a.runners["standard"]
    t = ManagedTrade("lost1", "BTCUSDT", Side.BUY, NOW - timedelta(days=1), Decimal("0.01"),
                     Decimal(90000), Decimal(89000), [PlannedTarget(Decimal(92000), 1.0, "x")],
                     Decimal(1000), 0.7, strategy="standard")  # fmt: skip
    t.state, t.exit_reason, t.closed_ts = TradeState.CLOSED, reason, NOW
    r.store.save_trade(t)
    row = next(x for x in a.leaderboard()["strategies"] if x["strategy"] == "standard")
    assert row["lost_to_restarts"] == 1 and row["trades"] == 0
    a.close()
