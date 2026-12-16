"""Module 9 engine + paper broker + store + risk, driven by a controllable clock."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from orderflow.core.config import (
    DailyLossAction,
    NewsSettings,
    OrphanAction,
    Settings,
    load_settings,
)
from orderflow.core.models import Instrument, Side, Trade
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.engine import ExecutionEngine
from orderflow.execution.models import (
    ManagedTrade,
    OrderKind,
    OrderRequest,
    OrderRole,
    OrderStatus,
    OrderUpdate,
    TradeState,
)
from orderflow.execution.paper import PaperBroker
from orderflow.execution.risk import NewsEvent, load_news_calendar, size_position
from orderflow.execution.store import StateStore
from orderflow.modules.scoring import Decision, Target, TradeSignal

from .conftest import CONFIG_PATH, KEY, utc

D = Decimal
BASE = load_settings(CONFIG_PATH)
T0 = utc(2026, 12, 15, 10)


def settings(**execution: Any) -> Settings:
    paper = execution.pop("paper", {})
    risk = execution.pop("risk", {})
    ex = BASE.execution.model_copy(
        update={**execution, "paper": BASE.execution.paper.model_copy(update=paper)}
    )
    return BASE.model_copy(update={"execution": ex, "risk": BASE.risk.model_copy(update=risk)})


def signal(
    entry: str = "100000", stop: str = "99500", risk: str = "600", symbol: str = "BTCUSDT"
) -> TradeSignal:
    targets = (
        Target(D("100500"), "T1", 0.5),
        Target(D("101000"), "T2", 0.3),
        Target(D("101500"), "T3", 0.2),
    )
    return TradeSignal(
        f"binance_usdm:{symbol}",
        symbol,
        T0,
        "long",
        Decision.ACCEPT,
        0.8,
        1.0,
        {},
        7,
        D(entry),
        D(stop),
        "test",
        targets,
        D(risk),
        D(1500),
        2.5,
        (),
        (),
    )


class Harness:
    def __init__(
        self,
        btc: Instrument,
        s: Settings | None = None,
        balance: str = "25000",
        store: StateStore | None = None,
        broker: PaperBroker | None = None,
    ) -> None:
        self.s = s or settings()
        self.t = T0
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.btc = btc
        self.broker = broker or PaperBroker({"BTCUSDT": btc}, self.s.execution.paper, D(balance))
        self.store = store or StateStore(":memory:")
        cal = SessionCalendar.from_settings(self.s.session)
        self.engine = self.make_engine(cal)

    def make_engine(
        self, cal: SessionCalendar, news: list[NewsEvent] | None = None
    ) -> ExecutionEngine:
        return ExecutionEngine(
            self.s,
            self.broker,
            self.store,
            {"BTCUSDT": self.btc},
            cal,
            news,
            clock=lambda: self.t,
            on_event=lambda k, d: self.events.append((k, d)),
        )

    async def tick(self, price: str, seconds: int = 1) -> None:
        self.t += timedelta(seconds=seconds)
        await self.broker.on_trade(Trade(KEY, self.t, D(price), D("1"), Side.BUY, "x"))
        await self.engine.on_tick()

    def trade(self) -> ManagedTrade:
        [t] = self.engine.trades.values()
        return t

    def kinds(self) -> list[str]:
        return [k for k, _ in self.events]


def stop_qty(t: ManagedTrade) -> Decimal:
    return sum((o.remaining for o in t.open_orders(OrderRole.STOP)), D(0))


# --------------------------------------------------------------------------- sizing


def test_sizing(btc: Instrument) -> None:
    s = BASE
    r = size_position(D(25000), D(100000), D(600), btc, s.risk, s.execution)
    assert r.qty == D("0.208") and r.reason is None  # 125 / 600 = 0.2083 -> lots of 0.001
    assert r.risk_amount == D("124.800")
    capped = size_position(D(25000), D(100000), D(10), btc, s.risk, s.execution)
    assert capped.qty == D("0.750") and "leverage" in str(capped.reason)  # 3 x 25k / 100k
    tiny = size_position(D(5), D(100000), D(600), btc, s.risk, s.execution)
    assert tiny.risk_amount == 0 and "account too small" in str(tiny.reason)
    # $5 risk / $4000 per unit = 0.00125 -> 0.001 BTC = $50 notional at 50k, below the $100 minimum
    small = size_position(D(1000), D(50000), D(4000), btc, s.risk, s.execution)
    assert small.qty == D("0.001") and "below exchange minimum" in str(small.reason)


# --------------------------------------------------------------------------- lifecycle


async def test_bracket_target_breakeven_then_stop(btc: Instrument) -> None:
    h = Harness(btc)
    trade, why = await h.engine.submit(signal())
    assert trade is not None and not why and trade.state is TradeState.PENDING_ENTRY
    await h.tick("100000")
    t = h.trade()
    assert t.state is TradeState.OPEN and t.avg_entry == D("100000.5")  # +5 ticks slippage
    assert stop_qty(t) == D("0.208")
    assert sorted(o.request.qty for o in t.open_orders(OrderRole.TARGET)) == [
        D("0.042"),
        D("0.062"),
        D("0.104"),
    ]
    await h.tick("100500")  # touching T1 is not enough
    assert not t.targets[0].filled
    await h.tick("100500.2")  # trades through T1
    assert t.targets[0].filled and t.breakeven and t.stop_price == D("100002.5")
    assert stop_qty(t) == t.open_qty == D("0.104")
    await h.tick("100002")  # breakeven stop
    assert t.state is TradeState.CLOSED and t.exit_reason == "breakeven stop"
    assert not await h.broker.positions() and not await h.broker.open_orders()
    assert t.realized_pnl > 0 and "trade_closed" in h.kinds()


async def test_stop_out_and_pnl(btc: Instrument) -> None:
    h = Harness(btc)
    await h.engine.submit(signal())
    await h.tick("100000")
    t = h.trade()
    await h.tick("99499")
    assert t.state is TradeState.CLOSED and t.exit_reason == "stop"
    expected = D("0.208") * (D("99498.5") - D("100000.5"))
    assert t.realized_pnl == expected
    assert await h.broker.equity() == D(25000) + expected - t.fees
    loss = -(t.net_pnl)
    assert D(100) < loss < D(130)  # ~ the 0.5% risk budget (slippage/fees included in sizing)


async def test_cooldown_after_stop_out_survives_restart(btc: Instrument) -> None:
    h = Harness(btc, settings(risk={"cooldown_after_stop_minutes": 120}))
    await h.engine.submit(signal())
    await h.tick("100000")
    await h.tick("99499")
    assert not h.engine.trades  # stopped out
    h.engine = restart(h)  # the stop-out time is persisted
    trade, reasons = await h.engine.submit(signal())
    assert trade is None and any(r.startswith("cooldown") for r in reasons)
    h.t += timedelta(minutes=121)
    trade, reasons = await h.engine.submit(signal())
    assert trade is not None and not reasons


async def test_all_targets(btc: Instrument) -> None:
    h = Harness(btc)
    await h.engine.submit(signal())
    await h.tick("100000")
    t = h.trade()
    for p in ("100600", "101100", "101600"):
        await h.tick(p)
    assert t.state is TradeState.CLOSED and t.exit_reason == "all targets"
    assert all(x.filled for x in t.targets) and t.open_qty == 0
    assert not await h.broker.open_orders()


async def test_partial_entry_fills_keep_stop_matched(btc: Instrument) -> None:
    h = Harness(btc, settings(paper={"partial_fill_ratio": 0.5}))
    await h.engine.submit(signal())
    await h.tick("100000")
    t = h.trade()
    assert t.open_qty == D("0.104") and stop_qty(t) == D("0.104")  # protected immediately
    assert not t.open_orders(OrderRole.TARGET)  # targets wait for the entry to finish
    for _ in range(20):  # each fill takes half of what is left (at least one lot)
        await h.tick("100000")
        assert stop_qty(t) == t.open_qty == t.filled_qty  # never under- or over-protected
        if t.filled_qty == D("0.208"):
            break
    assert t.filled_qty == D("0.208") and stop_qty(t) == D("0.208")
    assert len(t.open_orders(OrderRole.STOP)) == 1  # old stops cancelled after new ones
    assert t.open_orders(OrderRole.TARGET)


async def test_entry_rejected_fails_cleanly(btc: Instrument) -> None:
    h = Harness(btc)
    h.broker.reject_if = lambda r: "margin insufficient" if r.role is OrderRole.ENTRY else None
    trade, _ = await h.engine.submit(signal())
    assert trade is not None and trade.state is TradeState.FAILED
    assert "margin insufficient" in str(trade.exit_reason) and not h.engine.trades


async def test_entry_timeout(btc: Instrument) -> None:
    h = Harness(btc)
    trade, _ = await h.engine.submit(signal())
    h.t += timedelta(seconds=BASE.execution.entry_timeout_s + 1)
    await h.engine.on_tick()
    assert trade is not None and trade.state is TradeState.FAILED


async def test_stop_rejected_triggers_flatten(btc: Instrument) -> None:
    h = Harness(btc)
    h.broker.reject_if = lambda r: "would trigger" if r.role is OrderRole.STOP else None
    await h.engine.submit(signal())
    await h.tick("100000")
    assert "stop_failed" in h.kinds()
    await h.tick("99990")  # flatten market order fills
    [closed] = h.store.trades_since(T0)
    assert closed.state is TradeState.CLOSED and closed.exit_reason == "flattened"
    assert not await h.broker.positions()


async def test_flatten_rejected_engages_kill_switch(btc: Instrument) -> None:
    h = Harness(btc)
    h.broker.reject_if = lambda r: (
        "rejected" if r.role in (OrderRole.STOP, OrderRole.FLATTEN) else None
    )
    await h.engine.submit(signal())
    await h.tick("100000")
    assert h.engine.kill_switch and "critical" in h.kinds()


async def test_entry_filled_below_stop_is_flattened(btc: Instrument) -> None:
    h = Harness(btc)
    await h.engine.submit(signal())
    await h.tick("99400")  # gapped through the planned stop before the entry filled
    await h.tick("99400")
    [closed] = h.store.trades_since(T0)
    assert closed.exit_reason == "flattened"


# --------------------------------------------------------------------------- gates


async def test_gates(btc: Instrument) -> None:
    h = Harness(btc)
    await h.engine.submit(signal())
    _, why = await h.engine.submit(signal())
    assert any("already in a trade" in w for w in why)

    small = Harness(btc, balance="5")
    _, why = await small.engine.submit(signal())
    assert any("account too small" in w for w in why)

    one = Harness(btc, settings(risk={"max_trades_per_day": 1}))
    await one.engine.submit(signal())
    await one.tick("100000")
    await one.tick("99000")  # stopped out
    _, why = await one.engine.submit(signal())
    assert any("max trades per day" in w for w in why)

    news = Harness(btc)
    cal = SessionCalendar.from_settings(news.s.session)
    news.engine = news.make_engine(
        cal,
        [
            NewsEvent(
                T0 + timedelta(minutes=10), "CPI", timedelta(minutes=30), timedelta(minutes=30)
            )
        ],
    )
    _, why = await news.engine.submit(signal())
    assert any("news blackout: CPI" in w for w in why)

    rejected = replace_decision(signal())
    _, why = await h.engine.submit(rejected)
    assert why == ["signal was rejected by scoring"]


def replace_decision(sig: TradeSignal) -> TradeSignal:
    from dataclasses import replace

    return replace(sig, decision=Decision.REJECT)


async def test_daily_loss_blocks_and_optionally_flattens(btc: Instrument) -> None:
    h = Harness(btc, settings(daily_loss_action=DailyLossAction.FLATTEN))
    await h.engine.submit(signal())
    await h.tick("100000")
    h.broker.balance -= D(600)  # e.g. another strategy or a fee shock: -2.4% today
    await h.tick("100000")
    assert "daily_loss_limit" in h.kinds()
    await h.tick("100000")
    assert not h.engine.trades
    _, why = await h.engine.submit(signal())
    assert any("daily loss limit" in w for w in why)


async def test_kill_switch(btc: Instrument) -> None:
    h = Harness(btc)
    await h.engine.submit(signal())
    await h.tick("100000")
    await h.engine.engage_kill_switch("manual")
    await h.tick("100000")
    assert not h.engine.trades and not await h.broker.positions()
    _, why = await h.engine.submit(signal())
    assert "kill switch engaged" in why
    assert h.store.get("kill_switch")["engaged"] is True
    h.engine.release_kill_switch()
    trade, _ = await h.engine.submit(signal())
    assert trade is not None


# --------------------------------------------------------------------------- restart / reconcile


async def open_trade(h: Harness) -> ManagedTrade:
    await h.engine.submit(signal())
    await h.tick("100000")
    return h.trade()


def restart(h: Harness) -> ExecutionEngine:
    cal = SessionCalendar.from_settings(h.s.session)
    return h.make_engine(cal)


async def test_restart_restores_state_without_changes(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    e2 = restart(h)
    report = await e2.start()
    assert report["actions"] == []
    t2 = e2.trades[t.trade_id]
    assert t2.open_qty == t.open_qty and stop_qty(t2) == t.open_qty
    h.engine = e2
    await h.tick("99000")  # the restored engine still manages the stop
    assert not e2.trades


async def test_reconcile_replaces_missing_stop(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    [stop] = t.open_orders(OrderRole.STOP)
    h.broker.drop_order(stop.request.client_id)
    e2 = restart(h)
    report = await e2.start()
    assert any("re-placed" in a for a in report["actions"])
    assert stop_qty(e2.trades[t.trade_id]) == t.open_qty
    assert len([o for o in await h.broker.open_orders() if o.kind is OrderKind.STOP_MARKET]) == 1


async def test_reconcile_closed_offline_and_qty_mismatch(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    h.broker.force_position("BTCUSDT", D("0.150"), D("100000.5"))
    report = await restart(h).start()
    assert any("0.208 -> 0.150" in a for a in report["actions"])

    h2 = Harness(btc)
    await open_trade(h2)
    h2.broker.force_position("BTCUSDT", D(0), D(0))
    for o in await h2.broker.open_orders():
        h2.broker.drop_order(o.client_id)
    e = restart(h2)
    report = await e.start()
    assert any("closed while offline" in a for a in report["actions"]) and not e.trades
    _ = t


async def test_orphan_position_and_stray_orders(btc: Instrument) -> None:
    h = Harness(btc)
    h.broker.force_position("BTCUSDT", D("0.5"), D("99000"))
    await h.broker.place(
        OrderRequest(
            "of-dead-t1",
            "dead",
            "BTCUSDT",
            Side.SELL,
            OrderKind.LIMIT,
            OrderRole.TARGET,
            D("0.1"),
            D("120000"),
            reduce_only=True,
        )
    )
    report = await h.engine.start()
    assert any("unexplained position" in a for a in report["actions"])
    assert any("stray order of-dead-t1" in a for a in report["actions"])
    assert not await h.broker.open_orders()
    _, why = await h.engine.submit(signal())
    assert any("blocked" in w for w in why)
    h.engine.unblock("BTCUSDT")

    flat = Harness(btc, settings(orphan_position_action=OrphanAction.FLATTEN))
    flat.broker.force_position("BTCUSDT", D("0.5"), D("99000"))
    await flat.engine.start()
    await flat.tick("100000")
    assert not await flat.broker.positions()


async def test_unattributed_fill_treated_as_stop(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    await h.engine.on_update(
        OrderUpdate(
            "algo-123", "BTCUSDT", OrderStatus.FILLED, t.open_qty, D(99400), t.open_qty, D(99400)
        )
    )
    assert t.state is TradeState.CLOSED and t.exit_reason == "stop"


# --------------------------------------------------------------------------- persistence


async def test_trade_round_trip(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    again = ManagedTrade.from_dict(t.to_dict())
    assert again.to_dict() == t.to_dict()


def test_store_kv_and_file(tmp_path: Path) -> None:
    st = StateStore(tmp_path / "sub" / "state.sqlite")
    st.put("kill_switch", {"engaged": True})
    st.close()
    assert StateStore(tmp_path / "sub" / "state.sqlite").get("kill_switch") == {"engaged": True}


def test_news_calendar(tmp_path: Path) -> None:
    p = tmp_path / "news.yaml"
    p.write_text(
        'events:\n  - {time: "2027-01-13T13:30:00Z", title: CPI}\n'
        '  - {time: "2027-01-28T19:00:00Z", title: FOMC, before_minutes: 60}\n'
    )
    ev = load_news_calendar(
        NewsSettings(calendar_path=str(p), default_before_minutes=30, default_after_minutes=15)
    )
    assert [e.title for e in ev] == ["CPI", "FOMC"] and ev[1].before == timedelta(minutes=60)
    assert ev[0].blocks(datetime(2027, 1, 13, 13, 40, tzinfo=ev[0].time.tzinfo))
    assert not ev[0].blocks(datetime(2027, 1, 13, 13, 50, tzinfo=ev[0].time.tzinfo))
    shipped = load_news_calendar(BASE.news, CONFIG_PATH.parents[1])
    assert shipped
    p.write_text('events:\n  - {time: "2027-01-13T13:30:00", title: naive}\n')
    with pytest.raises(ValueError):
        load_news_calendar(
            NewsSettings(calendar_path=str(p), default_before_minutes=1, default_after_minutes=1)
        )


# --- fixed order-value sizing ($5-10 per trade, scaled by setup quality) ----------------------


def _cheap() -> Instrument:
    from orderflow.core.models import AssetClass, Venue

    return Instrument(
        "XUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, D("0.01"), D("0.01"), D(5)
    )


def test_fixed_notional_target_scales_with_score() -> None:
    from orderflow.core.config import SizingMode
    from orderflow.execution.risk import fixed_notional_target

    r = BASE.risk.model_copy(update={"sizing": SizingMode.FIXED_NOTIONAL})
    assert fixed_notional_target(r, 0.6, 0.6) == D(5)  # just qualifies
    assert fixed_notional_target(r, 1.0, 0.6) == D(10)  # perfect setup
    assert fixed_notional_target(r, 0.8, 0.6) == D("7.5")
    assert fixed_notional_target(r, None, 0.6) == D(5)
    assert fixed_notional_target(r, 0.3, 0.6) == D(5)  # never below the minimum


def test_fixed_notional_sizing() -> None:
    from orderflow.core.config import SizingMode

    r = BASE.risk.model_copy(update={"sizing": SizingMode.FIXED_NOTIONAL})
    ex = BASE.execution
    res = size_position(D(82), D(100), D(2), _cheap(), r, ex, score=0.8, min_score=0.6)
    assert res.qty == D("0.07") and res.notional == D("7.00")  # $7.50 target, rounded down
    assert res.risk_amount == D("0.14")  # a stop-out loses a small part of the order
    low = size_position(D(82), D(100), D(2), _cheap(), r, ex, score=0.6, min_score=0.6)
    assert low.notional == D("5.00")
    # One lot costs more than the maximum: refused, with the reason.
    big = size_position(D(82), D(100000), D(500), btc_like(), r, ex, score=1.0, min_score=0.6)
    assert big.risk_amount == 0 and "above the 10.00 maximum" in (big.reason or "")


def btc_like() -> Instrument:
    from orderflow.core.models import AssetClass, Venue

    return Instrument(
        "BTCUSDT", Venue.BYBIT_LINEAR, AssetClass.CRYPTO_PERP, D("0.1"), D("0.001"), D(5)
    )


def test_fixed_notional_range_must_be_ordered() -> None:
    from orderflow.core.config import RiskSettings, ValidationError

    raw = {**BASE.risk.model_dump(), "fixed_notional_min_usd": 10, "fixed_notional_max_usd": 5}
    with pytest.raises(ValidationError, match="must not exceed"):
        RiskSettings.model_validate(raw)


async def test_engine_uses_fixed_order_value(btc: Instrument) -> None:
    from orderflow.core.config import SizingMode

    s = settings(risk={"sizing": SizingMode.FIXED_NOTIONAL, "fixed_notional_max_usd": 1000})
    h = Harness(btc, s)
    trade, reasons = await h.engine.submit(signal())
    assert trade is not None and not reasons
    assert D(5) <= trade.planned_qty * D(100000) <= D(1000)


def test_one_lot_allowance_for_coins_above_the_maximum() -> None:
    from orderflow.core.config import SizingMode

    r = BASE.risk.model_copy(
        update={"sizing": SizingMode.FIXED_NOTIONAL, "fixed_notional_lot_cap_usd": 150}
    )
    ok = size_position(
        D(500), D(90000), D(500), btc_like(), r, BASE.execution, score=1.0, min_score=0.6
    )
    assert ok.qty == D("0.001") and ok.risk_amount > 0  # one lot of BTC (~$90) allowed
    r2 = r.model_copy(update={"fixed_notional_lot_cap_usd": 50})
    no = size_position(
        D(500), D(90000), D(500), btc_like(), r2, BASE.execution, score=1.0, min_score=0.6
    )
    assert no.risk_amount == 0  # above the allowance: skipped
