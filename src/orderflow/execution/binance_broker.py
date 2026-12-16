"""Live broker for Binance USD-M futures (testnet by default).

Endpoints (signed with HMAC-SHA256, ``X-MBX-APIKEY`` header):
* MARKET / LIMIT:  ``POST /fapi/v1/order``, ``DELETE /fapi/v1/order``, ``GET /fapi/v1/openOrders``
* STOP_MARKET:     since 2025-12, conditional orders go through the **algo service**:
                   ``POST /fapi/v1/algoOrder`` (``algoType=CONDITIONAL``, ``triggerPrice``,
                   ``clientAlgoId``), ``DELETE /fapi/v1/algoOrder``, ``GET /fapi/v1/openAlgoOrders``.
                   The old ``/fapi/v1/order`` route now rejects stops (error -4120).
* Positions / equity: ``GET /fapi/v2/positionRisk``, ``GET /fapi/v2/account``
* Account mode: ``GET /fapi/v1/positionSide/dual``. Hedge mode is refused (we assume one-way).
* Fills: user data stream (``POST /fapi/v1/listenKey``, keep-alive ``PUT``), event
  ``ORDER_TRADE_UPDATE``. When an algo stop triggers, Binance creates a new regular order;
  its fill may arrive under an id we did not create, and the engine attributes such fills to
  the trade on that symbol. Reconciliation (every ``reconcile_interval_s``) is the
  backstop for anything a stream message misses.

Status: written against Binance's published docs but **not yet run against the exchange**
(this project's build environment cannot reach it). Run it on the testnet first.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
import websockets

from orderflow.core.config import LIVE_ENV_FLAG, LIVE_ENV_VALUE, ExecutionSettings, Mode, Settings
from orderflow.core.models import ZERO, Side, ms_to_utc
from orderflow.execution.broker import Broker
from orderflow.execution.models import (
    BrokerOrder,
    BrokerPosition,
    OrderKind,
    OrderRequest,
    OrderStatus,
    OrderUpdate,
)

log = logging.getLogger(__name__)

_STATUS = {
    "NEW": OrderStatus.NEW,
    "PARTIALLY_FILLED": OrderStatus.PARTIALLY_FILLED,
    "FILLED": OrderStatus.FILLED,
    "CANCELED": OrderStatus.CANCELED,
    "EXPIRED": OrderStatus.EXPIRED,
    "EXPIRED_IN_MATCH": OrderStatus.EXPIRED,
    "REJECTED": OrderStatus.REJECTED,
}
_UNKNOWN_ORDER_CODES = {-2011, -2013}


class BinanceError(Exception):
    def __init__(self, status: int, code: int | None, msg: str) -> None:
        super().__init__(f"HTTP {status} code {code}: {msg}")
        self.code = code
        self.msg = msg


def fmt(d: Decimal) -> str:
    """Plain decimal string, never scientific notation."""
    s = format(d.normalize(), "f")
    return s


def _code(body: Any) -> int | None:
    """Binance error code if present (some success bodies carry code 200 as a string)."""
    if not isinstance(body, dict) or "code" not in body:
        return None
    try:
        return int(body["code"])
    except (TypeError, ValueError):
        return None


def sign(secret: str, query: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def parse_order_trade_update(msg: dict[str, Any]) -> OrderUpdate | None:
    if msg.get("e") != "ORDER_TRADE_UPDATE":
        return None
    o = msg["o"]
    status = _STATUS.get(o.get("X", ""))
    if status is None:
        return None
    last_qty = Decimal(str(o.get("l", "0")))
    fee = Decimal(str(o.get("n", "0"))) if last_qty > ZERO else ZERO
    if fee and o.get("N") not in (None, "USDT", "USDC"):
        log.warning("fee for %s paid in %s; P&L fees will be understated", o.get("c"), o.get("N"))
        fee = ZERO
    avg = Decimal(str(o.get("ap", "0")))
    return OrderUpdate(
        client_id=o["c"],
        symbol=o["s"],
        status=status,
        cum_filled=Decimal(str(o.get("z", "0"))),
        avg_price=avg if avg > ZERO else None,
        last_fill_qty=last_qty,
        last_fill_price=Decimal(str(o["L"])) if last_qty > ZERO else None,
        fee=fee,
        ts=ms_to_utc(int(msg.get("T") or msg.get("E") or time.time() * 1000)),
    )


class BinanceFuturesBroker(Broker):
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        super().__init__()
        if settings.app.mode is not Mode.LIVE:
            raise RuntimeError("BinanceFuturesBroker requires app.mode = live")
        import os

        if os.environ.get(LIVE_ENV_FLAG) != LIVE_ENV_VALUE:
            raise RuntimeError(f"live trading needs {LIVE_ENV_FLAG}={LIVE_ENV_VALUE}")
        self._ex: ExecutionSettings = settings.execution
        b = self._ex.binance
        self._key, self._secret = b.credentials()
        self.rest = b.testnet_rest_base_url if b.use_testnet else b.rest_base_url
        self.ws = b.testnet_ws_base_url if b.use_testnet else b.ws_base_url
        self._recv = b.recv_window_ms
        self._keepalive_s = b.listen_key_keepalive_min * 60
        self._http = client or httpx.AsyncClient(base_url=self.rest, timeout=10.0)
        log.log(logging.INFO if b.use_testnet else logging.WARNING,
                "LIVE broker on %s", "TESTNET" if b.use_testnet else "PRODUCTION")

    # ---- HTTP -------------------------------------------------------------------------

    async def _request(
        self, method: str, path: str, params: dict[str, Any] | None = None, signed: bool = True
    ) -> Any:
        p = {k: v for k, v in (params or {}).items() if v is not None}
        if signed:
            p["timestamp"] = int(time.time() * 1000)
            p["recvWindow"] = self._recv
            query = urlencode(p)
            query += f"&signature={sign(self._secret, query)}"
        else:
            query = urlencode(p)
        url = f"{path}?{query}" if query else path
        resp = await self._http.request(method, url, headers={"X-MBX-APIKEY": self._key})
        body = resp.json() if resp.content else {}
        code = _code(body)
        if resp.status_code >= 400 or (code is not None and code < 0):
            msg = body.get("msg", resp.text) if isinstance(body, dict) else resp.text
            raise BinanceError(resp.status_code, code, str(msg))
        return body

    async def check_account(self) -> None:
        """Refuse hedge mode: the engine assumes one-way positions."""
        mode = await self._request("GET", "/fapi/v1/positionSide/dual")
        if mode.get("dualSidePosition"):
            raise RuntimeError("account is in hedge mode; switch Binance futures to one-way mode")

    # ---- broker interface --------------------------------------------------------------

    async def place(self, req: OrderRequest) -> None:
        side = "BUY" if req.side is Side.BUY else "SELL"
        try:
            if req.kind is OrderKind.STOP_MARKET:
                assert req.trigger is not None
                await self._request("POST", "/fapi/v1/algoOrder", {
                    "algoType": "CONDITIONAL", "symbol": req.symbol, "side": side,
                    "type": "STOP_MARKET", "quantity": fmt(req.qty),
                    "triggerPrice": fmt(req.trigger), "reduceOnly": "true",
                    "workingType": self._ex.stop_working_type,
                    "priceProtect": "true" if self._ex.stop_price_protect else "false",
                    "clientAlgoId": req.client_id,
                })  # fmt: skip
            else:
                params: dict[str, Any] = {
                    "symbol": req.symbol, "side": side, "quantity": fmt(req.qty),
                    "newClientOrderId": req.client_id, "newOrderRespType": "ACK",
                }  # fmt: skip
                if req.reduce_only:
                    params["reduceOnly"] = "true"
                if req.kind is OrderKind.MARKET:
                    params["type"] = "MARKET"
                else:
                    assert req.price is not None
                    params.update({"type": "LIMIT", "timeInForce": "GTC", "price": fmt(req.price)})
                await self._request("POST", "/fapi/v1/order", params)
        except BinanceError as exc:
            await self._emit(
                OrderUpdate(
                    req.client_id, req.symbol, OrderStatus.REJECTED, reason=f"{exc.code}: {exc.msg}"
                )
            )
            return
        except httpx.HTTPError as exc:
            # Unknown outcome: the order may or may not exist. Reconciliation decides.
            log.error("place %s: network error %s; reconciliation will resolve", req.client_id, exc)
            return
        await self._emit(OrderUpdate(req.client_id, req.symbol, OrderStatus.NEW))

    async def cancel(self, req: OrderRequest) -> None:
        try:
            if req.kind is OrderKind.STOP_MARKET:
                await self._request("DELETE", "/fapi/v1/algoOrder", {"clientAlgoId": req.client_id})
            else:
                await self._request(
                    "DELETE",
                    "/fapi/v1/order",
                    {"symbol": req.symbol, "origClientOrderId": req.client_id},
                )
        except BinanceError as exc:
            if exc.code not in _UNKNOWN_ORDER_CODES:
                raise
            log.info("cancel %s: already gone (%s)", req.client_id, exc.msg)
        await self._emit(OrderUpdate(req.client_id, req.symbol, OrderStatus.CANCELED))

    async def open_orders(self) -> list[BrokerOrder]:
        regular = await self._request("GET", "/fapi/v1/openOrders")
        algo = await self._request("GET", "/fapi/v1/openAlgoOrders")
        algo_rows = algo if isinstance(algo, list) else algo.get("orders", [])
        out = [
            BrokerOrder(o["clientOrderId"], o["symbol"],
                        OrderKind.LIMIT if o["type"] == "LIMIT" else OrderKind.MARKET,
                        Side.BUY if o["side"] == "BUY" else Side.SELL,
                        Decimal(o["origQty"]) - Decimal(o.get("executedQty", "0")),
                        Decimal(o["price"]) if Decimal(o.get("price", "0")) else None)
            for o in regular
        ]  # fmt: skip
        out += [
            BrokerOrder(o["clientAlgoId"], o["symbol"], OrderKind.STOP_MARKET,
                        Side.BUY if o["side"] == "BUY" else Side.SELL, Decimal(str(o["quantity"])),
                        Decimal(str(o["triggerPrice"])))
            for o in algo_rows
        ]  # fmt: skip
        return out

    async def positions(self) -> dict[str, BrokerPosition]:
        rows = await self._request("GET", "/fapi/v2/positionRisk")
        return {
            r["symbol"]: BrokerPosition(
                r["symbol"], Decimal(r["positionAmt"]), Decimal(r["entryPrice"]),
                Decimal(r["markPrice"]) if r.get("markPrice") else None,
                Decimal(r["unRealizedProfit"]) if r.get("unRealizedProfit") else None,
            )
            for r in rows if Decimal(r["positionAmt"]) != ZERO
        }  # fmt: skip

    async def equity(self) -> Decimal:
        acct = await self._request("GET", "/fapi/v2/account")
        return Decimal(str(acct["totalMarginBalance"]))

    # ---- user data stream --------------------------------------------------------------

    async def run_user_stream(self, on_reconnect: Callable[[], Awaitable[Any]]) -> None:
        """Stream order updates forever; call ``on_reconnect`` (reconcile) after each (re)connect."""
        backoff = 1.0
        while True:
            try:
                key = (await self._request("POST", "/fapi/v1/listenKey", signed=False))["listenKey"]
                async with websockets.connect(f"{self.ws}/{key}") as ws:
                    backoff = 1.0
                    await on_reconnect()
                    keep = asyncio.create_task(self._keepalive(ws))
                    try:
                        async for raw in ws:
                            await self._on_stream(json.loads(raw))
                    finally:
                        keep.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await keep
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any failure: reconnect
                log.warning("user stream error %s; reconnecting in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _keepalive(self, ws: Any) -> None:
        failures = 0
        while True:
            await asyncio.sleep(self._keepalive_s if failures == 0 else 15.0)
            try:
                await self._request("PUT", "/fapi/v1/listenKey", signed=False)
                failures = 0
            except BinanceError as exc:
                log.warning("listenKey keepalive failed (%s); forcing reconnect", exc)
                await ws.close()
                return
            except Exception as exc:  # noqa: BLE001 - retry transient network blips
                failures += 1
                log.warning("listenKey keepalive error (%d/3): %s", failures, exc)
                if failures >= 3:
                    await ws.close()
                    return

    async def _on_stream(self, msg: dict[str, Any]) -> None:
        event = msg.get("e")
        if event == "ORDER_TRADE_UPDATE":
            update = parse_order_trade_update(msg)
            if update is not None:
                await self._emit(update)
        elif event == "listenKeyExpired":
            raise RuntimeError("listen key expired")
        elif event in ("ALGO_UPDATE", "CONDITIONAL_ORDER_TRIGGER_REJECT"):
            # Field layout not yet verified against the live exchange: log it, and let
            # reconciliation re-place any stop that disappeared.
            log.warning("algo event %s: %s", event, msg)
