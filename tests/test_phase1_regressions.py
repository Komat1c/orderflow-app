"""Phase 1 regression tests: execution safety, broker races, reconciliation, and runtime."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from orderflow.adapters import bybit as bb
from orderflow.core.config import LIVE_ENV_FLAG, Feed, Mode, Settings, Venue, load_settings
from orderflow.core.models import BookLevel, BookUpdate, Instrument, Side, Trade
from orderflow.core.orderbook import BinanceBookSync, L2Book, SyncState
from orderflow.execution.bybit_broker import BybitBroker
from orderflow.execution.models import (
    OrderKind,
    OrderRequest,
    OrderRole,
    OrderStatus,
    OrderUpdate,
    TradeState,
)
from orderflow.execution.paper import PaperBroker
from orderflow.runtime.__main__ import load_offline_instruments
from orderflow.runtime.api import Api, status_view
from orderflow.runtime.feeds import BybitFeed
from orderflow.runtime.feeds import Feed as BaseFeed
from orderflow.runtime.service import Runtime

from .conftest import CONFIG_PATH, KEY, utc
from .test_bybit import FakeBybit, ok
from .test_execution import Harness, open_trade, restart, settings, signal, stop_qty
from .test_runtime import make_runtime, mark_live

D = Decimal
ROOT = CONFIG_PATH.parents[1]
T0 = utc(2026, 12, 15, 10)


# --------------------------------------------------------------------------- execution safety


async def test_breakeven_stop_rounded_to_tick_after_partial_fills(btc: Instrument) -> None:
    h = Harness(btc)
    trade, _ = await h.engine.submit(signal())
    assert trade is not None
    [entry] = trade.open_orders(OrderRole.ENTRY)
    cid = entry.request.client_id
    # Two fills whose weighted average (100000.166666...) is off the 0.1 tick grid
    await h.engine.on_update(
        OrderUpdate(
            cid,
            "BTCUSDT",
            OrderStatus.PARTIALLY_FILLED,
            cum_filled=D("0.069"),
            avg_price=None,
            last_fill_qty=D("0.069"),
            last_fill_price=D("100000.1"),
            ts=T0,
        )
    )
    await h.engine.on_update(
        OrderUpdate(
            cid,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=D("0.207"),
            avg_price=None,
            last_fill_qty=D("0.138"),
            last_fill_price=D("100000.2"),
            ts=T0,
        )
    )
    t = h.trade()
    assert t.avg_entry is not None
    t1 = min(t.open_orders(OrderRole.TARGET), key=lambda o: o.request.price or D(0))
    await h.engine.on_update(
        OrderUpdate(
            t1.request.client_id,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=t1.request.qty,
            avg_price=t1.request.price,
            last_fill_qty=t1.request.qty,
            last_fill_price=t1.request.price,
            ts=T0,
        )
    )
    assert t.breakeven
    # Must be strictly on tick grid (no off-tick rejection on exchange)
    btc.to_ticks(t.stop_price, strict=True)
    assert t.stop_price == D("100002.2")


async def test_rejected_breakeven_stop_keeps_existing_stop_active(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    [orig_stop] = t.open_orders(OrderRole.STOP)
    # Reject any replacement stop above original trigger (e.g. "would immediately trigger")
    h.broker.reject_if = lambda r: (
        "would immediately trigger"
        if r.role is OrderRole.STOP and r.trigger and r.trigger > D("99500")
        else None
    )
    await h.tick("100500.2")  # T1 fills, breakeven stop rejected
    assert "stop_failed" in h.kinds()
    # Critical: original stop MUST stay open on engine and broker so position is never naked
    assert orig_stop.open
    broker_stops = [o for o in await h.broker.open_orders() if o.kind is OrderKind.STOP_MARKET]
    assert [o.client_id for o in broker_stops] == [orig_stop.request.client_id]
    # And the surviving original stop still closes the remaining position if price drops
    await h.tick("99499")
    assert t.state is TradeState.CLOSED and not await h.broker.positions()


async def test_rejected_stop_resize_while_under_protected_flattens(btc: Instrument) -> None:
    h = Harness(btc, settings(paper={"partial_fill_ratio": 0.5}))
    await h.engine.submit(signal())
    await h.tick("100000")  # fill 1: 0.104 filled, stop placed for 0.104
    t = h.trade()
    assert t.open_qty == D("0.104") and stop_qty(t) == D("0.104")
    # Reject the larger replacement stop when fill 2 arrives
    h.broker.reject_if = lambda r: "margin error" if r.role is OrderRole.STOP else None
    await h.tick("100000")  # fill 2 grows position beyond old stop's 0.104 coverage
    assert "stop_failed" in h.kinds()
    assert t.open_orders(OrderRole.FLATTEN)
    for _ in range(20):  # partial_fill_ratio=0.5 splits the flatten across ticks
        if not h.engine.trades:
            break
        await h.tick("99990")
    assert not h.engine.trades and not await h.broker.positions()


async def test_pending_new_stop_network_error_keeps_old_stop(btc: Instrument) -> None:
    class FlakyStopBroker(PaperBroker):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.drop_next_stop = False

        async def place(self, req: OrderRequest) -> None:
            if req.role is OrderRole.STOP and self.drop_next_stop:
                self.drop_next_stop = False
                return  # simulates httpx.HTTPError: leaves order PENDING_NEW
            await super().place(req)

    s = settings()
    broker = FlakyStopBroker({"BTCUSDT": btc}, s.execution.paper, D(25000))
    h = Harness(btc, s=s, broker=broker)
    t = await open_trade(h)
    [orig_stop] = t.open_orders(OrderRole.STOP)
    broker.drop_next_stop = True
    await h.tick("100500.2")  # T1 fills; replacement stop hits network error
    assert orig_stop.open
    assert any(o.client_id == orig_stop.request.client_id for o in await broker.open_orders())


async def test_stale_rest_new_does_not_revert_filled_order(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    [entry] = [o for o in t.orders.values() if o.request.role is OrderRole.ENTRY]
    assert entry.status is OrderStatus.FILLED
    opened_before = h.kinds().count("trade_opened")
    targets_before = {o.request.client_id for o in t.open_orders(OrderRole.TARGET)}

    # Stale REST ack arrives AFTER WS FILLED
    await h.engine.on_update(OrderUpdate(entry.request.client_id, "BTCUSDT", OrderStatus.NEW))
    assert entry.status is OrderStatus.FILLED
    assert h.kinds().count("trade_opened") == opened_before
    assert {o.request.client_id for o in t.open_orders(OrderRole.TARGET)} == targets_before

    # Advancing past entry_timeout_s must NOT cancel or re-trigger entry terminal logic
    h.t += timedelta(seconds=h.s.execution.entry_timeout_s + 5)
    await h.engine.on_tick()
    assert h.kinds().count("trade_opened") == opened_before
    assert {o.request.client_id for o in t.open_orders(OrderRole.TARGET)} == targets_before


async def test_bybit_execution_before_order_sets_avg_entry_and_no_duplicate_targets(
    btc: Instrument,
) -> None:
    h = Harness(btc)
    trade, _ = await h.engine.submit(signal())
    assert trade is not None
    [entry] = trade.open_orders(OrderRole.ENTRY)
    cid = entry.request.client_id

    # Bybit execution topic arrives BEFORE order topic (avg_price=None)
    await h.engine.on_update(
        OrderUpdate(
            cid,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=D("0.208"),
            avg_price=None,
            last_fill_qty=D("0.208"),
            last_fill_price=D("100001.0"),
            fee=D("10.40"),
            ts=T0,
        )
    )
    assert trade.avg_entry == D("100001.0")
    assert h.kinds().count("trade_opened") == 1
    target_ids = {o.request.client_id for o in trade.open_orders(OrderRole.TARGET)}
    assert len(target_ids) == 3

    # Order topic FILLED arrives second (fee=0, avg_price set)
    await h.engine.on_update(
        OrderUpdate(
            cid,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=D("0.208"),
            avg_price=D("100001.0"),
            fee=D(0),
            ts=T0,
        )
    )
    assert h.kinds().count("trade_opened") == 1
    assert {o.request.client_id for o in trade.open_orders(OrderRole.TARGET)} == target_ids
    assert trade.fees == D("10.40")


async def test_bybit_order_before_execution_on_exit_records_late_fee_and_no_unattributed(
    btc: Instrument,
) -> None:
    # Reopens the symbol right after a stop-out, so the stop-out cooldown is switched off.
    h = Harness(btc, settings(risk={"cooldown_after_stop_minutes": 0}))
    t = await open_trade(h)
    [stop] = t.open_orders(OrderRole.STOP)
    fees_before = t.fees

    # Bybit `order` FILLED arrives first (fee=0) and closes the trade
    await h.engine.on_update(
        OrderUpdate(
            stop.request.client_id,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=t.open_qty,
            avg_price=D("99490"),
            fee=D(0),
            ts=T0,
        )
    )
    assert t.state is TradeState.CLOSED and not h.engine.trades

    # Open a brand-new trade on the same symbol before the late execution message arrives
    t2 = await open_trade(h)
    # Late Bybit `execution` for the FIRST trade's stop arrives with the fee
    await h.engine.on_update(
        OrderUpdate(
            stop.request.client_id,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=t.filled_qty,
            avg_price=None,
            last_fill_qty=t.filled_qty,
            last_fill_price=D("99490"),
            fee=D("5.25"),
            ts=T0,
        )
    )
    # Second trade must be completely untouched; first trade's persisted fees updated!
    assert t2.state is TradeState.OPEN and t2.open_qty == t2.filled_qty
    persisted = {x.trade_id: x for x in h.store.trades_since(T0 - timedelta(minutes=1))}
    assert persisted[t.trade_id].fees == fees_before + D("5.25")


async def test_bybit_exit_order_without_price_deferred_until_execution(btc: Instrument) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    [stop] = t.open_orders(OrderRole.STOP)
    qty = t.open_qty

    # `order` message arrives without avg_price or last_fill_price
    await h.engine.on_update(
        OrderUpdate(
            stop.request.client_id,
            "BTCUSDT",
            OrderStatus.PARTIALLY_FILLED,
            cum_filled=qty,
            avg_price=None,
            ts=T0,
        )
    )
    assert t.open_qty == qty and stop.open

    # Subsequent `execution` carries last_fill_price and closes cleanly
    await h.engine.on_update(
        OrderUpdate(
            stop.request.client_id,
            "BTCUSDT",
            OrderStatus.FILLED,
            cum_filled=qty,
            avg_price=None,
            last_fill_qty=qty,
            last_fill_price=D("99495"),
            fee=D("4.0"),
            ts=T0,
        )
    )
    assert t.state is TradeState.CLOSED and t.open_qty == D(0)


async def test_rejected_entry_does_not_burn_max_trades_per_day(btc: Instrument) -> None:
    h = Harness(btc, settings(risk={"max_trades_per_day": 1}))
    h.broker.reject_if = lambda r: "rejected" if r.role is OrderRole.ENTRY else None
    t1, _ = await h.engine.submit(signal())
    assert t1 is not None and t1.state is TradeState.FAILED
    assert h.engine.day is not None and h.engine.day.trades_opened == 0

    h.broker.reject_if = None
    t2, why = await h.engine.submit(signal())
    assert t2 is not None and not why


async def test_reconcile_offline_target_fill_marks_filled_and_moves_breakeven(
    btc: Instrument,
) -> None:
    h = Harness(btc)
    t = await open_trade(h)
    targets = sorted(t.open_orders(OrderRole.TARGET), key=lambda o: o.request.price or D(0))
    t1, t2 = targets[0], targets[1]
    # Simulate T1 filling offline (position reduced by T1 qty, T1 gone; also drop T2 so
    # reconcile has to re-place remaining targets)
    h.broker.drop_order(t1.request.client_id)
    h.broker.drop_order(t2.request.client_id)
    remaining = t.open_qty - t1.request.qty
    h.broker.force_position("BTCUSDT", remaining, t.avg_entry or D("100000.5"))

    e2 = restart(h)
    report = await e2.start()
    t_after = e2.trades[t.trade_id]
    assert any("assumed filled offline" in a for a in report["actions"])
    assert t_after.targets[0].filled is True
    assert t_after.breakeven is True
    assert t_after.stop_price == D("100002.5")
    # Re-placed target orders must NOT include already-filled T1 (100500)
    placed_prices = {o.request.price for o in t_after.open_orders(OrderRole.TARGET)}
    assert D("100500") not in placed_prices
    assert placed_prices == {D("101000"), D("101500")}


# --------------------------------------------------------------------------- brokers & orderbook


async def test_bybit_check_account_probes_symbol_when_no_open_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LIVE_ENV_FLAG, "yes")
    monkeypatch.setenv("BYBIT_API_KEY", "bykey")
    monkeypatch.setenv("BYBIT_API_SECRET", "bysecret")
    base = load_settings(CONFIG_PATH)
    s = base.model_copy(update={"app": base.app.model_copy(update={"mode": Mode.LIVE})})
    fake = FakeBybit()

    def pos_list(call: dict[str, Any]) -> dict[str, Any]:
        if "symbol" in call["params"]:
            sym = call["params"]["symbol"]
            return ok({"list": [{"symbol": sym, "positionIdx": 1, "size": "0"}]})
        return ok({"list": []})  # empty when no open positions

    fake.results[("GET", "/v5/position/list")] = pos_list
    client = httpx.AsyncClient(
        base_url="https://bybit.test", transport=httpx.MockTransport(fake.handler)
    )
    broker = BybitBroker(s, client)
    with pytest.raises(RuntimeError, match="hedge mode"):
        await broker.check_account()
    assert any("symbol" in c["params"] for c in fake.calls)


def test_binance_book_sync_accepts_contiguous_first_diff() -> None:
    sync = BinanceBookSync(L2Book(KEY), max_buffer=100)
    snap = BookUpdate(
        KEY, T0, (BookLevel(D("100"), D("1")),), (BookLevel(D("101"), D("1")),), True, 10
    )
    # Snapshot landed cleanly between updates: next diff has U=11, u=14, pu=10 (no gap!)
    contiguous = BookUpdate(
        KEY,
        T0,
        (BookLevel(D("100"), D("5")),),
        (),
        False,
        14,
        first_update_id=11,
        prev_final_update_id=10,
    )
    sync.on_diff(contiguous)
    assert sync.on_snapshot(snap) is SyncState.LIVE
    assert sync.book.size_at(D("100")) == D("5")


async def test_bybit_adapter_send_tolerates_closed_ws() -> None:
    s = load_settings(CONFIG_PATH)
    a = bb.BybitLinearAdapter(s.data.bybit_linear, s.data.reconnect, [])

    class BrokenWs:
        async def send(self, _raw: str) -> None:
            raise RuntimeError("socket closed")

    a._ws = BrokenWs()
    await a.add_symbols(["SOLUSDT"])  # must not raise; reconnect will resubscribe
    assert "SOLUSDT" in a.symbols


# --------------------------------------------------------------------------- runtime & API


async def test_runtime_restart_with_open_trade_on_non_pinned_screener_symbol(
    tmp_path: Path,
) -> None:
    base = load_settings(CONFIG_PATH)
    universe = [
        {"venue": "bybit_linear", "symbols": ["BTCUSDT"]},
        {"venue": "binance_usdm", "symbols": []},
    ]
    s: Settings = Settings.model_validate(
        {
            **base.model_dump(),
            "universe": universe,
            "runtime": {
                **base.runtime.model_dump(),
                "venue": Venue.BYBIT_LINEAR,
                "min_live_minutes": 0,
            },
            "scoring": {**base.scoring.model_dump(), "decision_log_path": None},
            "news": {**base.news.model_dump(), "calendar_path": None},
        }
    )
    offline = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)

    class DynFeed(BaseFeed):
        def __init__(self) -> None:
            self.books = {}
            self.all_instruments = offline
            self.extra_symbols: set[str] = set()

        @property
        def dynamic(self) -> bool:
            return True

        async def load_instruments(self) -> dict[str, Any]:
            return {"BTCUSDT": offline["BTCUSDT"]}

        async def run(self, on_trade: Any, on_book: Any, warmed_up: Any) -> None:
            warmed_up()

        async def add_symbols(self, symbols: list[str]) -> None:
            pass

        async def remove_symbols(self, symbols: list[str]) -> None:
            pass

    rt1 = Runtime(s, tmp_path, ROOT, offline, feed=DynFeed())
    await rt1.start()
    await rt1._apply_shortlist(["ETHUSDT"])
    rt1.views["ETHUSDT"].live_since = rt1.now() - timedelta(minutes=5)
    rt1.views["ETHUSDT"].last_price = D(3500)
    await rt1._on_accepted(
        "ETHUSDT", signal(entry="3500", stop="3480", risk="25", symbol="ETHUSDT")
    )
    assert rt1.paper is not None and rt1.engine is not None
    await rt1.paper.on_trade(Trade("bybit_linear:ETHUSDT", T0, D("3500"), D("1"), Side.BUY, "1"))
    [t_open] = rt1.engine.trades.values()
    assert t_open.state is TradeState.OPEN
    rt1.engine.store.close()

    # Restart with only BTCUSDT pinned, carrying the open ETHUSDT position on the broker
    feed2 = DynFeed()
    broker2 = PaperBroker(dict(offline), s.execution.paper, D(25000))
    broker2.force_position("ETHUSDT", t_open.open_qty, D("3500.05"))
    rt2 = Runtime(s, tmp_path, ROOT, offline, feed=feed2, broker=broker2)
    await rt2.start()
    assert "ETHUSDT" in rt2.instruments and "ETHUSDT" in rt2.builders
    assert "ETHUSDT" in feed2.extra_symbols
    assert rt2.engine is not None and t_open.trade_id in rt2.engine.trades
    assert rt2.engine.trades[t_open.trade_id].open_orders(OrderRole.STOP)
    assert rt2.engine.trades[t_open.trade_id].open_orders(OrderRole.TARGET)


async def test_runtime_approval_preserves_atr_when_view_result_cleared(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, min_live_minutes=0, require_approval=True)
    mark_live(rt, "BTCUSDT", 5)
    rt.views["BTCUSDT"].result = SimpleNamespace(  # type: ignore[assignment]
        candidate=SimpleNamespace(atr=D(2000))
    )
    await rt._on_accepted("BTCUSDT", signal())
    [a] = rt.approvals.values()
    assert a.atr == D(2000)

    # Subsequent scan clears view.result, then price spikes beyond 0.1 * ATR = 200
    rt.views["BTCUSDT"].result = None
    rt.views["BTCUSDT"].last_price = D(100_500)
    ok_res, msg = await rt.approve(a.approval_id)
    assert not ok_res and "price moved" in msg


async def test_runtime_tick_loop_survives_transient_on_tick_error(tmp_path: Path) -> None:
    rt = await make_runtime(tmp_path, tick_interval_s=0.01)
    rt.phase = "running"
    assert rt.engine is not None
    calls = 0
    real_on_tick = rt.engine.on_tick

    async def flaky_on_tick() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient network blip")
        await real_on_tick()

    rt.engine.on_tick = flaky_on_tick  # type: ignore[method-assign]
    task = asyncio.create_task(rt._tick_loop())
    for _ in range(50):
        if calls >= 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert calls >= 2


async def test_api_bybit_testnet_badge_and_bad_requests(tmp_path: Path) -> None:
    base = load_settings(CONFIG_PATH)
    s: Settings = Settings.model_validate(
        {
            **base.model_dump(),
            "universe": [
                {"venue": "bybit_linear", "symbols": ["BTCUSDT"]},
                {"venue": "binance_usdm", "symbols": []},
            ],
            "execution": {
                **base.execution.model_dump(),
                "binance": {**base.execution.binance.model_dump(), "use_testnet": True},
                "bybit": {**base.execution.bybit.model_dump(), "use_testnet": False},
            },
            "runtime": {
                **base.runtime.model_dump(),
                "venue": Venue.BYBIT_LINEAR,
                "feed": Feed.SYNTHETIC,
            },
            "scoring": {**base.scoring.model_dump(), "decision_log_path": None},
            "news": {**base.news.model_dump(), "calendar_path": None},
        }
    )
    offline = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)
    rt = Runtime(s, tmp_path, ROOT, offline)
    await rt.start()
    assert status_view(rt)["testnet"] is False

    api = Api(rt, "tok")
    server = await asyncio.start_server(api.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    auth = {"Authorization": "Bearer tok"}
    async with server, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
        assert (await c.get("/api/trades?days=abc", headers=auth)).status_code == 400
        assert (
            await c.post("/api/kill", headers=auth, content=b"{bad json")
        ).status_code == 400
        assert (
            await c.post("/api/kill", headers=auth, content=b"[1, 2, 3]")
        ).status_code == 400


async def test_bybit_feed_add_symbols_rolls_back_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = load_settings(CONFIG_PATH)
    offline = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)
    feed = BybitFeed(s, offline)
    feed.all_instruments = offline

    async def noop_trade(_t: Any, _live: bool) -> None:
        pass

    feed._on_trade = noop_trade

    async def boom(*_a: Any, **_kw: Any) -> list[list[Any]]:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(bb, "fetch_klines", boom)
    with pytest.raises(httpx.ConnectError):
        await feed.add_symbols(["SOLUSDT"])
    assert "SOLUSDT" not in feed._buffers
    assert "SOLUSDT" not in feed.adapter.symbols
