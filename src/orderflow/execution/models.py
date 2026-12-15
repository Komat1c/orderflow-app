"""Order and trade models shared by the engine, brokers and store."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from orderflow.core.models import ZERO, Side


class OrderKind(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP_MARKET = "stop_market"  # routed to Binance's algo-order API in live mode


class OrderRole(str, Enum):
    ENTRY = "entry"
    STOP = "stop"
    TARGET = "target"
    FLATTEN = "flatten"


class OrderStatus(str, Enum):
    PENDING_NEW = "pending_new"  # sent, not yet acknowledged
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"

    @property
    def terminal(self) -> bool:
        return self in (
            OrderStatus.FILLED,
            OrderStatus.CANCELED,
            OrderStatus.REJECTED,
            OrderStatus.EXPIRED,
        )


@dataclass(frozen=True)
class OrderRequest:
    client_id: str
    trade_id: str
    symbol: str
    side: Side
    kind: OrderKind
    role: OrderRole
    qty: Decimal
    price: Decimal | None = None  # LIMIT
    trigger: Decimal | None = None  # STOP_MARKET
    reduce_only: bool = False
    post_only: bool = False


@dataclass(frozen=True)
class OrderUpdate:
    """Broker -> engine. Quantities are cumulative for the order."""

    client_id: str
    symbol: str
    status: OrderStatus
    cum_filled: Decimal = ZERO
    avg_price: Decimal | None = None
    last_fill_qty: Decimal = ZERO
    last_fill_price: Decimal | None = None
    fee: Decimal = ZERO  # fee for this update's fill, quote currency
    ts: datetime | None = None
    reason: str | None = None


@dataclass
class OrderState:
    request: OrderRequest
    status: OrderStatus = OrderStatus.PENDING_NEW
    cum_filled: Decimal = ZERO
    avg_price: Decimal | None = None
    fees: Decimal = ZERO
    reason: str | None = None

    @property
    def open(self) -> bool:
        return not self.status.terminal

    @property
    def remaining(self) -> Decimal:
        return self.request.qty - self.cum_filled


@dataclass(frozen=True)
class BrokerOrder:
    """An open order as the broker reports it (used by reconciliation)."""

    client_id: str
    symbol: str
    kind: OrderKind
    side: Side
    qty: Decimal
    price: Decimal | None


@dataclass(frozen=True)
class BrokerPosition:
    symbol: str
    qty: Decimal  # signed: + long, - short
    entry_price: Decimal
    mark_price: Decimal | None = None  # display only (as reported by the exchange)
    unrealized_pnl: Decimal | None = None


@dataclass(frozen=True)
class ClosedPosition:
    """A position closed on the exchange (one record per closing order), for display."""

    symbol: str
    side: str  # side of the closed position: "long" | "short"
    qty: Decimal
    entry_price: Decimal
    exit_price: Decimal
    pnl: Decimal  # as reported by the exchange, after fees
    closed_ts: datetime
    ours: bool | None  # closed by one of the bot's orders; None = the exchange can't say


class TradeState(str, Enum):
    PENDING_ENTRY = "pending_entry"
    OPEN = "open"
    CLOSED = "closed"
    FAILED = "failed"  # entry never filled


@dataclass
class PlannedTarget:
    price: Decimal
    allocation: float
    label: str
    filled: bool = False


@dataclass
class ManagedTrade:
    trade_id: str
    symbol: str
    side: Side  # BUY = long
    created_ts: datetime
    planned_qty: Decimal
    entry_ref: Decimal
    stop_price: Decimal
    targets: list[PlannedTarget]
    risk_per_unit: Decimal
    score: float
    state: TradeState = TradeState.PENDING_ENTRY
    filled_qty: Decimal = ZERO  # entry quantity filled
    avg_entry: Decimal | None = None
    open_qty: Decimal = ZERO
    realized_pnl: Decimal = ZERO  # before fees
    fees: Decimal = ZERO
    orders: dict[str, OrderState] = field(default_factory=dict)
    seq: int = 0
    breakeven: bool = False
    exit_reason: str | None = None
    closed_ts: datetime | None = None
    events: list[str] = field(default_factory=list)
    strategy: str = "standard"

    def next_id(self, prefix: str, role: OrderRole) -> str:
        self.seq += 1
        return f"{prefix}-{self.trade_id}-{role.value[0]}{self.seq}"

    def open_orders(self, role: OrderRole | None = None) -> list[OrderState]:
        return [
            o for o in self.orders.values() if o.open and (role is None or o.request.role is role)
        ]

    @property
    def active(self) -> bool:
        return self.state in (TradeState.PENDING_ENTRY, TradeState.OPEN)

    @property
    def net_pnl(self) -> Decimal:
        return self.realized_pnl - self.fees

    def log(self, ts: datetime, msg: str) -> None:
        self.events.append(f"{ts.isoformat()} {msg}")

    # ---- persistence -------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        def order(o: OrderState) -> dict[str, Any]:
            r = o.request
            return {
                "client_id": r.client_id,
                "trade_id": r.trade_id,
                "symbol": r.symbol,
                "side": r.side.value,
                "kind": r.kind.value,
                "role": r.role.value,
                "qty": str(r.qty),
                "price": _s(r.price),
                "trigger": _s(r.trigger),
                "reduce_only": r.reduce_only,
                "post_only": r.post_only,
                "status": o.status.value,
                "cum_filled": str(o.cum_filled),
                "avg_price": _s(o.avg_price),
                "fees": str(o.fees),
                "reason": o.reason,
            }

        return {
            "trade_id": self.trade_id, "symbol": self.symbol, "side": self.side.value,
            "created_ts": self.created_ts.isoformat(), "planned_qty": str(self.planned_qty),
            "entry_ref": str(self.entry_ref), "stop_price": str(self.stop_price),
            "targets": [{"price": str(t.price), "allocation": t.allocation, "label": t.label,
                         "filled": t.filled} for t in self.targets],
            "risk_per_unit": str(self.risk_per_unit), "score": self.score,
            "state": self.state.value, "filled_qty": str(self.filled_qty),
            "avg_entry": _s(self.avg_entry), "open_qty": str(self.open_qty),
            "realized_pnl": str(self.realized_pnl), "fees": str(self.fees),
            "orders": [order(o) for o in self.orders.values()], "seq": self.seq,
            "breakeven": self.breakeven, "exit_reason": self.exit_reason,
            "closed_ts": self.closed_ts.isoformat() if self.closed_ts else None,
            "events": self.events,
            "strategy": self.strategy,
        }  # fmt: skip

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ManagedTrade:
        t = cls(
            trade_id=d["trade_id"], symbol=d["symbol"], side=Side(d["side"]),
            created_ts=datetime.fromisoformat(d["created_ts"]),
            planned_qty=Decimal(d["planned_qty"]), entry_ref=Decimal(d["entry_ref"]),
            stop_price=Decimal(d["stop_price"]),
            targets=[PlannedTarget(Decimal(x["price"]), x["allocation"], x["label"], x["filled"])
                     for x in d["targets"]],
            risk_per_unit=Decimal(d["risk_per_unit"]), score=d["score"],
            state=TradeState(d["state"]), filled_qty=Decimal(d["filled_qty"]),
            avg_entry=_d(d["avg_entry"]), open_qty=Decimal(d["open_qty"]),
            realized_pnl=Decimal(d["realized_pnl"]), fees=Decimal(d["fees"]), seq=d["seq"],
            breakeven=d["breakeven"], exit_reason=d["exit_reason"],
            closed_ts=datetime.fromisoformat(d["closed_ts"]) if d["closed_ts"] else None,
            events=list(d["events"]),
            strategy=str(d.get("strategy") or "standard"),
        )  # fmt: skip
        for o in d["orders"]:
            req = OrderRequest(
                o["client_id"],
                o["trade_id"],
                o["symbol"],
                Side(o["side"]),
                OrderKind(o["kind"]),
                OrderRole(o["role"]),
                Decimal(o["qty"]),
                _d(o["price"]),
                _d(o["trigger"]),
                o["reduce_only"],
                bool(o.get("post_only", False)),
            )
            t.orders[req.client_id] = OrderState(
                req,
                OrderStatus(o["status"]),
                Decimal(o["cum_filled"]),
                _d(o["avg_price"]),
                Decimal(o["fees"]),
                o["reason"],
            )
        return t


def _s(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def _d(v: str | None) -> Decimal | None:
    return None if v is None else Decimal(v)
