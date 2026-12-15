"""Broker interface. The engine talks only to this, so paper and live share every line of
order-management logic."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal

from orderflow.execution.models import (
    BrokerOrder,
    BrokerPosition,
    ClosedPosition,
    OrderRequest,
    OrderUpdate,
)

UpdateHandler = Callable[[OrderUpdate], Awaitable[None]]


class Broker(ABC):
    def __init__(self) -> None:
        self._handler: UpdateHandler | None = None

    def set_update_handler(self, handler: UpdateHandler) -> None:
        self._handler = handler

    async def _emit(self, update: OrderUpdate) -> None:
        if self._handler is not None:
            await self._handler(update)

    @abstractmethod
    async def place(self, req: OrderRequest) -> None:
        """Submit an order. The outcome arrives later as OrderUpdate(s)."""

    @abstractmethod
    async def cancel(self, req: OrderRequest) -> None:
        """Cancel an open order. Cancelling an already-closed order must not raise."""

    @abstractmethod
    async def open_orders(self) -> list[BrokerOrder]:
        """All open orders (regular and conditional) on the account."""

    @abstractmethod
    async def positions(self) -> dict[str, BrokerPosition]:
        """Non-zero positions by symbol."""

    @abstractmethod
    async def equity(self) -> Decimal:
        """Wallet balance plus unrealised P&L, in the quote currency."""

    async def closed_positions(
        self, since: datetime, until: datetime, our_prefix: str
    ) -> list[ClosedPosition] | None:
        """Positions closed on the account in [since, until], each marked as closed by the
        bot (an order id starting with ``our_prefix``) or not. ``None`` = not supported."""
        return None

    async def fetch_closed_pnl(
        self,
        symbol: str,
        since: datetime,
        order_link_ids: set[str] | None = None,
        delays: tuple[float, ...] = (0.0, 0.6, 1.4),
    ) -> ClosedPosition | None:
        """Fetch a recently settled closed-PnL record with retry for exchange settlement lag."""
        return None
