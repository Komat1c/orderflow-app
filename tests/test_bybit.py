"""Bybit: live broker (mocked v5 API), market-data helpers, whole-market screener and the
runtime's dynamic deep-analysis set."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from orderflow.adapters import bybit as bb
from orderflow.core.config import LIVE_ENV_FLAG, Mode, Settings, Venue, load_settings
from orderflow.core.models import Side
from orderflow.core.sessions import SessionCalendar
from orderflow.execution.bybit_broker import BybitBroker, parse_execution, parse_order_message
from orderflow.execution.models import OrderKind, OrderRequest, OrderRole, OrderStatus, OrderUpdate
from orderflow.runtime.__main__ import load_offline_instruments
from orderflow.runtime.screener import screen, screen_row, shortlist

from .conftest import CONFIG_PATH

D = Decimal
SECRET = "bysecret"
ROOT = CONFIG_PATH.parents[1]


class FakeBybit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.results: dict[tuple[str, str], Any] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        parts = urlsplit(str(request.url))
        body = request.content.decode() if request.content else ""
        self.calls.append(
            {
                "method": request.method,
                "path": parts.path,
                "query": parts.query,
                "params": dict(parse_qsl(parts.query)),
                "json": json.loads(body) if body else None,
                "raw": body,
                "headers": dict(request.headers),
            }
        )
        key = (request.method, parts.path)
        res = self.results.get(key, {"retCode": 0, "retMsg": "OK", "result": {}})
        if callable(res):
            res = res(self.calls[-1])
        return httpx.Response(200, json=res)


def ok(result: Any) -> dict[str, Any]:
    return {"retCode": 0, "retMsg": "OK", "result": result}


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> tuple[BybitBroker, FakeBybit, list[OrderUpdate]]:
    monkeypatch.setenv(LIVE_ENV_FLAG, "yes")
    monkeypatch.setenv("BYBIT_API_KEY", "bykey")
    monkeypatch.setenv("BYBIT_API_SECRET", SECRET)
    base = load_settings(CONFIG_PATH)
    s = base.model_copy(update={"app": base.app.model_copy(update={"mode": Mode.LIVE})})
    fake = FakeBybit()
    client = httpx.AsyncClient(
        base_url="https://bybit.test", transport=httpx.MockTransport(fake.handler)
    )
    broker = BybitBroker(s, client)
    updates: list[OrderUpdate] = []

    async def collect(u: OrderUpdate) -> None:
        updates.append(u)

    broker.set_update_handler(collect)
    return broker, fake, updates


def req(kind: OrderKind, **kw: Any) -> OrderRequest:
    base: dict[str, Any] = {
        "client_id": "of-abc-e1",
        "trade_id": "abc",
        "symbol": "SOLUSDT",
        "side": Side.BUY,
        "kind": kind,
        "role": OrderRole.ENTRY,
        "qty": D("12.0"),
    }
    return OrderRequest(**{**base, **kw})


# --------------------------------------------------------------------------- broker


def test_testnet_default_and_guards(live: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    broker, _, _ = live
    assert "testnet" in broker.rest and "testnet" in broker.ws
    with pytest.raises(RuntimeError, match="live"):
        BybitBroker(load_settings(CONFIG_PATH))


async def test_market_entry_signed_post(live: Any) -> None:
    broker, fake, updates = live
    await broker.place(req(OrderKind.MARKET))
    c = fake.calls[-1]
    assert (c["method"], c["path"]) == ("POST", "/v5/order/create")
    assert c["json"] == {
        "category": "linear",
        "symbol": "SOLUSDT",
        "side": "Buy",
        "qty": "12",
        "orderLinkId": "of-abc-e1",
        "positionIdx": 0,
        "orderType": "Market",
    }
    h = c["headers"]
    expected = hmac.new(
        SECRET.encode(),
        (h["x-bapi-timestamp"] + "bykey" + h["x-bapi-recv-window"] + c["raw"]).encode(),
        hashlib.sha256,
    ).hexdigest()
    assert h["x-bapi-sign"] == expected and h["x-bapi-api-key"] == "bykey"
    assert updates[-1].status is OrderStatus.NEW


async def test_stop_is_conditional_reduce_only(live: Any) -> None:
    broker, fake, _ = live
    await broker.place(
        req(
            OrderKind.STOP_MARKET,
            client_id="of-abc-s2",
            side=Side.SELL,
            role=OrderRole.STOP,
            trigger=D("185.50"),
            reduce_only=True,
        )
    )
    j = fake.calls[-1]["json"]
    assert j["orderType"] == "Market" and j["triggerPrice"] == "185.5"
    assert j["triggerDirection"] == 2 and j["triggerBy"] == "MarkPrice" and j["reduceOnly"] is True
    await broker.place(
        req(
            OrderKind.LIMIT,
            client_id="of-abc-t3",
            side=Side.SELL,
            role=OrderRole.TARGET,
            price=D("200.10"),
            reduce_only=True,
        )
    )
    j = fake.calls[-1]["json"]
    assert j["orderType"] == "Limit" and j["price"] == "200.1" and j["timeInForce"] == "GTC"


async def test_rejection_and_cancel_of_gone_order(live: Any) -> None:
    broker, fake, updates = live
    fake.results[("POST", "/v5/order/create")] = {
        "retCode": 110007,
        "retMsg": "Insufficient balance",
    }
    await broker.place(req(OrderKind.MARKET))
    assert updates[-1].status is OrderStatus.REJECTED and "110007" in str(updates[-1].reason)
    fake.results[("POST", "/v5/order/cancel")] = {"retCode": 110001, "retMsg": "order not exists"}
    await broker.cancel(req(OrderKind.LIMIT))
    assert updates[-1].status is OrderStatus.CANCELED
    fake.results[("POST", "/v5/order/cancel")] = {"retCode": 10006, "retMsg": "rate limit"}
    with pytest.raises(Exception, match="10006"):
        await broker.cancel(req(OrderKind.LIMIT))


async def test_reads_orders_positions_equity(live: Any) -> None:
    broker, fake, _ = live

    def orders(call: dict[str, Any]) -> dict[str, Any]:
        stop = {
            "orderLinkId": "of-abc-s2",
            "symbol": "SOLUSDT",
            "side": "Sell",
            "orderType": "Market",
            "qty": "12",
            "cumExecQty": "0",
            "triggerPrice": "185.5",
            "orderStatus": "Untriggered",
        }
        target = {
            "orderLinkId": "of-abc-t3",
            "symbol": "SOLUSDT",
            "side": "Sell",
            "orderType": "Limit",
            "qty": "6",
            "cumExecQty": "1",
            "price": "200.1",
            "triggerPrice": "0",
            "orderStatus": "New",
        }
        manual = {
            "orderLinkId": "",
            "symbol": "SOLUSDT",
            "side": "Buy",
            "orderType": "Limit",
            "qty": "1",
        }
        if call["params"].get("orderFilter") == "StopOrder":
            return ok({"list": [stop], "nextPageCursor": ""})
        return ok({"list": [target, stop, manual], "nextPageCursor": ""})

    fake.results[("GET", "/v5/order/realtime")] = orders
    fake.results[("GET", "/v5/position/list")] = ok(
        {
            "list": [
                {
                    "symbol": "SOLUSDT",
                    "side": "Buy",
                    "size": "12",
                    "avgPrice": "190.2",
                    "positionIdx": 0,
                },
                {"symbol": "ETHUSDT", "side": "", "size": "0", "avgPrice": "0", "positionIdx": 0},
            ]
        }
    )
    fake.results[("GET", "/v5/account/wallet-balance")] = ok({"list": [{"totalEquity": "1234.5"}]})
    got = {o.client_id: (o.kind, o.qty, o.price) for o in await broker.open_orders()}
    assert got == {
        "of-abc-t3": (OrderKind.LIMIT, D(5), D("200.1")),
        "of-abc-s2": (OrderKind.STOP_MARKET, D(12), D("185.5")),
    }
    pos = await broker.positions()
    assert list(pos) == ["SOLUSDT"] and pos["SOLUSDT"].qty == D(12)
    assert await broker.equity() == D("1234.5")
    get = next(c for c in fake.calls if c["path"] == "/v5/position/list")
    h = get["headers"]
    assert (
        h["x-bapi-sign"]
        == hmac.new(
            SECRET.encode(),
            (h["x-bapi-timestamp"] + "bykey" + h["x-bapi-recv-window"] + get["query"]).encode(),
            hashlib.sha256,
        ).hexdigest()
    )
    fake.results[("GET", "/v5/position/list")] = ok(
        {"list": [{"symbol": "X", "positionIdx": 1, "size": "0"}]}
    )
    with pytest.raises(RuntimeError, match="hedge mode"):
        await broker.check_account()


async def test_private_stream_parsing(live: Any) -> None:
    broker, _, updates = live
    auth = broker.auth_message(now_ms=1_000)
    assert auth["args"][:2] == ["bykey", 11_000]
    assert (
        auth["args"][2]
        == hmac.new(SECRET.encode(), b"GET/realtime11000", hashlib.sha256).hexdigest()
    )
    await broker.on_stream(
        {
            "topic": "execution",
            "data": [
                {
                    "orderLinkId": "of-abc-e1",
                    "symbol": "SOLUSDT",
                    "execQty": "4",
                    "execPrice": "190.1",
                    "execFee": "0.42",
                    "leavesQty": "8",
                    "orderQty": "12",
                    "execType": "Trade",
                    "execTime": "1765792800000",
                },
                {
                    "orderLinkId": "of-abc-e1",
                    "symbol": "SOLUSDT",
                    "execQty": "0",
                    "execPrice": "0",
                    "execType": "Funding",
                },
            ],
        }
    )
    await broker.on_stream(
        {
            "topic": "order",
            "data": [
                {
                    "orderLinkId": "of-abc-e1",
                    "symbol": "SOLUSDT",
                    "orderStatus": "PartiallyFilled",
                    "cumExecQty": "4",
                    "avgPrice": "190.1",
                    "cumExecFee": "0.42",
                    "updatedTime": "1765792800000",
                },
                {"orderLinkId": "", "symbol": "SOLUSDT", "orderStatus": "New"},
            ],
        }
    )
    fill, status = updates
    assert (fill.status, fill.cum_filled, fill.last_fill_price, fill.fee) == (
        OrderStatus.PARTIALLY_FILLED,
        D(4),
        D("190.1"),
        D("0.42"),
    )
    assert status.cum_filled == D(4) and status.fee == 0  # fees only from executions
    assert (
        parse_order_message(
            {"orderLinkId": "x", "symbol": "S", "orderStatus": "Deactivated"}
        ).status
        is OrderStatus.CANCELED
    )  # type: ignore[union-attr]
    done = parse_execution(
        {
            "orderLinkId": "x",
            "symbol": "S",
            "execQty": "8",
            "execPrice": "1",
            "leavesQty": "0",
            "orderQty": "12",
        }
    )
    assert done is not None and done.status is OrderStatus.FILLED and done.cum_filled == D(12)


# --------------------------------------------------------------------------- market data


def instrument_info(
    sym: str, status: str = "Trading", quote: str = "USDT", kind: str = "LinearPerpetual"
) -> dict[str, Any]:
    return {
        "symbol": sym,
        "status": status,
        "quoteCoin": quote,
        "contractType": kind,
        "priceFilter": {"tickSize": "0.0100"},
        "lotSizeFilter": {"qtyStep": "0.1", "minNotionalValue": "5"},
    }


async def test_fetch_all_instruments_pages_and_filters() -> None:
    fake = FakeBybit()

    def page(call: dict[str, Any]) -> dict[str, Any]:
        if call["params"].get("cursor") == "p2":
            return ok(
                {
                    "list": [instrument_info("SOLUSDT"), instrument_info("XUSDC", quote="USDC")],
                    "nextPageCursor": "",
                }
            )
        return ok(
            {
                "list": [
                    instrument_info("BTCUSDT"),
                    instrument_info("OLDUSDT", status="Closed"),
                    instrument_info("BTC-27DEC", kind="LinearFutures"),
                ],
                "nextPageCursor": "p2",
            }
        )

    fake.results[("GET", bb.INSTRUMENTS_PATH)] = page
    async with httpx.AsyncClient(
        base_url="https://x", transport=httpx.MockTransport(fake.handler)
    ) as c:
        found = await bb.fetch_all_instruments(c)
    assert [i.symbol for i in found] == ["BTCUSDT", "SOLUSDT"]
    assert (
        found[0].tick_size == D("0.01")
        and found[0].lot_size == D("0.1")
        and found[0].key == "bybit_linear:BTCUSDT"
    )


async def test_tradfi_and_high_fee_contracts_are_not_screened() -> None:
    """Bybit lists stock/ETF/commodity perpetuals as USDT contracts (e.g. SNDKUSDT, Sandisk
    stock; SNXXUSDT, a 2x SNDK ETF at ~0.24% taker fee). New trades: crypto only; contracts
    already traded stay known so open positions can be managed."""
    fake = FakeBybit()
    rows = [
        {**instrument_info("BTCUSDT"), "symbolType": ""},
        {**instrument_info("SNDKUSDT"), "symbolType": "stock"},
        {**instrument_info("SNXXUSDT"), "symbolType": "etf", "takerFeeRate": "0.0024"},
        {**instrument_info("XAUUSDT"), "symbolType": "commodity"},
        {**instrument_info("PRICYUSDT"), "symbolType": "", "takerFeeRate": "0.002"},
        instrument_info("SOLUSDT"),  # older listings may omit symbolType: crypto
    ]
    fake.results[("GET", bb.INSTRUMENTS_PATH)] = lambda call: ok(
        {"list": rows, "nextPageCursor": ""}
    )
    async with httpx.AsyncClient(
        base_url="https://x", transport=httpx.MockTransport(fake.handler)
    ) as c:
        screenable, every = await bb.fetch_instruments_split(c, max_taker_fee_rate=0.001)
        everything = await bb.fetch_all_instruments(c)
    assert [i.symbol for i in screenable] == ["BTCUSDT", "SOLUSDT"]
    assert len(every) == len(everything) == 6


async def test_fetch_klines_pages_backwards() -> None:
    fake = FakeBybit()
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(minutes=2500)
    t0 = int(start.timestamp() * 1000)

    def klines(call: dict[str, Any]) -> dict[str, Any]:
        hi = int(call["params"]["end"])
        rows = [[str(t), "1", "2", "0.5", "1.5", "10", "15"] for t in range(t0, hi + 1, 60_000)][
            -1000:
        ]
        return ok({"list": list(reversed(rows))})  # newest first, like Bybit

    fake.results[("GET", bb.KLINE_PATH)] = klines
    async with httpx.AsyncClient(
        base_url="https://x", transport=httpx.MockTransport(fake.handler)
    ) as c:
        rows = await bb.fetch_klines(c, "BTCUSDT", "1", start, end)
    assert len(rows) == 2500 and int(rows[0][0]) == t0 and len(fake.calls) == 3
    assert all(int(a[0]) < int(b[0]) for a, b in pairwise(rows))
    layout = bb.kline_row_to_binance_layout(rows[0])
    assert layout[5] == "10" and layout[9] == "5"  # no taker split on Bybit: half and half


# --------------------------------------------------------------------------- screener


def hourly(
    cal: SessionCalendar, now: datetime, lows: list[float], today_low: float, price: float
) -> list[list[Any]]:
    """One row per hour; session k has its low at the given value, range 10 above it."""
    rows: list[list[Any]] = []
    today = cal.session_date(now)
    for k, low in enumerate(lows + [today_low]):
        s = cal.session(today - timedelta(days=len(lows) - k))
        t = s.start
        is_today = k == len(lows)
        while t < min(s.end, now):
            hi = max(low + 10, price) if is_today else low + 10
            px = price if is_today else low + 5  # past sessions close mid-range
            ts = str(int(t.timestamp() * 1000))
            rows.append([ts, str(px), str(hi), str(low), str(px), "5", "1"])
            t += timedelta(hours=1)
    return rows


def test_screen_row_and_shortlist() -> None:
    s = load_settings(CONFIG_PATH)
    cal = SessionCalendar.from_settings(s.session)
    now = datetime(2026, 12, 15, 10, tzinfo=UTC)
    inst = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)[
        "SOLUSDT"
    ]
    lows = [100.0 + (i % 3) for i in range(16)]  # 3D low 100 or 101..., 7D low 100
    near = screen_row(
        inst, hourly(cal, now, lows, today_low=104, price=103), D(103), 5e7, cal, s, now
    )
    assert near is not None and near.low == D(100) and not near.swept
    assert near.atr > 0 and 0 < near.distance_atr < 1
    swept = screen_row(
        inst, hourly(cal, now, lows, today_low=98, price=100.5), D("100.5"), 5e7, cal, s, now
    )
    assert swept is not None and swept.swept
    far = screen_row(
        inst, hourly(cal, now, lows, today_low=140, price=150), D(150), 5e7, cal, s, now
    )
    assert far is not None and far.distance_atr > 3
    assert screen_row(inst, hourly(cal, now, lows[:4], 104, 103), D(103), 5e7, cal, s, now) is None
    broken = hourly(cal, now, lows, 104, 103)
    broken[23][4] = "999"  # session closes above its own high: symbol skipped, no crash
    assert screen_row(inst, broken, D(103), 5e7, cal, s, now) is None
    from dataclasses import replace

    rows = [
        replace(near, symbol="A", distance_atr=0.4),
        replace(swept, symbol="B", distance_atr=-0.6),
        replace(far, symbol="C"),
        replace(near, symbol="D", distance_atr=0.1),
        replace(swept, symbol="E", distance_atr=-3.0),
    ]
    assert shortlist(rows, s) == ["D", "A", "B"]


async def test_screen_end_to_end_with_mock() -> None:
    s = load_settings(CONFIG_PATH)
    s = s.model_copy(update={"screener": s.screener.model_copy(update={"min_turnover_24h": 1e6})})
    cal = SessionCalendar.from_settings(s.session)
    now = datetime(2026, 12, 15, 10, tzinfo=UTC)
    offline = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)
    fake = FakeBybit()
    fake.results[("GET", bb.TICKERS_PATH)] = ok(
        {
            "list": [
                {"symbol": "SOLUSDT", "lastPrice": "103", "turnover24h": "50000000"},
                {"symbol": "ETHUSDT", "lastPrice": "103", "turnover24h": "100"},
            ]
        }
    )  # too thin
    lows = [100.0 + (i % 3) for i in range(16)]
    fake.results[("GET", bb.KLINE_PATH)] = lambda call: ok(
        {"list": list(reversed(hourly(cal, now, lows, 104, 103)))}
    )
    async with httpx.AsyncClient(
        base_url="https://x", transport=httpx.MockTransport(fake.handler)
    ) as c:
        res = await screen(c, offline, s, cal, now)
    assert res.screened == 1 and [r.symbol for r in res.rows] == ["SOLUSDT"]
    assert res.shortlist == ["SOLUSDT"]


# --------------------------------------------------------------------------- dynamic deep set


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


async def test_adapter_subscribes_in_chunks() -> None:
    s = load_settings(CONFIG_PATH)
    a = bb.BybitLinearAdapter(s.data.bybit_linear, s.data.reconnect, [])
    a._ws = FakeWs()
    syms = [f"S{i}USDT" for i in range(7)]
    await a.add_symbols(syms)
    sent = a._ws.sent
    assert [m["op"] for m in sent] == ["subscribe", "subscribe"]  # 14 topics, max 10 per message
    assert sum(len(m["args"]) for m in sent) == 14 and set(a.books) == set(syms)
    await a.remove_symbols(["S0USDT", "NOPE"])
    assert sent[-1] == {"op": "unsubscribe", "args": ["publicTrade.S0USDT", "orderbook.50.S0USDT"]}
    assert "S0USDT" not in a.books


async def test_runtime_promotes_and_retires_symbols(tmp_path: Path) -> None:
    from orderflow.runtime.feeds import Feed
    from orderflow.runtime.service import Runtime

    from .test_execution import signal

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
            "screener": {**base.screener.model_dump(), "drop_after_minutes": 0},
            "scoring": {**base.scoring.model_dump(), "decision_log_path": None},
            "news": {**base.news.model_dump(), "calendar_path": None},
        }
    )
    offline = load_offline_instruments(ROOT / "config" / "instruments.yaml", Venue.BYBIT_LINEAR)

    class DynFeed(Feed):
        def __init__(self) -> None:
            self.books = {}
            self.all_instruments = offline
            self.added: list[str] = []
            self.removed: list[str] = []

        @property
        def dynamic(self) -> bool:
            return True

        async def load_instruments(self) -> dict[str, Any]:
            return {"BTCUSDT": offline["BTCUSDT"]}

        async def run(self, on_trade: Any, on_book: Any, warmed_up: Any) -> None:
            warmed_up()

        async def add_symbols(self, symbols: list[str]) -> None:
            self.added += symbols

        async def remove_symbols(self, symbols: list[str]) -> None:
            self.removed += symbols

    feed = DynFeed()
    rt = Runtime(s, tmp_path, ROOT, offline, feed=feed)
    await rt.start()
    assert set(rt.builders) == {"BTCUSDT"}
    await rt._apply_shortlist(["SOLUSDT", "ETHUSDT"])
    assert feed.added == ["SOLUSDT", "ETHUSDT"] and set(rt.builders) == {
        "BTCUSDT",
        "SOLUSDT",
        "ETHUSDT",
    }
    assert rt.paper is not None and "SOLUSDT" in rt.paper._inst  # paper broker sees new symbols

    rt.views["ETHUSDT"].live_since = rt.now() - timedelta(minutes=5)
    rt.views["ETHUSDT"].last_price = D(3500)
    await rt._on_accepted("ETHUSDT", signal(entry="3500", stop="3480", risk="25", symbol="ETHUSDT"))
    assert rt.engine is not None and len(rt.engine.trades) == 1

    await rt._apply_shortlist(
        []
    )  # nothing shortlisted: drop SOL, keep pinned BTC and ETH (open trade)
    assert feed.removed == ["SOLUSDT"] and set(rt.builders) == {"BTCUSDT", "ETHUSDT"}


# --------------------------------------------------------------- outside-the-bot history


async def test_closed_positions_attributed_by_order_link_id(live: Any) -> None:
    broker, fake, _ = live
    t0 = datetime(2026, 12, 1, tzinfo=UTC)

    def closed(call: dict[str, Any]) -> dict[str, Any]:
        start = int(call["params"]["startTime"])
        assert int(call["params"]["endTime"]) - start <= 7 * 86_400_000  # Bybit's window limit
        if start != int(t0.timestamp() * 1000):
            return ok({"list": [], "nextPageCursor": ""})
        rows = [
            {"symbol": "BTCUSDT", "orderId": "x1", "side": "Sell", "closedSize": "0.01",
             "avgEntryPrice": "90000", "avgExitPrice": "91000", "closedPnl": "9.5",
             "updatedTime": str(int((t0 + timedelta(hours=1)).timestamp() * 1000))},
            {"symbol": "ETHUSDT", "orderId": "x2", "side": "Buy", "closedSize": "1",
             "avgEntryPrice": "3000", "avgExitPrice": "3100", "closedPnl": "-101",
             "updatedTime": str(int((t0 + timedelta(hours=2)).timestamp() * 1000))},
            {"symbol": "SOLUSDT", "orderId": "x3", "side": "Sell", "closedSize": "5",
             "avgEntryPrice": "150", "avgExitPrice": "149", "closedPnl": "-5.2",
             "updatedTime": str(int((t0 + timedelta(hours=3)).timestamp() * 1000))},
        ]  # fmt: skip
        return ok({"list": rows, "nextPageCursor": ""})

    links = {"x1": "of-abc-s1", "x2": "manual-123"}  # x3: no longer retrievable (demo: 7 days)

    def execs(call: dict[str, Any]) -> dict[str, Any]:
        oid = call["params"]["orderId"]
        return ok({"list": [{"orderLinkId": links[oid]}] if oid in links else []})

    fake.results[("GET", "/v5/position/closed-pnl")] = closed
    fake.results[("GET", "/v5/execution/list")] = execs
    recs = await broker.closed_positions(t0, t0 + timedelta(days=10), "of")
    assert recs is not None
    by = {r.symbol: r for r in recs}
    assert by["BTCUSDT"].ours is True and by["BTCUSDT"].side == "long"
    assert by["ETHUSDT"].ours is False and by["ETHUSDT"].side == "short"
    assert by["ETHUSDT"].pnl == D("-101")
    assert by["SOLUSDT"].ours is None
    assert [r.symbol for r in recs] == ["SOLUSDT", "ETHUSDT", "BTCUSDT"]  # newest first
    # two 7-day windows; order owners are looked up once and cached
    n_exec = sum(c["path"] == "/v5/execution/list" for c in fake.calls)
    await broker.closed_positions(t0, t0 + timedelta(days=10), "of")
    assert sum(c["path"] == "/v5/execution/list" for c in fake.calls) == n_exec == 3
