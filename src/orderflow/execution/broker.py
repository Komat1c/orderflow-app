"""Broker interface. The engine talks only to this, so paper and live share every line of
order-management logic."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from decimal import Decimal

from orderflow.execution.models import BrokerOrder, BrokerPosition, OrderRequest, OrderUpdate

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
