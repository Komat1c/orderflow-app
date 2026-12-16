"""Paper broker: simulated fills driven by the real trade stream.

Fill model (deliberately conservative)
--------------------------------------
* MARKET: fills at the *next* trade price, plus ``slippage_ticks`` against us; taker fee.
* STOP_MARKET (sell stop for a long): triggers when a trade prints at or below the trigger,
  fills at that trade price minus slippage; taker fee. (Live stops trigger on mark price;
  trade price is a close, slightly pessimistic proxy.)
* LIMIT: fills only when price trades *through* the limit by ``limit_fill_through_ticks``,
  since merely touching it says nothing about our place in the queue. Fills at the limit
  price; maker fee.
* ``partial_fill_ratio`` < 1 fills that share of the remaining quantity per trade (at
  least one lot), to exercise partial-fill handling.
* Orders below one lot or the minimum notional are rejected, as the exchange would.

State (balance, positions, resting orders) lives in memory; :meth:`snapshot` and
:meth:`restore` let the owner persist it, so an app restart does not wipe a simulated
account (``changes`` counts mutations, to know when to save).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from orderflow.core.config import PaperSettings
from orderflow.core.models import ZERO, Instrument, Side, Trade
from orderflow.execution.broker import Broker
from orderflow.execution.models import (
    BrokerOrder,
    BrokerPosition,
    ClosedPosition,
    OrderKind,
    OrderRequest,
    OrderRole,
    OrderStatus,
    OrderUpdate,
)
from orderflow.execution.risk import floor_to_lot


@dataclass
class _Live:
    req: OrderRequest
    filled: Decimal = ZERO
    notional: Decimal = ZERO
    triggered: bool = False


@dataclass
class _Pos:
    qty: Decimal = ZERO
    entry: Decimal = ZERO


class PaperBroker(Broker):
    def __init__(
        self, instruments: dict[str, Instrument], cfg: PaperSettings, starting_balance: Decimal
    ) -> None:
        super().__init__()
        self._inst = instruments
        self._cfg = cfg
        self.balance = starting_balance  # realised: starting + realised P&L - fees
        self._orders: dict[str, _Live] = {}
        self._pos: dict[str, _Pos] = {}
        self._last: dict[str, Decimal] = {}
        # test hook: return a reason to reject an order (simulates exchange rejections)
        self.reject_if: Callable[[OrderRequest], str | None] | None = None
        self.changes = 0  # bumped on every state change (orders, fills, positions)

    # ---- persistence -------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """JSON-able state: balance, open positions, resting orders, last prices."""
        return {
            "balance": str(self.balance),
            "positions": {s: [str(p.qty), str(p.entry)] for s, p in self._pos.items() if p.qty},
            "orders": [
                {
                    "client_id": o.req.client_id,
                    "trade_id": o.req.trade_id,
                    "symbol": o.req.symbol,
                    "side": o.req.side.value,
                    "kind": o.req.kind.value,
                    "role": o.req.role.value,
                    "qty": str(o.req.qty),
                    "price": None if o.req.price is None else str(o.req.price),
                    "trigger": None if o.req.trigger is None else str(o.req.trigger),
                    "reduce_only": o.req.reduce_only,
                    "post_only": o.req.post_only,
                    "filled": str(o.filled),
                    "notional": str(o.notional),
                    "triggered": o.triggered,
                }
                for o in self._orders.values()
            ],
            "last": {s: str(px) for s, px in self._last.items()},
        }

    def restore(self, snap: dict[str, Any]) -> None:
        self.balance = Decimal(snap["balance"])
        self._pos = {s: _Pos(Decimal(q), Decimal(e)) for s, (q, e) in snap["positions"].items()}
        self._orders = {}
        for o in snap.get("orders", []):
            req = OrderRequest(
                o["client_id"], o["trade_id"], o["symbol"], Side(o["side"]), OrderKind(o["kind"]),
                OrderRole(o["role"]), Decimal(o["qty"]),
                None if o["price"] is None else Decimal(o["price"]),
                None if o["trigger"] is None else Decimal(o["trigger"]),
                bool(o["reduce_only"]), bool(o["post_only"]),
            )  # fmt: skip
            self._orders[req.client_id] = _Live(
                req, Decimal(o["filled"]), Decimal(o["notional"]), bool(o["triggered"])
            )
        self._last = {s: Decimal(px) for s, px in snap.get("last", {}).items()}

    def restore_from_trades(self, trades: list[Any], balance: Decimal) -> None:
        """Rebuild positions and resting orders from the engine's active trades (for state
        saved before snapshots existed)."""
        self.balance = balance
        for t in trades:
            if t.open_qty and t.avg_entry is not None:
                p = self._pos.setdefault(t.symbol, _Pos())
                self._apply(p, t.open_qty, t.avg_entry)
            for st in t.open_orders():
                self._orders[st.request.client_id] = _Live(st.request, st.cum_filled)

    # ---- broker interface ------------------------------------------------------------

    async def place(self, req: OrderRequest) -> None:
        inst = self._inst[req.symbol]
        ref = req.price or req.trigger or self._last.get(req.symbol)
        reason = None
        if self.reject_if is not None and (hooked := self.reject_if(req)):
            reason = hooked
        elif req.qty < inst.lot_size or floor_to_lot(req.qty, inst.lot_size) != req.qty:
            reason = f"quantity {req.qty} not a multiple of lot {inst.lot_size}"
        elif ref is not None and req.qty * ref < inst.min_notional and not req.reduce_only:
            reason = f"notional below minimum {inst.min_notional}"
        if reason:
            await self._emit(
                OrderUpdate(req.client_id, req.symbol, OrderStatus.REJECTED, reason=reason)
            )
            return
        self._orders[req.client_id] = _Live(req)
        self.changes += 1
        await self._emit(OrderUpdate(req.client_id, req.symbol, OrderStatus.NEW))

    async def cancel(self, req: OrderRequest) -> None:
        live = self._orders.pop(req.client_id, None)
        if live is None:
            return
        self.changes += 1
        await self._emit(
            OrderUpdate(req.client_id, req.symbol, OrderStatus.CANCELED, cum_filled=live.filled)
        )

    async def open_orders(self) -> list[BrokerOrder]:
        return [
            BrokerOrder(
                o.req.client_id,
                o.req.symbol,
                o.req.kind,
                o.req.side,
                o.req.qty - o.filled,
                o.req.price or o.req.trigger,
            )
            for o in self._orders.values()
        ]

    async def positions(self) -> dict[str, BrokerPosition]:
        out = {}
        for s, p in self._pos.items():
            if p.qty:
                mark = self._last.get(s)
                upnl = p.qty * (mark - p.entry) if mark is not None else None
                out[s] = BrokerPosition(s, p.qty, p.entry, mark, upnl)
        return out

    async def closed_positions(
        self, since: datetime, until: datetime, our_prefix: str
    ) -> list[ClosedPosition] | None:
        return []  # a paper account only ever holds the bot's own simulated trades

    async def equity(self) -> Decimal:
        unreal = sum(
            (p.qty * (self._last.get(s, p.entry) - p.entry) for s, p in self._pos.items()), ZERO
        )
        return self.balance + unreal

    # ---- simulation --------------------------------------------------------------------

    async def on_trade(self, trade: Trade) -> None:
        symbol = trade.instrument_key.split(":", 1)[1]
        self._last[symbol] = trade.price
        inst = self._inst.get(symbol)
        if inst is None:
            return
        tick = inst.tick_size
        slip = tick * self._cfg.slippage_ticks
        through = tick * self._cfg.limit_fill_through_ticks
        for cid in list(self._orders):
            live = self._orders.get(cid)
            if live is None or live.req.symbol != symbol:
                continue
            r = live.req
            buy = r.side is Side.BUY
            if r.kind is OrderKind.MARKET:
                price, maker = (trade.price + slip if buy else trade.price - slip), False
            elif r.kind is OrderKind.STOP_MARKET:
                assert r.trigger is not None
                hit = trade.price >= r.trigger if buy else trade.price <= r.trigger
                if not (hit or live.triggered):
                    continue
                live.triggered = True
                price, maker = (trade.price + slip if buy else trade.price - slip), False
            else:
                assert r.price is not None
                crossed = (
                    trade.price <= r.price - through if buy else trade.price >= r.price + through
                )
                if not crossed:
                    continue
                price, maker = r.price, True
            await self._fill(live, price, maker, inst, trade)

    async def _fill(
        self, live: _Live, price: Decimal, maker: bool, inst: Instrument, trade: Trade
    ) -> None:
        r = live.req
        remaining = r.qty - live.filled
        qty = remaining
        if self._cfg.partial_fill_ratio < 1:
            part = floor_to_lot(
                remaining * Decimal(str(self._cfg.partial_fill_ratio)), inst.lot_size
            )
            qty = max(part, inst.lot_size) if part < remaining else remaining
            qty = min(qty, remaining)
        pos = self._pos.setdefault(r.symbol, _Pos())
        signed = qty if r.side is Side.BUY else -qty
        if r.reduce_only:
            if pos.qty == 0 or (pos.qty > 0) == (signed > 0):
                self._orders.pop(r.client_id, None)
                self.changes += 1
                await self._emit(
                    OrderUpdate(
                        r.client_id,
                        r.symbol,
                        OrderStatus.EXPIRED,
                        cum_filled=live.filled,
                        reason="reduce-only order would increase position",
                    )
                )
                return
            if abs(signed) > abs(pos.qty):
                signed = -pos.qty
                qty = abs(signed)
        rate = self._cfg.maker_fee_rate if maker else self._cfg.taker_fee_rate
        fee = qty * price * Decimal(str(rate))
        self.changes += 1
        self._apply(pos, signed, price)
        self.balance -= fee
        live.filled += qty
        live.notional += qty * price
        done = live.filled >= r.qty or (r.reduce_only and pos.qty == 0)
        status = OrderStatus.FILLED if done else OrderStatus.PARTIALLY_FILLED
        if done:
            self._orders.pop(r.client_id, None)
        await self._emit(
            OrderUpdate(
                r.client_id,
                r.symbol,
                status,
                live.filled,
                live.notional / live.filled,
                qty,
                price,
                fee,
                trade.ts,
            )
        )

    def _apply(self, pos: _Pos, signed: Decimal, price: Decimal) -> None:
        if pos.qty == 0 or (pos.qty > 0) == (signed > 0):
            total = pos.qty + signed
            pos.entry = (pos.entry * pos.qty + price * signed) / total
            pos.qty = total
            return
        closing = min(abs(signed), abs(pos.qty))
        direction = Decimal(1) if pos.qty > 0 else Decimal(-1)
        self.balance += closing * (price - pos.entry) * direction
        pos.qty += signed
        if pos.qty == 0:
            pos.entry = ZERO
        elif (pos.qty > 0) != (direction > 0):  # flipped through zero
            pos.entry = price

    def force_position(self, symbol: str, qty: Decimal, entry: Decimal) -> None:
        """Test hook: simulate a position appearing or changing outside the engine."""
        self._pos[symbol] = _Pos(qty, entry)

    def drop_order(self, client_id: str) -> None:
        """Test hook: simulate an order vanishing on the exchange without an update."""
        self._orders.pop(client_id, None)
