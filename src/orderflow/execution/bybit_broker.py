"""Live broker for Bybit USDT perpetuals (v5 API; testnet by default).

REST (signed: ``X-BAPI-SIGN = HMAC_SHA256(secret, timestamp + apiKey + recvWindow + payload)``
where payload is the query string for GET and the raw JSON body for POST):
* ``POST /v5/order/create``  market / limit orders, and stops as *conditional* market
  orders: ``triggerPrice`` + ``triggerDirection`` (2 = trigger when price falls, for a
  long's stop) + ``triggerBy`` (mark price by default), ``reduceOnly=true``.
* ``POST /v5/order/cancel``, ``GET /v5/order/realtime`` (open orders, including
  untriggered conditional ones), ``GET /v5/position/list``, ``GET /v5/account/wallet-balance``.
* Orders carry our id as ``orderLinkId`` and ``positionIdx=0`` (one-way mode).

Unlike Binance, a triggered Bybit stop keeps its ``orderLinkId``, so stop fills are
attributed exactly.

Private stream (``/v5/private``): ``auth`` with ``HMAC(secret, "GET/realtime" + expires)``,
then topics ``order`` (status changes) and ``execution`` (each fill, with price and fee).
Fees are taken from ``execution`` only, so they are never counted twice.

Status: written against Bybit's published v5 docs, tested against a mocked exchange,
**not yet run against Bybit**. Run it on the testnet first.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx
import websockets

from orderflow.core.config import LIVE_ENV_FLAG, LIVE_ENV_VALUE, Mode, Settings
from orderflow.core.models import ZERO, Side, Venue, ms_to_utc
from orderflow.execution.binance_broker import fmt
from orderflow.execution.broker import Broker
from orderflow.execution.models import (
    BrokerOrder,
    BrokerPosition,
    ClosedPosition,
    OrderKind,
    OrderRequest,
    OrderStatus,
    OrderUpdate,
)

log = logging.getLogger(__name__)

CLOSED_PNL_WINDOW = timedelta(days=7)  # Bybit's maximum startTime..endTime span
_ALLOWED_ENDPOINTS: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/v5/position/list"),
    ("GET", "/v5/position/closed-pnl"),
    ("POST", "/v5/position/trading-stop"),
    ("POST", "/v5/order/create"),
    ("POST", "/v5/order/cancel"),
    ("POST", "/v5/order/amend"),
    ("GET", "/v5/order/realtime"),
    ("GET", "/v5/order/history"),
    ("GET", "/v5/execution/list"),
    ("GET", "/v5/account/wallet-balance"),
})


def is_allowed_endpoint(method: str, path: str) -> bool:
    """Permit only order, position-stop, and read endpoints (never withdrawals/transfers)."""
    m = method.upper()
    clean = path.split("?", 1)[0]
    if (m, clean) in _ALLOWED_ENDPOINTS:
        return True
    return m == "GET" and clean.startswith("/v5/market/")

PAGE_LIMIT = 100  # Bybit's maximum page size


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)

_STATUS = {
    "New": OrderStatus.NEW,
    "Untriggered": OrderStatus.NEW,
    "Triggered": OrderStatus.NEW,
    "PartiallyFilled": OrderStatus.PARTIALLY_FILLED,
    "Filled": OrderStatus.FILLED,
    "Cancelled": OrderStatus.CANCELED,
    "PartiallyFilledCanceled": OrderStatus.CANCELED,
    "Deactivated": OrderStatus.CANCELED,
    "Rejected": OrderStatus.REJECTED,
}
_ORDER_GONE = {110001, 110008, 110010}  # not exists / already filled / already cancelled


class BybitError(Exception):
    def __init__(self, code: int, msg: str) -> None:
        super().__init__(f"retCode {code}: {msg}")
        self.code = code
        self.msg = msg


def sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def parse_order_message(o: dict[str, Any]) -> OrderUpdate | None:
    """``order`` topic item -> status update (no fill price or fee: see ``execution``)."""
    cid = o.get("orderLinkId") or ""
    status = _STATUS.get(o.get("orderStatus", ""))
    if not cid or status is None:
        return None
    avg = Decimal(str(o.get("avgPrice") or "0"))
    return OrderUpdate(
        client_id=cid, symbol=o["symbol"], status=status,
        cum_filled=Decimal(str(o.get("cumExecQty") or "0")),
        avg_price=avg if avg > ZERO else None,
        ts=ms_to_utc(int(o.get("updatedTime") or time.time() * 1000)),
        reason=o.get("rejectReason") if status is OrderStatus.REJECTED else None,
    )  # fmt: skip


def parse_execution(e: dict[str, Any]) -> OrderUpdate | None:
    """``execution`` topic item (one fill) -> update with fill price and fee."""
    cid = e.get("orderLinkId") or ""
    if not cid or e.get("execType", "Trade") != "Trade":
        return None
    qty = Decimal(str(e["execQty"]))
    leaves = Decimal(str(e.get("leavesQty") or "0"))
    order_qty = Decimal(str(e.get("orderQty") or qty))
    return OrderUpdate(
        client_id=cid, symbol=e["symbol"],
        status=OrderStatus.FILLED if leaves == ZERO else OrderStatus.PARTIALLY_FILLED,
        cum_filled=order_qty - leaves, avg_price=None,
        last_fill_qty=qty, last_fill_price=Decimal(str(e["execPrice"])),
        fee=Decimal(str(e.get("execFee") or "0")),
        ts=ms_to_utc(int(e.get("execTime") or time.time() * 1000)),
    )  # fmt: skip


class BybitBroker(Broker):
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        super().__init__()
        if settings.app.mode is not Mode.LIVE:
            raise RuntimeError("BybitBroker requires app.mode = live")
        if os.environ.get(LIVE_ENV_FLAG) != LIVE_ENV_VALUE:
            raise RuntimeError(f"live trading needs {LIVE_ENV_FLAG}={LIVE_ENV_VALUE}")
        self._cfg = settings.execution.bybit
        self._key, self._secret = self._cfg.credentials()
        self.rest = (
            "https://api-demo.bybit.com"
            if self._cfg.use_demo_trading
            else (
                self._cfg.testnet_rest_base_url
                if self._cfg.use_testnet
                else self._cfg.rest_base_url
            )
        )
        self.ws = (
            "wss://stream-demo.bybit.com/v5/private"
            if self._cfg.use_demo_trading
            else (
                self._cfg.testnet_private_ws_url
                if self._cfg.use_testnet
                else self._cfg.private_ws_url
            )
        )
        self._settle = settings.screener.quote_coin
        bybit_syms = settings.symbols_for(Venue.BYBIT_LINEAR)
        self._probe_symbol = bybit_syms[0] if bybit_syms else f"BTC{self._settle}"
        self._http = client or httpx.AsyncClient(base_url=self.rest, timeout=10.0)
        # exchange orderId -> its orderLinkId ('' = none; None = order no longer retrievable)
        self._link_ids: dict[str, str | None] = {}
        env_label = "DEMO TRADING" if self._cfg.use_demo_trading else ("TESTNET" if self._cfg.use_testnet else "PRODUCTION")
        # Real money is worth a warning in the error list; demo/testnet is just information.
        level = logging.INFO if self._cfg.use_demo_trading or self._cfg.use_testnet else logging.WARNING
        log.log(level, "LIVE Bybit broker on %s", env_label)

    # ---- HTTP -------------------------------------------------------------------------

    async def _request(self, method: str, path: str, params: dict[str, Any]) -> Any:
        if not is_allowed_endpoint(method, path):
            raise PermissionError(f"Bybit endpoint blocked by policy: {method} {path}")
        ts = str(int(time.time() * 1000))
        recv = str(self._cfg.recv_window_ms)
        if method == "GET":
            payload = urlencode(params)
            url, body = (f"{path}?{payload}" if payload else path), None
        else:
            payload = json.dumps(params, separators=(",", ":"))
            url, body = path, payload
        headers = {
            "X-BAPI-API-KEY": self._key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": recv,
            "X-BAPI-SIGN": sign(self._secret, ts + self._key + recv + payload),
            "Content-Type": "application/json",
        }  # fmt: skip
        resp = await self._http.request(method, url, content=body, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        if data.get("retCode", 0) != 0:
            raise BybitError(int(data.get("retCode")), str(data.get("retMsg")))
        return data.get("result", {})

    async def check_account(self) -> None:
        """Refuse hedge mode (positionIdx 1/2): the engine assumes one-way positions."""
        res = await self._request(
            "GET", "/v5/position/list", {"category": "linear", "settleCoin": self._settle}
        )
        rows = res.get("list", [])
        if not rows:
            # Bybit omits zero-size positions for settleCoin queries; probe one concrete symbol.
            res = await self._request(
                "GET", "/v5/position/list", {"category": "linear", "symbol": self._probe_symbol}
            )
            rows = res.get("list", [])
        if any(int(p.get("positionIdx", 0)) in (1, 2) for p in rows):
            raise RuntimeError("Bybit account is in hedge mode; switch USDT perps to one-way mode")

    # ---- broker interface --------------------------------------------------------------

    async def place(self, req: OrderRequest) -> None:
        params: dict[str, Any] = {
            "category": "linear", "symbol": req.symbol,
            "side": "Buy" if req.side is Side.BUY else "Sell",
            "qty": fmt(req.qty), "orderLinkId": req.client_id, "positionIdx": 0,
        }  # fmt: skip
        if req.reduce_only:
            params["reduceOnly"] = True
        if req.kind is OrderKind.MARKET:
            params["orderType"] = "Market"
        elif req.kind is OrderKind.LIMIT:
            assert req.price is not None
            tif = "PostOnly" if req.post_only and not req.reduce_only else "GTC"
            params.update({"orderType": "Limit", "price": fmt(req.price), "timeInForce": tif})
        else:
            assert req.trigger is not None
            params.update({
                "orderType": "Market", "triggerPrice": fmt(req.trigger),
                "triggerDirection": 2 if req.side is Side.SELL else 1,
                "triggerBy": self._cfg.trigger_by, "reduceOnly": True,
            })  # fmt: skip
        try:
            await self._request("POST", "/v5/order/create", params)
        except BybitError as exc:
            await self._emit(
                OrderUpdate(
                    req.client_id, req.symbol, OrderStatus.REJECTED, reason=f"{exc.code}: {exc.msg}"
                )
            )
            return
        except httpx.HTTPError as exc:
            log.error("place %s: network error %s; reconciliation will resolve", req.client_id, exc)
            return
        await self._emit(OrderUpdate(req.client_id, req.symbol, OrderStatus.NEW))

    async def cancel(self, req: OrderRequest) -> None:
        try:
            await self._request("POST", "/v5/order/cancel", {
                "category": "linear", "symbol": req.symbol, "orderLinkId": req.client_id,
            })  # fmt: skip
        except BybitError as exc:
            if exc.code not in _ORDER_GONE:
                raise
            log.info("cancel %s: already gone (%s)", req.client_id, exc.msg)
        await self._emit(OrderUpdate(req.client_id, req.symbol, OrderStatus.CANCELED))

    async def open_orders(self) -> list[BrokerOrder]:
        seen: dict[str, BrokerOrder] = {}
        for extra in ({}, {"orderFilter": "StopOrder"}):
            cursor = ""
            while True:
                params = {"category": "linear", "settleCoin": self._settle, "limit": 50, **extra}
                if cursor:
                    params["cursor"] = cursor
                res = await self._request("GET", "/v5/order/realtime", params)
                for o in res.get("list", []):
                    cid = o.get("orderLinkId") or ""
                    if not cid or cid in seen:
                        continue
                    trig = Decimal(str(o.get("triggerPrice") or "0"))
                    kind = (
                        OrderKind.STOP_MARKET
                        if trig > ZERO and o.get("orderStatus") == "Untriggered"
                        else OrderKind.LIMIT
                        if o.get("orderType") == "Limit"
                        else OrderKind.MARKET
                    )
                    price = (
                        trig
                        if kind is OrderKind.STOP_MARKET
                        else Decimal(str(o.get("price") or "0"))
                    )
                    seen[cid] = BrokerOrder(
                        cid,
                        o["symbol"],
                        kind,
                        Side.BUY if o["side"] == "Buy" else Side.SELL,
                        Decimal(str(o["qty"])) - Decimal(str(o.get("cumExecQty") or "0")),
                        price if price > ZERO else None,
                    )
                cursor = res.get("nextPageCursor") or ""
                if not cursor:
                    break
        return list(seen.values())

    async def positions(self) -> dict[str, BrokerPosition]:
        res = await self._request(
            "GET", "/v5/position/list", {"category": "linear", "settleCoin": self._settle}
        )
        out = {}
        for p in res.get("list", []):
            size = Decimal(str(p.get("size") or "0"))
            if size == ZERO:
                continue
            signed = size if p.get("side") == "Buy" else -size
            out[p["symbol"]] = BrokerPosition(
                p["symbol"],
                signed,
                Decimal(str(p.get("avgPrice") or "0")),
                _dec_or_none(p.get("markPrice")),
                _dec_or_none(p.get("unrealisedPnl")),
            )
        return out

    async def closed_positions(
        self, since: datetime, until: datetime, our_prefix: str
    ) -> list[ClosedPosition] | None:
        """Closed-P&L records (7-day windows, paged), each attributed via its closing order's
        ``orderLinkId`` (looked up once per order and cached: orders never change owner)."""
        out: list[ClosedPosition] = []
        start = since
        while start < until:
            end = min(start + CLOSED_PNL_WINDOW, until)
            cursor = ""
            while True:
                params: dict[str, Any] = {
                    "category": "linear", "startTime": _ms(start), "endTime": _ms(end),
                    "limit": PAGE_LIMIT,
                }  # fmt: skip
                if cursor:
                    params["cursor"] = cursor
                res = await self._request("GET", "/v5/position/closed-pnl", params)
                for r in res.get("list", []):
                    rec = await self._closed_record(r, our_prefix)
                    if rec is not None:
                        out.append(rec)
                cursor = res.get("nextPageCursor") or ""
                if not cursor or not res.get("list"):
                    break
            start = end
        return sorted(out, key=lambda c: c.closed_ts, reverse=True)

    async def _closed_record(self, r: dict[str, Any], our_prefix: str) -> ClosedPosition | None:
        try:
            oid = str(r.get("orderId") or "")
            if oid not in self._link_ids:
                ex = await self._request(
                    "GET", "/v5/execution/list", {"category": "linear", "orderId": oid, "limit": 1}
                )
                rows = ex.get("list", [])
                # Demo accounts keep orders for 7 days: an old order may be gone (None).
                self._link_ids[oid] = str(rows[0].get("orderLinkId") or "") if rows else None
            link = self._link_ids[oid]
            closing = r.get("side")  # side of the closing order: Sell closes a long
            return ClosedPosition(
                symbol=str(r["symbol"]),
                side="long" if closing == "Sell" else "short",
                qty=Decimal(str(r.get("closedSize") or r.get("qty") or "0")),
                entry_price=Decimal(str(r.get("avgEntryPrice") or "0")),
                exit_price=Decimal(str(r.get("avgExitPrice") or "0")),
                pnl=Decimal(str(r.get("closedPnl") or "0")),
                closed_ts=ms_to_utc(int(r.get("updatedTime") or r.get("createdTime") or 0)),
                ours=None if link is None else link.startswith(f"{our_prefix}-"),
            )
        except (KeyError, ValueError, ArithmeticError) as exc:
            log.warning("skipping malformed closed-pnl record %s: %s", r, exc)
            return None

    async def fetch_closed_pnl(
        self,
        symbol: str,
        since: datetime,
        order_link_ids: set[str] | None = None,
        delays: tuple[float, ...] = (0.0, 0.6, 1.4),
    ) -> ClosedPosition | None:
        """Retry /v5/position/closed-pnl to absorb Bybit's 300-1500 ms settlement lag."""
        start_ms = _ms(since)
        for idx, delay in enumerate(delays):
            if delay > 0:
                await asyncio.sleep(delay)
            res = await self._request(
                "GET",
                "/v5/position/closed-pnl",
                {"category": "linear", "symbol": symbol, "startTime": start_ms, "limit": 20},
            )
            rows = res.get("list", [])
            if not rows:
                continue
            fallback: ClosedPosition | None = None
            for r in rows:
                rec = await self._closed_record(r, "")
                if rec is None:
                    continue
                if fallback is None:
                    fallback = rec
                oid = str(r.get("orderId") or "")
                link = self._link_ids.get(oid)
                if order_link_ids and link and link in order_link_ids:
                    return rec
            if fallback is not None and (not order_link_ids or idx == len(delays) - 1):
                return fallback
        return None

    async def equity(self) -> Decimal:
        res = await self._request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        rows = res.get("list", [])
        return Decimal(str(rows[0].get("totalEquity") or "0")) if rows else ZERO

    # ---- private stream ----------------------------------------------------------------

    def auth_message(self, now_ms: int | None = None) -> dict[str, Any]:
        expires = (now_ms or int(time.time() * 1000)) + 10_000
        return {
            "op": "auth",
            "args": [self._key, expires, sign(self._secret, f"GET/realtime{expires}")],
        }

    async def run_user_stream(self, on_reconnect: Callable[[], Awaitable[Any]]) -> None:
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(self.ws) as ws:
                    await ws.send(json.dumps(self.auth_message()))
                    reply = json.loads(await ws.recv())
                    if not reply.get("success"):
                        raise RuntimeError(f"Bybit private auth failed: {reply}")
                    await ws.send(json.dumps({"op": "subscribe", "args": ["order", "execution"]}))
                    backoff = 1.0
                    await on_reconnect()
                    pinger = asyncio.create_task(self._ping(ws))
                    try:
                        async for raw in ws:
                            await self.on_stream(json.loads(raw))
                    finally:
                        pinger.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on anything
                log.warning("Bybit private stream error %s; reconnecting in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _ping(self, ws: Any) -> None:
        while True:
            await asyncio.sleep(self._cfg.ping_interval_s)
            await ws.send(json.dumps({"op": "ping"}))

    async def on_stream(self, msg: dict[str, Any]) -> None:
        topic = msg.get("topic")
        if topic == "execution":
            for e in msg.get("data", []):
                if (u := parse_execution(e)) is not None:
                    await self._emit(u)
        elif topic == "order":
            for o in msg.get("data", []):
                if (u := parse_order_message(o)) is not None:
                    await self._emit(u)


def _dec_or_none(v: object) -> Decimal | None:
    """Optional numeric field from the exchange (empty string or missing = None)."""
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except ArithmeticError:
        return None
