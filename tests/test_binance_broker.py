"""Live broker against a mocked Binance (no network): routing, signing, errors, stream parsing."""

from __future__ import annotations

import hashlib
import hmac
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from orderflow.core.config import LIVE_ENV_FLAG, Mode, ValidationError, load_settings
from orderflow.core.models import Side
from orderflow.execution.binance_broker import (
    BinanceFuturesBroker,
    fmt,
    parse_order_trade_update,
)
from orderflow.execution.models import OrderKind, OrderRequest, OrderRole, OrderStatus, OrderUpdate

from .conftest import CONFIG_PATH

D = Decimal
SECRET = "s3cret"


class FakeBinance:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], dict[str, str]]] = []
        self.responses: dict[tuple[str, str], tuple[int, Any]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        parts = urlsplit(str(request.url))
        params = dict(parse_qsl(parts.query))
        self.calls.append((request.method, parts.path, params, dict(request.headers)))
        status, body = self.responses.get((request.method, parts.path), (200, {}))
        return httpx.Response(status, json=body)


@pytest.fixture
def live(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[BinanceFuturesBroker, FakeBinance, list[OrderUpdate]]:
    monkeypatch.setenv(LIVE_ENV_FLAG, "yes")
    monkeypatch.setenv("BINANCE_API_KEY", "k3y")
    monkeypatch.setenv("BINANCE_API_SECRET", SECRET)
    base = load_settings(CONFIG_PATH)
    s = base.model_copy(update={"app": base.app.model_copy(update={"mode": Mode.LIVE})})
    fake = FakeBinance()
    client = httpx.AsyncClient(
        base_url="https://testnet.example", transport=httpx.MockTransport(fake.handler)
    )
    broker = BinanceFuturesBroker(s, client)
    updates: list[OrderUpdate] = []

    async def collect(u: OrderUpdate) -> None:
        updates.append(u)

    broker.set_update_handler(collect)
    return broker, fake, updates


def req(kind: OrderKind, **kw: Any) -> OrderRequest:
    defaults: dict[str, Any] = {
        "client_id": "of-abc-e1",
        "trade_id": "abc",
        "symbol": "BTCUSDT",
        "side": Side.BUY,
        "kind": kind,
        "role": OrderRole.ENTRY,
        "qty": D("0.208"),
    }
    return OrderRequest(**{**defaults, **kw})


def test_refuses_without_live_mode_or_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    s = load_settings(CONFIG_PATH)
    with pytest.raises(RuntimeError, match="live"):
        BinanceFuturesBroker(s)  # paper settings
    monkeypatch.delenv(LIVE_ENV_FLAG, raising=False)
    with pytest.raises(ValidationError, match=LIVE_ENV_FLAG):  # layer 1: settings refuse
        s.model_copy(update={"app": s.app.model_copy(update={"mode": Mode.LIVE})})
    monkeypatch.setenv(LIVE_ENV_FLAG, "yes")
    live = s.model_copy(update={"app": s.app.model_copy(update={"mode": Mode.LIVE})})
    monkeypatch.delenv(LIVE_ENV_FLAG)
    with pytest.raises(RuntimeError, match=LIVE_ENV_FLAG):  # layer 2: broker re-checks
        BinanceFuturesBroker(live)


def test_testnet_is_default(live: Any) -> None:
    broker, _, _ = live
    assert "testnet" in broker.rest and "binancefuture" in broker.ws


async def test_market_entry_is_signed(live: Any) -> None:
    broker, fake, updates = live
    await broker.place(req(OrderKind.MARKET))
    method, path, params, headers = fake.calls[-1]
    assert (method, path) == ("POST", "/fapi/v1/order")
    assert params["type"] == "MARKET" and params["quantity"] == "0.208"
    assert params["newClientOrderId"] == "of-abc-e1" and "reduceOnly" not in params
    assert headers["x-mbx-apikey"] == "k3y"
    sig = params.pop("signature")
    query = "&".join(f"{k}={v}" for k, v in params.items())
    assert sig == hmac.new(SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
    assert updates[-1].status is OrderStatus.NEW


async def test_stop_goes_to_algo_endpoint(live: Any) -> None:
    broker, fake, _ = live
    await broker.place(
        req(
            OrderKind.STOP_MARKET,
            client_id="of-abc-s2",
            side=Side.SELL,
            role=OrderRole.STOP,
            trigger=D("99500.0"),
            reduce_only=True,
        )
    )
    method, path, p, _ = fake.calls[-1]
    assert (method, path) == ("POST", "/fapi/v1/algoOrder")
    assert p["algoType"] == "CONDITIONAL" and p["type"] == "STOP_MARKET"
    assert p["triggerPrice"] == "99500" and p["clientAlgoId"] == "of-abc-s2"
    assert p["reduceOnly"] == "true" and p["workingType"] == "MARK_PRICE"
    await broker.cancel(req(OrderKind.STOP_MARKET, client_id="of-abc-s2"))
    assert fake.calls[-1][:2] == ("DELETE", "/fapi/v1/algoOrder")


async def test_limit_target(live: Any) -> None:
    broker, fake, _ = live
    await broker.place(
        req(
            OrderKind.LIMIT,
            client_id="of-abc-t3",
            side=Side.SELL,
            role=OrderRole.TARGET,
            price=D("100500.0"),
            reduce_only=True,
        )
    )
    _, path, p, _ = fake.calls[-1]
    assert path == "/fapi/v1/order" and p["type"] == "LIMIT" and p["timeInForce"] == "GTC"
    assert p["price"] == "100500" and p["reduceOnly"] == "true"


async def test_rejection_and_unknown_cancel(live: Any) -> None:
    broker, fake, updates = live
    fake.responses[("POST", "/fapi/v1/order")] = (
        400,
        {"code": -2019, "msg": "Margin is insufficient."},
    )
    await broker.place(req(OrderKind.MARKET))
    assert updates[-1].status is OrderStatus.REJECTED and "-2019" in str(updates[-1].reason)
    fake.responses[("DELETE", "/fapi/v1/order")] = (
        400,
        {"code": -2011, "msg": "Unknown order sent."},
    )
    await broker.cancel(req(OrderKind.LIMIT))
    assert updates[-1].status is OrderStatus.CANCELED  # already gone: not an error
    fake.responses[("DELETE", "/fapi/v1/algoOrder")] = (
        200,
        {"algoId": 1, "code": "200", "msg": "success"},
    )
    await broker.cancel(req(OrderKind.STOP_MARKET))  # string code 200 is a success


async def test_network_error_leaves_order_pending(live: Any) -> None:
    broker, _fake, updates = live

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    broker._http = httpx.AsyncClient(base_url="https://x", transport=httpx.MockTransport(boom))
    await broker.place(req(OrderKind.MARKET))
    assert updates == []  # unknown outcome: reconciliation decides


async def test_reads_positions_orders_equity(live: Any) -> None:
    broker, fake, _ = live
    fake.responses[("GET", "/fapi/v2/positionRisk")] = (
        200,
        [
            {"symbol": "BTCUSDT", "positionAmt": "0.208", "entryPrice": "100000.5"},
            {"symbol": "ETHUSDT", "positionAmt": "0.000", "entryPrice": "0"},
        ],
    )
    fake.responses[("GET", "/fapi/v1/openOrders")] = (
        200,
        [
            {
                "clientOrderId": "of-abc-t3",
                "symbol": "BTCUSDT",
                "type": "LIMIT",
                "side": "SELL",
                "origQty": "0.104",
                "executedQty": "0.004",
                "price": "100500",
            }
        ],
    )
    fake.responses[("GET", "/fapi/v1/openAlgoOrders")] = (
        200,
        [
            {
                "clientAlgoId": "of-abc-s2",
                "symbol": "BTCUSDT",
                "side": "SELL",
                "quantity": "0.208",
                "triggerPrice": "99500",
            }
        ],
    )
    fake.responses[("GET", "/fapi/v2/account")] = (200, {"totalMarginBalance": "25010.5"})
    assert list(await broker.positions()) == ["BTCUSDT"]
    orders = await broker.open_orders()
    assert [(o.client_id, o.kind, o.qty) for o in orders] == [
        ("of-abc-t3", OrderKind.LIMIT, D("0.100")),
        ("of-abc-s2", OrderKind.STOP_MARKET, D("0.208")),
    ]
    assert await broker.equity() == D("25010.5")


async def test_hedge_mode_refused(live: Any) -> None:
    broker, fake, _ = live
    fake.responses[("GET", "/fapi/v1/positionSide/dual")] = (200, {"dualSidePosition": True})
    with pytest.raises(RuntimeError, match="hedge mode"):
        await broker.check_account()


def test_parse_order_trade_update() -> None:
    msg = {
        "e": "ORDER_TRADE_UPDATE",
        "T": 1765792800000,
        "o": {
            "s": "BTCUSDT",
            "c": "of-abc-e1",
            "X": "PARTIALLY_FILLED",
            "z": "0.100",
            "ap": "100000.5",
            "l": "0.100",
            "L": "100000.5",
            "n": "5.0",
            "N": "USDT",
        },
    }
    u = parse_order_trade_update(msg)
    assert u is not None and u.status is OrderStatus.PARTIALLY_FILLED
    assert (u.cum_filled, u.last_fill_qty, u.fee) == (D("0.100"), D("0.100"), D("5.0"))
    bnb = {**msg, "o": {**msg["o"], "N": "BNB"}}
    assert parse_order_trade_update(bnb).fee == 0  # type: ignore[union-attr]
    assert parse_order_trade_update({"e": "ACCOUNT_UPDATE"}) is None


def test_fmt() -> None:
    assert (fmt(D("100000.0")), fmt(D("0.2080")), fmt(D("1E+5"))) == ("100000", "0.208", "100000")
